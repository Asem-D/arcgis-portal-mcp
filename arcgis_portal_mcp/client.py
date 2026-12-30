"""ArcGIS REST API client.

Raw REST API client for ArcGIS Portal/Online. No dependency on the
`arcgis` Python package, uses requests directly. Handles authentication,
token management, and both Sharing and Admin API endpoints.

Supports:
- Token-based auth (existing portal token)
- Client credentials grant (OAuth2 app-level)
- Authorization code grant (browser-based, user-level)
- Automatic token refresh
- Self-signed certificate handling
"""

from __future__ import annotations

import json
import logging
import os
import re
import urllib.parse
import webbrowser
from datetime import datetime
from html import escape as html_escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import requests
import urllib3
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from .security import (
    is_arcgis_online_service_for_org,
    normalize_service_url,
    url_is_within,
    validate_portal_destination,
    validate_service_destination,
)

# Conditionally suppress InsecureRequestWarning for self-signed certs.
# Only suppressed when TLS verification is explicitly disabled (MCP_TLS_VERIFY=false).
if os.environ.get("MCP_TLS_VERIFY", "true").lower() == "false":
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

logger = logging.getLogger("arcgis-portal-mcp")


class ArcGISClient:
    """REST API client for ArcGIS Portal and Online.

    Manages authentication and provides methods for both the Sharing REST API
    and the Portal Admin API. Works with both ArcGIS Enterprise Portal and
    ArcGIS Online.
    """

    def __init__(self) -> None:
        self.portal_url: str | None = None
        self.sharing_url: str | None = None
        self._token: str | None = None
        self._token_expires: float | None = None
        self._username: str | None = None
        self._user_info: dict[str, Any] | None = None
        self._auth_method: str | None = None
        self._reconnect_params: dict[str, str] = {}  # stored for auto-refresh
        self._server_admin_url: str = ""  # cached hosting server admin base URL
        self._service_roots: list[str] | None = None
        self._server_admin_roots: list[str] = []
        self._hosting_admin_roots: list[str] = []
        self._portal_org_id: str | None = None
        self._read_only = False
        self._session = requests.Session()
        # TLS verification: ON by default (MCP_TLS_VERIFY defaults to true).
        # Set MCP_TLS_VERIFY=false in .env for Enterprise portals with self-signed certs.
        self._session.verify = os.environ.get("MCP_TLS_VERIFY", "true").lower() != "false"
        self._session.timeout = 30

        # Retry with exponential backoff for transient failures
        retry_strategy = Retry(
            total=3,
            backoff_factor=0.5,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=["GET", "POST"],
            connect=1,  # Only 1 retry on connection errors
        )
        adapter = HTTPAdapter(max_retries=retry_strategy)
        self._session.mount("https://", adapter)
        self._session.mount("http://", adapter)

    @property
    def is_connected(self) -> bool:
        """Check if we have a valid token."""
        if not self._token or not self._token_expires:
            return False
        return datetime.now().timestamp() < (self._token_expires - 60)

    @property
    def username(self) -> str | None:
        return self._username

    @property
    def token(self) -> str | None:
        if self.is_connected:
            return self._token
        return None

    def _try_reconnect(self) -> bool:
        """Attempt to re-authenticate using stored credentials.

        Returns True if reconnection succeeded, False otherwise.
        """
        if self._read_only or os.environ.get("MCP_READ_ONLY", "false").lower() in {"true", "1", "yes"}:
            return False
        if not self._reconnect_params or self._auth_method != "username_password":
            return False
        try:
            self.connect_username_password(**self._reconnect_params)
            logger.info("Auto-reconnected to portal")
            return True
        except Exception as e:
            logger.warning("Auto-reconnect failed: %s", e)
            return False

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    def connect_token(self, portal_url: str, token: str) -> dict[str, Any]:
        """Connect using an existing portal token.

        Args:
            portal_url: Base URL of the Portal (e.g. https://gis.example.com/portal)
            token: An existing valid token

        Returns:
            User info dict on success, raises on failure.
        """
        self._set_portal_url(portal_url)

        # Validate the token by getting user info
        user_info = self._sharing_request("/community/self", token=token)
        if not user_info or "error" in user_info:
            error_msg = user_info.get("error", "unknown") if user_info else "no response"
            raise ConnectionError(f"Token validation failed: {error_msg}")

        self._token = token
        self._username = user_info.get("username", "unknown")
        self._user_info = user_info
        self._auth_method = "token"
        # Tokens from sharing API don't always include expires, assume long-lived
        self._token_expires = datetime.now().timestamp() + 86400  # 24h fallback

        logger.info("Connected as %s (existing token)", self._username)
        return user_info

    def connect_client_credentials(
        self, portal_url: str, client_id: str, client_secret: str
    ) -> dict[str, Any]:
        """Connect using OAuth2 client_credentials grant (no browser needed).

        App-level token, no user identity. Good for portal info, content
        search, and other non-user-specific operations.

        Args:
            portal_url: Base URL of the Portal
            client_id: OAuth2 app client ID
            client_secret: OAuth2 app client secret

        Returns:
            Dict with token info.
        """
        self._set_portal_url(portal_url)
        token_url = f"{self.sharing_url}/oauth2/token"

        data = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "f": "json",
        }

        resp = self._portal_request(token_url, "POST", data=data, timeout=30)
        result = resp.json()

        if "error" in result:
            error_msg = result.get("error_description", result["error"])
            raise ConnectionError(f"Client credentials auth failed: {error_msg}")

        token = result["access_token"]
        expires_in = result.get("expires_in", 7200)
        expires_at = datetime.now().timestamp() + expires_in

        self._token = token
        self._token_expires = expires_at
        self._username = "(app-level)"
        self._user_info = {"username": "(app-level)", "client_credentials": True}
        self._auth_method = "client_credentials"

        logger.info("Connected via client_credentials (expires in %ds)", expires_in)
        return {
            "token": token,
            "username": "(app-level)",
            "expires_in": expires_in,
            "grant_type": "client_credentials",
        }

    def connect_oauth2(
        self,
        portal_url: str,
        client_id: str,
        client_secret: str,
        redirect_port: int = 9090,
    ) -> dict[str, Any]:
        """Connect via OAuth2 authorization_code flow (browser-based).

        Opens browser for user login, captures the callback, exchanges
        for token. Returns user-level token with full permissions.

        WARNING: This blocks for up to 120 seconds waiting for browser auth.
        Not suitable for MCP tool calls, use for initial setup only.

        Args:
            portal_url: Base URL of the Portal
            client_id: OAuth2 app client ID
            client_secret: OAuth2 app client secret
            redirect_port: Local port for OAuth callback (default 9090)

        Returns:
            Dict with token + user_info.
        """
        self._set_portal_url(portal_url)
        redirect_uri = f"http://localhost:{redirect_port}/callback"

        # Build authorization URL
        auth_params = urllib.parse.urlencode({
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
        })
        auth_url = f"{self.portal_url.rstrip('/')}/sharing/rest/oauth2/authorize?{auth_params}"

        logger.info("Opening browser for OAuth2 login...")
        logger.info("If browser doesn't open, visit: %s", auth_url)

        # Start local HTTP server to capture callback
        server = HTTPServer(("localhost", redirect_port), _OAuthCallbackHandler)
        server.auth_code = None  # type: ignore[attr-defined]
        server.auth_error = None  # type: ignore[attr-defined]
        server.timeout = 120

        webbrowser.open(auth_url)

        logger.info("Waiting for authentication in browser (120s timeout)...")
        while server.auth_code is None and server.auth_error is None:  # type: ignore[attr-defined]
            server.handle_request()

        server.server_close()

        if server.auth_error:  # type: ignore[attr-defined]
            raise ConnectionError(f"OAuth2 error: {server.auth_error}")  # type: ignore[attr-defined]

        if not server.auth_code:  # type: ignore[attr-defined]
            raise ConnectionError("No authorization code received (timeout)")

        # Exchange code for token
        token_url = f"{self.sharing_url}/oauth2/token"
        data = {
            "grant_type": "authorization_code",
            "code": server.auth_code,  # type: ignore[attr-defined]
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "f": "json",
        }

        resp = self._portal_request(token_url, "POST", data=data, timeout=30)
        result = resp.json()

        if "error" in result:
            error_msg = result.get("error_description", result["error"])
            raise ConnectionError(f"Token exchange failed: {error_msg}")

        token = result["access_token"]
        expires_in = result.get("expires_in", 1209600)  # default 14 days
        expires_at = datetime.now().timestamp() + expires_in

        user_info = self._sharing_request("/community/self", token=token)
        username = user_info.get("username", "unknown") if user_info else "unknown"

        self._token = token
        self._token_expires = expires_at
        self._username = username
        self._user_info = user_info
        self._auth_method = "oauth2"

        logger.info("Connected as %s (OAuth2)", username)
        return {
            "token": token,
            "username": username,
            "expires_in": expires_in,
            "user_info": user_info,
            "grant_type": "authorization_code",
        }

    def connect_username_password(
        self, portal_url: str, username: str, password: str
    ) -> dict[str, Any]:
        """Connect using username + password via generateToken.

        Gets a user-level token with full permissions. Token expires in
        2 hours by default (matching Enterprise Portal default).

        Args:
            portal_url: Base URL of the Portal
            username: ArcGIS Portal username
            password: ArcGIS Portal password

        Returns:
            Dict with token info and user details.
        """
        self._set_portal_url(portal_url)
        token_url = f"{self.sharing_url}/generateToken"

        data = {
            "username": username,
            "password": password,
            "expiration": 120,  # minutes (2 hours)
            "referer": portal_url,
            "f": "json",
        }

        resp = self._portal_request(token_url, "POST", data=data, timeout=30)
        result = resp.json()

        if "error" in result:
            error_msg = result.get("error", {}).get("description", str(result["error"]))
            raise ConnectionError(f"generateToken failed: {error_msg}")

        token = result["token"]
        expires = result.get("expires", 7200)
        # generateToken returns an absolute Unix timestamp in milliseconds.
        # Keep supporting the seconds-duration fallback used when expires is absent.
        expires_at = expires / 1000 if expires > 10_000_000_000 else datetime.now().timestamp() + expires
        expires_in = max(0, round(expires_at - datetime.now().timestamp()))

        self._token = token
        self._token_expires = expires_at
        self._username = username
        # Fetch full user object (includes the user GUID "id") from
        # /community/self. The GUID is required for content operations
        # like publish on ArcGIS Enterprise 12.x.
        user_info = self._sharing_request("/community/self", token=token)
        if user_info and "error" not in user_info:
            self._user_info = user_info
        else:
            self._user_info = {"username": username}
        self._auth_method = "generateToken"
        self._reconnect_params = {
            "portal_url": portal_url,
            "username": username,
            "password": password,
        }

        logger.info(
            "Connected as %s via generateToken (expires in %ds)",
            username,
            expires_in,
        )
        return {
            "token": token,
            "username": username,
            "expires_in": expires_in,
            "grant_type": "generateToken",
        }

    # ------------------------------------------------------------------
    # Sharing REST API
    # ------------------------------------------------------------------

    def sharing_request(
        self, endpoint: str, params: dict[str, Any] | None = None, method: str = "GET"
    ) -> dict[str, Any] | None:
        """Make a request to the Portal Sharing REST API.

        Args:
            endpoint: Path after /sharing/rest/ (e.g. /search, /portals/self)
            params: Additional query/form parameters
            method: HTTP method (GET or POST)

        Returns:
            JSON response dict, or None on error.
        """
        if not self.portal_url:
            logger.error("Not connected, call connect_* first")
            return None

        return self._sharing_request(endpoint, params=params, method=method)

    def admin_request(
        self, endpoint: str, params: dict[str, Any] | None = None,
        method: str = "GET", _retried: bool = False,
    ) -> dict[str, Any] | None:
        """Make a request to the Portal Admin API (requires admin privileges).

        Args:
            endpoint: Path after /portaladmin (e.g. /healthCheck, /machines)
            params: Additional parameters
            method: HTTP method

        Returns:
            JSON response dict, or None on error.
        """
        if not self.portal_url:
            logger.error("Not connected, call connect_* first")
            return None

        if not self.is_connected:
            # Try auto-reconnect before giving up
            if not _retried and self._try_reconnect():
                return self.admin_request(
                    endpoint, params=params, method=method, _retried=True,
                )
            logger.error("Token expired, reconnect first")
            return None

        url = f"{self.portal_url.rstrip('/')}/portaladmin{endpoint}"
        params = dict(params or {})
        params["f"] = "json"

        try:
            if method.upper() == "GET":
                resp = self._portal_request(
                    url, "GET", authenticated=True, params=params, timeout=30,
                )
            else:
                resp = self._portal_request(
                    url, "POST", authenticated=True, data=params, timeout=30,
                )
            resp.raise_for_status()
            data = resp.json()

            if "error" in data:
                error = data["error"]
                # Check for auth errors
                error_code = error.get("code") if isinstance(error, dict) else 0
                is_auth_error = (
                    error_code in (498, 499)
                    or "Invalid token" in str(error)
                    or "token expired" in str(error).lower()
                )
                if is_auth_error and not _retried and self._try_reconnect():
                    return self.admin_request(
                        endpoint, params=params, method=method, _retried=True,
                    )
                logger.warning("Admin API error at %s: %s", endpoint, error)
                return {"error": error}

            return data
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else 0
            logger.error("Admin API HTTP %d at %s: %s", status, endpoint, e)
            return {"error": str(e), "http_status": status}
        except requests.exceptions.RequestException as e:
            logger.error("Admin API request failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            logger.error("Admin API returned non-JSON at %s", endpoint)
            return {"error": "Non-JSON response"}

    def _request(
        self,
        url: str,
        method: str = "GET",
        *,
        destination: str,
        authenticated: bool = False,
        token: str | None = None,
        **kwargs: Any,
    ) -> requests.Response:
        """Validate a destination, optionally attach the connected token, then request it.

        All outbound HTTP requests from the client go through this method. The
        destination kind is explicit so item/service metadata cannot widen trust.
        """
        if destination == "portal":
            trusted = bool(self.portal_url and url_is_within(url, self.portal_url))
        elif destination == "service":
            roots = self._trusted_service_roots()
            try:
                validate_service_destination(
                    url,
                    roots,
                    allowlist=os.environ.get("MCP_ALLOWED_SERVICE_URLS", ""),
                )
                trusted = True
            except ValueError:
                trusted = is_arcgis_online_service_for_org(
                    url, self.portal_url, self._portal_org_id,
                )
                if trusted:
                    configured_roots = os.environ.get("MCP_ALLOWED_SERVICE_URLS", "")
                    if configured_roots:
                        validate_service_destination(url, [url], allowlist=configured_roots)
                    else:
                        normalize_service_url(url)
                else:
                    raise
        elif destination == "server_admin":
            trusted = any(url_is_within(url, root) for root in self._server_admin_roots)
        else:
            raise ValueError("Unknown request destination type")

        if not trusted:
            raise ValueError(f"Request URL is outside the trusted {destination} destinations")

        method = method.upper()
        if method not in {"GET", "POST", "HEAD"}:
            raise ValueError("Unsupported HTTP method")

        params = dict(kwargs.pop("params", {}) or {})
        data = kwargs.pop("data", None)
        data = dict(data) if isinstance(data, dict) else data

        # Remove token parameters embedded in URLs and supplied mappings. A
        # trusted destination receives only the connected Portal token.
        parts = urllib.parse.urlsplit(url)
        query = [
            (key, value)
            for key, value in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
            if key.lower() != "token"
        ]
        url = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), parts.fragment))
        params = {key: value for key, value in params.items() if str(key).lower() != "token"}
        if isinstance(data, dict):
            data = {key: value for key, value in data.items() if str(key).lower() != "token"}

        # Explicit tokens are accepted only for calls to the already validated
        # Portal (for example validating a supplied Portal token). For all
        # other authenticated requests, use only this client's current token.
        active_token = None
        if destination == "portal" and token is not None:
            active_token = token
        elif authenticated:
            active_token = self.token
        if active_token:
            target = params if method in {"GET", "HEAD"} else data if isinstance(data, dict) else None
            if target is None:
                raise ValueError("Authenticated POST requests require form data")
            target["token"] = active_token

        # Redirects could move credentials to an untrusted host. Do not let
        # request callers override this safety property.
        kwargs.pop("allow_redirects", None)
        request_options = {
            **kwargs,
            "allow_redirects": False,
            "timeout": kwargs.pop("timeout", 30),
        }
        try:
            if method in {"GET", "HEAD"}:
                sender = self._session.get if method == "GET" else self._session.head
                response = sender(url, params=params or None, **request_options)
            else:
                response = self._session.post(
                    url, params=params or None, data=data, **request_options,
                )
        except requests.exceptions.RequestException as exc:
            # Adapter/network exceptions can include the full prepared URL, which
            # may contain an auth token. Do not propagate the original exception:
            # its request/response objects can expose the unsanitized URL too.
            message = str(exc)
            for secret in (active_token, token):
                if secret:
                    message = message.replace(secret, "[REDACTED]")
            message = re.sub(
                r"(?i)([?&](?:token|access_token|client_secret|password)=)[^&#\s]*",
                r"\1[REDACTED]",
                message,
            )
            try:
                sanitized = type(exc)(message)
            except TypeError:
                sanitized = requests.exceptions.RequestException(message)
            raise sanitized from None

        # Requests includes response.url in HTTPError text. Strip query tokens
        # before callers log or return that exception to an MCP client.
        response_url = response.url if isinstance(response.url, str) else url
        response_parts = urllib.parse.urlsplit(response_url)
        safe_query = [
            (key, value)
            for key, value in urllib.parse.parse_qsl(response_parts.query, keep_blank_values=True)
            if key.lower() != "token"
        ]
        if isinstance(response.url, str):
            response.url = urllib.parse.urlunsplit((
                response_parts.scheme, response_parts.netloc, response_parts.path,
                urllib.parse.urlencode(safe_query), response_parts.fragment,
            ))
        if response.status_code in {301, 302, 303, 307, 308}:
            raise requests.exceptions.HTTPError(
                f"{destination.replace('_', ' ').title()} redirect refused",
                response=response,
            )
        return response

    def _portal_request(
        self, url: str, method: str = "GET", *, authenticated: bool = False,
        token: str | None = None, **kwargs: Any,
    ) -> requests.Response:
        """Send a request only to the connected Portal via the shared guard."""
        return self._request(
            url, method, destination="portal", authenticated=authenticated,
            token=token, **kwargs,
        )

    def _trusted_service_roots(self) -> list[str]:
        """Discover federated service roots from the connected Portal's Sharing API."""
        if self._service_roots is not None:
            return self._service_roots

        roots: set[str] = set()

        # The Sharing REST resource is available to ordinary authenticated
        # members. Do not depend on /federation/servers, which is Portal Admin API.
        servers = self._sharing_request("/portals/self/servers")
        if isinstance(servers, dict):
            for server in servers.get("servers", []):
                if not isinstance(server, dict):
                    continue
                is_hosting = (
                    server.get("serverRole") == "HOSTING_SERVER"
                    or server.get("isHosted") is True
                )
                for key in ("url", "adminUrl"):
                    candidate = server.get(key)
                    if not isinstance(candidate, str) or not candidate:
                        continue
                    try:
                        server_root = normalize_service_url(candidate)
                    except ValueError:
                        continue
                    lower_path = server_root.lower()
                    marker = "/rest/services"
                    if marker in lower_path:
                        index = lower_path.index(marker)
                        roots.add(server_root[:index + len(marker)])
                    if key == "adminUrl":
                        # Some Enterprise portals return the federated Server
                        # base here (for example, /arcgis), not the Admin API URL.
                        # Keep only the narrower Admin API path trusted, so it
                        # cannot shadow legitimate /rest/services requests.
                        admin_root = (
                            server_root
                            if lower_path.endswith("/admin")
                            else f"{server_root}/admin"
                        )
                        self._server_admin_roots.append(admin_root)
                        if is_hosting:
                            # Portal-authoritative hosting marker (Sharing API
                            # documents serverRole/isHosted per federated site).
                            self._hosting_admin_roots.append(admin_root)
                    elif key == "url" and marker not in lower_path:
                        roots.add(f"{server_root}/rest/services")

        # AGOL hosted services live on services*.arcgis.com, not on the
        # portal host. Trust is constrained by the organization ID returned
        # by this authenticated Portal, then enforced on every request.
        if self.portal_url:
            portal_host = (urllib.parse.urlsplit(self.portal_url).hostname or "").lower()
            if (portal_host in {"arcgis.com", "www.arcgis.com"}
                    or portal_host.endswith(".maps.arcgis.com")):
                portal_info = self.get_portal_info()
                org_id = portal_info.get("id") if isinstance(portal_info, dict) else None
                self._portal_org_id = org_id if isinstance(org_id, str) else None

        if roots or (self._portal_org_id and self.portal_url):
            self._service_roots = sorted(roots)
        return sorted(roots)

    def service_request(
        self, url: str, method: str = "GET", *, authenticated: bool = True,
        **kwargs: Any,
    ) -> requests.Response:
        """Request a service URL under a confirmed federated Server root."""
        if any(url_is_within(url, root) for root in self._server_admin_roots):
            raise ValueError("Service URL targets a Server Admin API root")
        return self._request(
            url, method, destination="service", authenticated=authenticated,
            **kwargs,
        )

    def _get_server_admin_url(self) -> str | None:
        """Select the hosting Server admin URL from federated Server metadata.

        The Sharing API marks the hosting server with serverRole
        "HOSTING_SERVER" (or isHosted true). Without a hosting marker and
        with several federated Servers, no URL is returned: callers must
        pass an explicit service URL rather than let the client pick an
        arbitrary federated site for admin operations.
        """
        if self._server_admin_url:
            return self._server_admin_url

        self._trusted_service_roots()
        if self._hosting_admin_roots:
            if len(self._hosting_admin_roots) > 1:
                logger.warning(
                    "Portal reports multiple hosting Servers; using %s",
                    sorted(self._hosting_admin_roots)[0],
                )
            self._server_admin_url = sorted(self._hosting_admin_roots)[0]
            return self._server_admin_url
        if len(self._server_admin_roots) == 1:
            # Older portals may omit serverRole/isHosted; a single federated
            # Server is unambiguous.
            self._server_admin_url = self._server_admin_roots[0]
            return self._server_admin_url
        if self._server_admin_roots:
            logger.error(
                "Portal reports %d federated Servers without a hosting "
                "marker; pass an explicit service URL to target one",
                len(self._server_admin_roots),
            )
            return None
        logger.error("No federated Server adminUrl is available from Portal metadata")
        return None

    def _server_admin_request(
        self, url: str, params: dict[str, Any] | None = None,
        method: str = "GET", _retried: bool = False,
    ) -> dict[str, Any] | None:
        """Make a request to the hosting server Admin API (requires admin).

        Unlike admin_request (which targets {portal}/portaladmin), this targets
        the ArcGIS Server admin endpoint derived from helperServices.

        Args:
            url: Full admin endpoint URL
            params: Additional parameters
            method: HTTP method

        Returns:
            JSON response dict, or None on error.
        """
        if not self.is_connected:
            if not _retried and self._try_reconnect():
                return self._server_admin_request(
                    url, params=params, method=method, _retried=True,
                )
            logger.error("Token expired, reconnect first")
            return None

        if not any(url_is_within(url, root) for root in self._server_admin_roots):
            return {"error": "Server Admin URL is not a trusted federated admin root"}

        params = dict(params or {})
        params["f"] = "json"

        try:
            if method.upper() == "GET":
                resp = self._request(
                    url, "GET", destination="server_admin", authenticated=True,
                    params=params, timeout=30,
                )
            else:
                resp = self._request(
                    url, "POST", destination="server_admin", authenticated=True,
                    data=params, timeout=30,
                )
            resp.raise_for_status()
            data = resp.json()

            if "error" in data:
                error = data["error"]
                error_code = error.get("code") if isinstance(error, dict) else 0
                is_auth_error = (
                    error_code in (498, 499)
                    or "Invalid token" in str(error)
                    or "token expired" in str(error).lower()
                )
                if is_auth_error and not _retried and self._try_reconnect():
                    return self._server_admin_request(
                        url, params=params, method=method, _retried=True,
                    )
                logger.warning("Server admin API error at %s: %s", url, error)
                return {"error": error}

            return data
        except requests.exceptions.HTTPError as e:
            status = e.response.status_code if e.response is not None else 0
            logger.error("Server admin HTTP %d at %s: %s", status, url, e)
            return {"error": str(e), "http_status": status}
        except requests.exceptions.RequestException as e:
            logger.error("Server admin request failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            logger.error("Server admin API returned non-JSON at %s", url)
            return {"error": "Non-JSON response"}

    # ------------------------------------------------------------------
    # Convenience methods
    # ------------------------------------------------------------------

    def get_portal_info(self) -> dict[str, Any] | None:
        """Get portal organization info."""
        return self._sharing_request("/portals/self")

    def search_items(
        self,
        query: str = "*",
        item_type: str | None = None,
        owner: str | None = None,
        max_items: int = 100,
    ) -> list[dict[str, Any]]:
        """Search portal content.

        Args:
            query: Search query string
            item_type: Filter by item type (e.g. "Feature Service")
            owner: Filter by owner username
            max_items: Maximum items to return

        Returns:
            List of item dicts.
        """
        q_parts = []
        if query and query != "*":
            q_parts.append(query)
        if item_type:
            q_parts.append(f'type:"{item_type}"')
        if owner:
            q_parts.append(f'owner:"{owner}"')

        full_query = " AND ".join(q_parts) if q_parts else "*"

        # On Enterprise portals, q=* returns 0 items (* is treated as a
        # literal character, not a wildcard). Replace with an access-based
        # query that matches all content.
        if (
            full_query == "*"
            and self.portal_url
            and "arcgis.com" not in self.portal_url
        ):
            full_query = (
                'access:"private" OR access:"shared" '
                'OR access:"org" OR access:"public"'
            )

        items = []
        start = 1
        page_size = min(max_items, 100)

        while len(items) < max_items:
            data = self._sharing_request(
                "/search",
                params={
                    "q": full_query,
                    "start": start,
                    "num": page_size,
                    "sortField": "modified",
                    "sortOrder": "desc",
                    "contentStatus": "all",
                },
            )

            if not data or "error" in data:
                break

            results = data.get("results", [])
            if not results:
                break

            for item in results:
                items.append({
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "type": item.get("type"),
                    "owner": item.get("owner"),
                    "created": _epoch_to_str(item.get("created")),
                    "modified": _epoch_to_str(item.get("modified")),
                    "size": item.get("size", 0),
                    "url": item.get("url"),
                    "snippet": _truncate(item.get("snippet"), 120),
                    "tags": item.get("tags", []),
                    "num_views": item.get("numViews", 0),
                })

            start += page_size
            if start > data.get("total", 0):
                break

        return items[:max_items]

    def get_item_details(self, item_id: str) -> dict[str, Any] | None:
        """Get detailed metadata for a specific item."""
        return self._sharing_request(f"/content/items/{item_id}")

    def list_users(self, max_users: int = 1000) -> list[dict[str, Any]]:
        """List all portal users."""
        users = []
        start = 1
        page_size = min(max_users, 100)

        while len(users) < max_users:
            data = self._sharing_request(
                "/portals/self/users", params={"start": start, "num": page_size}
            )
            if not data or "error" in data:
                break

            user_list = data.get("users", [])
            if not user_list:
                break

            for u in user_list:
                users.append({
                    "username": u.get("username"),
                    "full_name": u.get("fullName") or "",
                    "email": u.get("email", ""),
                    "role": u.get("role", ""),
                    "level": u.get("level", ""),
                    "disabled": u.get("disabled", False),
                    "last_login": _epoch_to_str(u.get("lastLogin")),
                    "last_login_epoch": u.get("lastLogin"),
                    "created": _epoch_to_str(u.get("created")),
                    "user_type": u.get("userType", ""),
                })

            start += page_size
            if start > data.get("total", 0):
                break

        return users[:max_users]

    def list_groups(self, max_groups: int = 1000) -> list[dict[str, Any]]:
        """List all portal groups."""
        groups = []
        start = 1
        page_size = min(max_groups, 100)

        while len(groups) < max_groups:
            data = self._sharing_request(
                "/portals/self/groups", params={"start": start, "num": page_size}
            )
            if not data or "error" in data:
                break

            group_list = data.get("groups", [])
            if not group_list:
                break

            for g in group_list:
                groups.append({
                    "id": g.get("id"),
                    "title": g.get("title"),
                    "owner": g.get("owner", ""),
                    "description": _truncate(g.get("description", ""), 120),
                    "access": g.get("access", ""),
                    "member_count": g.get("memberCount", 0),
                    "is_invitation_only": g.get("isInvitationOnly", False),
                    "created": _epoch_to_str(g.get("created")),
                    "modified": _epoch_to_str(g.get("modified")),
                    "tags": g.get("tags", []),
                })

            start += page_size
            if start > data.get("total", 0):
                break

        return groups[:max_groups]

    # ------------------------------------------------------------------
    # Feature Service Operations (Phase 2)
    # ------------------------------------------------------------------

    def add_features(
        self,
        service_url: str,
        layer_id: int,
        features: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Add features to a hosted feature layer.

        Args:
            service_url: Feature service URL (e.g. https://host/arcgis/rest/services/svc/FeatureServer)
            layer_id: Layer ID (e.g. 0)
            features: List of feature dicts with 'attributes' and optionally 'geometry'

        Returns:
            Dict with addResults array.
        """
        url = f"{service_url.rstrip('/')}/{layer_id}/addFeatures"
        data = {
            "features": json.dumps(features),
            "f": "json",
        }
        t = self.token
        if t:
            data["token"] = t
        try:
            resp = self.service_request(url, "POST", data=data, timeout=60)
            resp.raise_for_status()
            result = resp.json()
            if "error" in result:
                return {"error": result["error"]}
            return result
        except requests.exceptions.RequestException as e:
            return {"error": str(e)}

    def update_features(
        self,
        service_url: str,
        layer_id: int,
        features: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Update features in a hosted feature layer.

        Args:
            service_url: Feature service URL
            layer_id: Layer ID
            features: List of feature dicts with 'attributes' (must include OBJECTID)

        Returns:
            Dict with updateResults array.
        """
        url = f"{service_url.rstrip('/')}/{layer_id}/updateFeatures"
        data = {
            "features": json.dumps(features),
            "f": "json",
        }
        t = self.token
        if t:
            data["token"] = t
        try:
            resp = self.service_request(url, "POST", data=data, timeout=60)
            resp.raise_for_status()
            result = resp.json()
            if "error" in result:
                return {"error": result["error"]}
            return result
        except requests.exceptions.RequestException as e:
            return {"error": str(e)}

    def delete_features(
        self,
        service_url: str,
        layer_id: int,
        object_ids: str | None = None,
        where_clause: str | None = None,
    ) -> dict[str, Any]:
        """Delete features from a hosted feature layer.

        Args:
            service_url: Feature service URL
            layer_id: Layer ID
            object_ids: Comma-separated OBJECTID values (e.g. "1,2,3")
            where_clause: SQL WHERE clause (e.g. "STATUS = 'Inactive'")

        Returns:
            Dict with deleteResults array.
        """
        url = f"{service_url.rstrip('/')}/{layer_id}/deleteFeatures"
        data: dict[str, Any] = {"f": "json"}
        if object_ids:
            data["objectIds"] = object_ids
        elif where_clause:
            data["where"] = where_clause
        else:
            return {"error": "Either objectIds or where clause is required"}
        t = self.token
        if t:
            data["token"] = t
        try:
            resp = self.service_request(url, "POST", data=data, timeout=60)
            resp.raise_for_status()
            result = resp.json()
            if "error" in result:
                return {"error": result["error"]}
            return result
        except requests.exceptions.RequestException as e:
            return {"error": str(e)}

    # ------------------------------------------------------------------
    # Content Management (Phase 2)
    # ------------------------------------------------------------------

    def update_item(
        self,
        item_id: str,
        title: str | None = None,
        description: str | None = None,
        snippet: str | None = None,
        tags: str | None = None,
        access: str | None = None,
        access_information: str | None = None,
        license_info: str | None = None,
    ) -> dict[str, Any]:
        """Update item properties on the portal.

        Args:
            item_id: The item ID to update
            title: New title
            description: New description
            snippet: New snippet/summary
            tags: Comma-separated tags
            access: New access level (private, org, public)
            access_information: Access constraints / use limitations text
            license_info: License information / terms of use text

        Returns:
            Dict with success status.
        """
        # First get the item to find the owner
        item_info = self.get_item_details(item_id)
        if not item_info or "error" in item_info:
            return {"error": f"Could not retrieve item {item_id}"}
        owner = item_info.get("owner", "")

        data: dict[str, Any] = {}
        if title is not None:
            data["title"] = title
        if description is not None:
            data["description"] = description
        if snippet is not None:
            data["snippet"] = snippet
        if tags is not None:
            data["tags"] = tags
        if access is not None:
            data["access"] = access
        if access_information is not None:
            data["accessInformation"] = access_information
        if license_info is not None:
            data["licenseInfo"] = license_info

        if not data:
            return {"error": "No properties to update"}

        result = self._sharing_request(
            f"/content/users/{owner}/items/{item_id}/update",
            params=data,
            method="POST",
        )
        return result or {"error": "Update failed"}

    def delete_item(self, item_id: str, owner: str | None = None) -> dict[str, Any]:
        """Delete an item from the portal.

        Args:
            item_id: The item ID to delete
            owner: Item owner username. If not provided, looks it up.

        Returns:
            Dict with success status.
        """
        if not owner:
            item_info = self.get_item_details(item_id)
            if not item_info or "error" in item_info:
                return {"error": f"Could not retrieve item {item_id}"}
            owner = item_info.get("owner", "")

        result = self._sharing_request(
            f"/content/users/{owner}/items/{item_id}/delete",
            params={"f": "json"},
            method="POST",
        )
        return result or {"error": "Delete failed"}

    def share_item(
        self,
        item_id: str,
        owner: str | None = None,
        everyone: bool = False,
        org: bool = False,
        groups: str | None = None,
    ) -> dict[str, Any]:
        """Share or unshare an item.

        Args:
            item_id: The item ID to share
            owner: Item owner username
            everyone: Share with everyone (public)
            org: Share with the organization
            groups: Comma-separated group IDs to share with

        Returns:
            Dict with sharing results.
        """
        if not owner:
            item_info = self.get_item_details(item_id)
            if not item_info or "error" in item_info:
                return {"error": f"Could not retrieve item {item_id}"}
            owner = item_info.get("owner", "")

        data: dict[str, Any] = {
            "everyone": str(everyone).lower(),
            "org": str(org).lower(),
        }
        if groups:
            data["groups"] = groups

        result = self._sharing_request(
            f"/content/users/{owner}/items/{item_id}/share",
            params=data,
            method="POST",
        )
        return result or {"error": "Share operation failed"}

    def get_item_data(self, item_id: str) -> dict[str, Any]:
        """Get the data/content of an item (web map JSON, etc.).

        Args:
            item_id: The item ID

        Returns:
            Dict with the item data (e.g., web map JSON, feature collection).
        """
        result = self._sharing_request(f"/content/items/{item_id}/data")
        return result or {"error": "Could not retrieve item data"}

    # ------------------------------------------------------------------
    # User/Group Management (Phase 2)
    # ------------------------------------------------------------------

    def create_group(
        self,
        title: str,
        name: str | None = None,
        description: str = "",
        access: str = "private",
        is_invitation_only: bool = False,
    ) -> dict[str, Any]:
        """Create a new group.

        Args:
            title: Group title (required)
            name: Group name (URL-friendly). Defaults to title.
            description: Group description
            access: Access level, private, org, public
            is_invitation_only: If True, users must be invited to join

        Returns:
            Dict with group creation result.
        """
        data: dict[str, Any] = {
            "title": title,
            "description": description,
            "access": access,
            "isInvitationOnly": str(is_invitation_only).lower(),
        }
        if name:
            data["name"] = name

        result = self._sharing_request(
            "/community/createGroup",
            params=data,
            method="POST",
        )
        return result or {"error": "Group creation failed"}

    def invite_to_group(
        self,
        group_id: str,
        users: str,
        role: str = "member",
        message: str = "",
    ) -> dict[str, Any]:
        """Invite users to a group.

        Args:
            group_id: The group ID
            users: Comma-separated usernames to invite
            role: Role for invited users, member or admin
            message: Invitation message

        Returns:
            Dict with invitation results.
        """
        data: dict[str, Any] = {
            "users": users,
            "role": role,
        }
        if message:
            data["message"] = message

        result = self._sharing_request(
            f"/community/groups/{group_id}/invite",
            params=data,
            method="POST",
        )
        return result or {"error": "Invitation failed"}

    def get_user_details(self, username: str) -> dict[str, Any]:
        """Get detailed information about a specific user.

        Args:
            username: The username to look up

        Returns:
            Dict with user details including role, privileges, storage, etc.
        """
        result = self._sharing_request(f"/community/users/{username}")
        if not result:
            return {"error": "User not found"}
        if "error" in result:
            return result

        # Return a clean subset of user info
        return {
            "status": "ok",
            "username": result.get("username", ""),
            "full_name": result.get("fullName") or "",
            "email": result.get("email", ""),
            "role": result.get("role", ""),
            "role_id": result.get("roleId", ""),
            "privileges": result.get("privileges", []),
            "org_id": result.get("orgId", ""),
            "org_name": result.get("orgName", ""),
            "last_login": _epoch_to_str(result.get("lastLogin")),
            "storage_usage": result.get("storageUsage", 0),
            "storage_quota": result.get("storageQuota", 0),
            "created": _epoch_to_str(result.get("created")),
            "access": result.get("access", ""),
            "mfa_enabled": result.get("mfaEnabled", False),
            "disabled": result.get("disabled", False),
        }

    def health_check(self) -> dict[str, Any]:
        """Perform portal health check (requires admin privileges)."""
        return self.admin_request("/healthCheck") or {"error": "Health check failed"}

    # ------------------------------------------------------------------
    # Service Publishing (Phase 3)
    # ------------------------------------------------------------------

    def upload_file(
        self,
        file_path: str,
        title: str,
        type_: str,
        tags: str = "",
        description: str = "",
        snippet: str = "",
        access: str = "private",
        owner: str | None = None,
    ) -> dict[str, Any]:
        """Upload a file to portal content.

        Supports CSV, Shapefile (zipped), GeoJSON, KML, and other GIS formats.

        Args:
            file_path: Local path to the file to upload.
            title: Item title.
            type_: ArcGIS item type (e.g., 'CSV', 'Shapefile', 'GeoJSON',
                'KML', 'File Geodatabase', 'Service Definition').
            tags: Comma-separated tags.
            description: Item description.
            snippet: Short summary.
            access: private, org, or public.
            owner: Owner username. Defaults to authenticated user.

        Returns:
            Dict with item info (id, item, owner, etc.).
        """
        if not owner:
            owner = self.username
        if not owner:
            return {"error": "No owner specified and not connected as a user."}

        from pathlib import Path

        p = Path(file_path)
        if not p.exists():
            return {"error": f"File not found: {file_path}"
            }

        url = f"{self.sharing_url}/content/users/{owner}/addItem"
        params: dict[str, Any] = {
            "title": title,
            "type": type_,
            "access": access,
            "f": "json",
        }
        if tags:
            params["tags"] = tags
        if description:
            params["description"] = description
        if snippet:
            params["snippet"] = snippet
        if self.token:
            params["token"] = self.token

        try:
            with open(p, "rb") as fh:
                files = {"file": (p.name, fh)}
                resp = self._portal_request(
                    url, "POST", data=params, files=files, authenticated=True, timeout=120,
                )
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                return {"error": data["error"]}
            return data
        except requests.exceptions.RequestException as e:
            logger.error("Upload failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            return {"error": "Non-JSON response from upload"}

    def _fetch_item_text(self, item_id: str) -> str:
        """Fetch raw item data as text (used for CSV field inference)."""
        url = f"{self.sharing_url}/content/items/{item_id}/data"
        params: dict[str, Any] = {"f": "json"}
        if self.token:
            params["token"] = self.token
        resp = self._portal_request(url, "GET", params=params, timeout=30)
        return resp.text

    @staticmethod
    def _infer_csv_layer_info(csv_text: str, service_name: str) -> dict[str, Any]:
        """Build a minimal layerInfo dict from CSV headers and first data row.

        ArcGIS silently fails publish when layerInfo is missing; this builds
        just enough structure for a point/line/polygon CSV publish.
        """
        import csv as _csv
        import io as _io

        reader = _csv.reader(_io.StringIO(csv_text))
        rows = list(reader)
        if not rows:
            return {"name": service_name, "type": "Table", "fields": []}

        headers = [h.strip() for h in rows[0]]
        sample = rows[1] if len(rows) > 1 else [""] * len(headers)

        def _infer_type(h: str, v: str) -> tuple[str, str]:
            """Return (esriFieldType, locationType)."""
            h_lower = h.lower()
            # Coordinate fields must be detected by header name first; a
            # float value like "33.8886" would otherwise short-circuit
            # value-based inference and mark lat/lon as locationType
            # "unknown", producing non-spatial tables on publish.
            if any(t in h_lower for t in ("lat", "y_", "_y")) and not h_lower.endswith("lon"):
                return "esriFieldTypeDouble", "latitude"
            if any(t in h_lower for t in ("lon", "long", "x_", "_x")):
                return "esriFieldTypeDouble", "longitude"
            v = v.strip()
            if v:
                try:
                    int(v)
                    return "esriFieldTypeInteger", "unknown"
                except ValueError:
                    pass
                try:
                    float(v)
                    return "esriFieldTypeDouble", "unknown"
                except ValueError:
                    pass
            return "esriFieldTypeString", "unknown"

        fields = []
        for i, h in enumerate(headers):
            v = sample[i] if i < len(sample) else ""
            esri_type, loc_type = _infer_type(h, v)
            field: dict[str, Any] = {
                "name": h,
                "type": esri_type,
                "alias": h,
                "nullable": True,
                "editable": True,
                "domain": None,
                "defaultValue": None,
                "locationType": loc_type,
            }
            if esri_type == "esriFieldTypeString":
                field["length"] = 256
            fields.append(field)

        display = headers[0] if headers else service_name
        return {
            "id": 0,
            "name": service_name,
            "type": "Table",
            "displayField": display,
            "description": "",
            "copyrightText": "",
            "defaultVisibility": True,
            "relationships": [],
            "isDataVersioned": False,
            "supportsAppend": True,
            "supportsCalculate": True,
            "supportsStatistics": True,
            "supportsAdvancedQueries": True,
            "supportsValidateSql": True,
            "supportsCoordinatesQuantization": True,
            "hasAttachments": False,
            "htmlPopupType": "",
            "hasM": False,
            "hasZ": False,
            "globalIdField": "",
            "typeIdField": "",
            "fields": fields,
            "indexes": [],
            "types": [],
            "templates": [
                {
                    "name": "New Feature",
                    "description": "",
                    "drawingTool": "esriFeatureEditToolPoint",
                    "prototype": {"attributes": {h: None for h in headers}},
                }
            ],
            "supportedQueryFormats": "JSON, geoJSON, PBF",
            "maxRecordCount": -1,
            "standardMaxRecordCount": 32000,
            "capabilities": "Create,Delete,Query,Update,Editing",
        }

    def publish_from_item(
        self,
        item_id: str,
        service_type: str = "csv",
        publish_parameters: dict[str, Any] | None = None,
        owner: str | None = None,
    ) -> dict[str, Any]:
        """Publish an uploaded item as a hosted feature service.

        Args:
            item_id: The ID of the uploaded item to publish.
            service_type: The source file type for the publish endpoint.
                Valid values: 'csv', 'shapefile', 'geojson', 'fileGeodatabase',
                'serviceDefinition', 'excel', 'sqliteGeodatabase',
                'featureCollection', 'featureService', 'mapService'.
            publish_parameters: Optional dict for CSV/Shapefile publish config
                (e.g., layer configuration, output name). If 'layerInfo' is
                omitted for a CSV publish, it is auto-generated from the
                CSV headers and first data row.
            owner: Owner username.

        Returns:
            Dict with publish result including service URL.
        """
        if not owner:
            owner = self.username
        if not owner:
            return {"error": "No owner specified."}

        # Resolve owner ID from user_info. ArcGIS Enterprise 12.x requires
        # the user GUID in the URL path, not the username (username returns
        # success but the hosted service is never created on ArcGIS Server).
        owner_id = owner
        if self._user_info and self._user_info.get("id"):
            owner_id = self._user_info["id"]

        data: dict[str, Any] = {
            "itemid": item_id,
            "fileType": service_type,
        }
        params_copy = dict(publish_parameters) if publish_parameters else {}
        # ArcGIS requires publishParameters.type to match the source file
        # type; without it the publish endpoint silently fails with
        # {"services":[{"success":false}]} and no error message.
        params_copy.setdefault("type", service_type)

        # AGOL silently fails CSV publish without a layerInfo that defines
        # fields. Auto-generate one from the CSV content if not provided.
        if service_type == "csv" and "layerInfo" not in params_copy:
            try:
                csv_text = self._fetch_item_text(item_id)
                if csv_text and not csv_text.lstrip().startswith("{"):
                    svc_name = params_copy.get("name", "Service")
                    params_copy["layerInfo"] = self._infer_csv_layer_info(csv_text, svc_name)
            except Exception:
                logger.debug("Could not auto-generate layerInfo for CSV publish", exc_info=True)

        # Recommended defaults observed from the ArcGIS Python API wire format.
        params_copy.setdefault("useBulkInserts", True)
        params_copy.setdefault("sourceUrl", "")
        params_copy.setdefault("maxRecordCount", 1000)
        params_copy.setdefault("columnDelimiter", ",")
        params_copy.setdefault("sourceSR", {"wkid": 4326, "latestWkid": 4326})
        params_copy.setdefault("targetSR", {"wkid": 102100, "latestWkid": 3857})
        params_copy.setdefault("editorTrackingInfo", {
            "enableEditorTracking": False,
            "enableOwnershipAccessControl": False,
            "allowOthersToQuery": True,
            "allowOthersToUpdate": True,
            "allowOthersToDelete": False,
            "allowAnonymousToQuery": True,
            "allowAnonymousToUpdate": True,
            "allowAnonymousToDelete": True,
        })
        data["publishParameters"] = json.dumps(params_copy)

        result = self._sharing_request(
            f"/content/users/{owner_id}/publish",
            params=data,
            method="POST",
        )
        return result or {"error": "Publish failed"}

    def create_service(
        self,
        name: str,
        service_type: str = "Feature Service",
        description: str = "",
        snippet: str = "",
        tags: str = "",
        access: str = "private",
        is_view: bool = False,
        create_parameters: dict[str, Any] | None = None,
        owner: str | None = None,
    ) -> dict[str, Any]:
        """Create an empty hosted feature service.

        Args:
            name: Service name.
            service_type: 'Feature Service' or 'Map Service'.
            description: Service description.
            snippet: Short summary.
            tags: Comma-separated tags.
            access: private, org, or public.
            is_view: Create as a hosted feature layer view.
            create_parameters: Optional JSON dict for advanced schema config.
            owner: Owner username.

        Returns:
            Dict with created service info including service URL.
        """
        if not owner:
            owner = self.username
        if not owner:
            return {"error": "No owner specified."}

        data: dict[str, Any] = {
            "name": name,
            "serviceType": service_type,
            "description": description,
            "access": access,
            "isView": str(is_view).lower(),
        }
        if snippet:
            data["snippet"] = snippet
        if tags:
            data["tags"] = tags
        if create_parameters:
            data["createParameters"] = json.dumps(create_parameters)

        result = self._sharing_request(
            f"/content/users/{owner}/createService",
            params=data,
            method="POST",
        )
        return result or {"error": "Service creation failed"}

    # ------------------------------------------------------------------
    # Layer Metadata
    # ------------------------------------------------------------------

    def describe_layer(
        self,
        service_url: str,
        layer_id: int = 0,
    ) -> dict[str, Any]:
        """Get detailed metadata for a specific layer.

        Fetches field schemas, geometry type, extent, editing capabilities,
        supported operations, relationships, and other layer properties
        from the ArcGIS REST API layer endpoint.

        Reference:
            https://developers.arcgis.com/rest/services-reference/enterprise/layer/
            https://developers.arcgis.com/rest/services-reference/enterprise/map-server/layer/

        Args:
            service_url: The feature service or map service URL
                (e.g. 'https://host/arcgis/rest/services/MyService/FeatureServer').
            layer_id: The layer ID within the service (default 0).

        Returns:
            Dict with layer metadata including fields, geometry, extent,
            editing info, and supported operations.
        """
        url = service_url.rstrip("/") + f"/{layer_id}?f=json"

        try:
            resp = self.service_request(url, "GET", authenticated=True, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                return {"error": data["error"]}

            # Extract structured metadata
            result: dict[str, Any] = {
                "id": data.get("id"),
                "name": data.get("name", ""),
                "type": data.get("type", ""),
                "description": data.get("description", ""),
                "geometry_type": data.get("geometryType", ""),
            }

            # Fields
            fields = data.get("fields", [])
            result["fields"] = [
                {
                    "name": f.get("name", ""),
                    "alias": f.get("alias", ""),
                    "type": f.get("type", ""),
                    "length": f.get("length"),
                    "nullable": f.get("nullable", True),
                    "editable": f.get("editable", True),
                    "default_value": f.get("defaultValue"),
                    "domain": f.get("domain"),
                }
                for f in fields
            ]

            # Edit info
            edit_info = data.get("editingInfo", {})
            result["editing_info"] = {
                "supports_add": data.get("supportsAdd", False),
                "supports_update": data.get("supportsUpdate", False),
                "supports_delete": data.get("supportsDelete", False),
                "supportsrollback_on_failure": data.get(
                    "supportsRollbackOnFailureParameter", False
                ),
                "last_edit_date": _epoch_to_str(
                    edit_info.get("lastEditDate")
                ),
            }

            # Extent
            extent = data.get("extent")
            if extent:
                sr = extent.get("spatialReference", {})
                result["extent"] = {
                    "xmin": extent.get("xmin"),
                    "ymin": extent.get("ymin"),
                    "xmax": extent.get("xmax"),
                    "ymax": extent.get("ymax"),
                    "spatial_reference": sr.get("wkid", sr.get("wkt", "")),
                }

            # Max record count
            result["max_record_count"] = data.get("maxRecordCount", 0)

            # Supports pagination
            result["supports_pagination"] = data.get(
                "supportsPagination", False
            )

            # Drawing info (renderer)
            drawing_info = data.get("drawingInfo")
            if drawing_info:
                renderer = drawing_info.get("renderer", {})
                result["renderer"] = {
                    "type": renderer.get("type", ""),
                    "label": renderer.get("label", ""),
                }

            # Relationships
            relationships = data.get("relationships", [])
            if relationships:
                result["relationships"] = [
                    {
                        "id": r.get("id"),
                        "name": r.get("name", ""),
                        "related_table_id": r.get("relatedTableId"),
                        "cardinality": r.get("cardinality", ""),
                        "key_field": r.get("keyField", ""),
                    }
                    for r in relationships
                ]

            # Subtypes
            subtypes = data.get("subtypes", [])
            if subtypes:
                result["subtypes"] = [
                    {
                        "code": s.get("code"),
                        "name": s.get("name", ""),
                    }
                    for s in subtypes
                ]

            # Domains
            domains = data.get("domains", [])
            if domains:
                result["domains"] = [
                    {
                        "name": d.get("name", ""),
                        "type": d.get("type", ""),
                        "field_name": d.get("fieldName", ""),
                    }
                    for d in domains
                ]

            return result

        except requests.exceptions.RequestException as e:
            logger.error("describe_layer failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            return {"error": "Non-JSON response from service"}

    # ------------------------------------------------------------------
    # Geoprocessing (Phase 3)
    # ------------------------------------------------------------------

    def get_gp_task_info(
        self,
        gp_url: str,
    ) -> dict[str, Any]:
        """Get metadata for a geoprocessing service or specific task.

        When given a GPServer URL (ending in /GPServer), lists all available
        tasks. When given a task-specific URL (ending in /GPServer/TaskName),
        returns the detailed parameter schema for that task.

        Reference:
            https://developers.arcgis.com/rest/services-reference/enterprise/gp-server/
            https://developers.arcgis.com/rest/services-reference/enterprise/gp-task/

        Args:
            gp_url: The GP service REST endpoint. Can be:
                - GPServer root: 'https://host/arcgis/rest/services/MyGP/GPServer'
                - Specific task: 'https://host/arcgis/rest/services/MyGP/GPServer/MyTask'

        Returns:
            Dict with task list or detailed parameter schema.
        """
        url = gp_url.rstrip("/") + "?f=json"
        if self.token:
            url += f"&token={self.token}"

        try:
            resp = self.service_request(url, "GET", timeout=30)
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                return {"error": data["error"]}

            # Check if this is a task-specific URL or GPServer root
            # GPServer root has a 'tasks' array; task-specific has 'parameters'
            if "parameters" in data:
                # This is a specific GP task
                return self._parse_gp_task(data, gp_url)
            elif "tasks" in data:
                # GPServer root — list all tasks
                tasks = data["tasks"]
                result: dict[str, Any] = {
                    "name": data.get("serviceName", ""),
                    "description": data.get("description", ""),
                    "tasks": [],
                }
                for task in tasks:
                    task_name = task.get("name", "")
                    result["tasks"].append({
                        "name": task_name,
                        "display_name": task.get("displayName", ""),
                        "task_url": gp_url.rstrip("/") + f"/{task_name}",
                    })
                return result
            else:
                return {"error": "Unrecognized GP service response format"}

        except requests.exceptions.RequestException as e:
            logger.error("get_gp_task_info failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            return {"error": "Non-JSON response from GP service"}

    def _parse_gp_task(self, data: dict[str, Any], gp_url: str) -> dict[str, Any]:
        """Parse a single GP task's metadata into a structured dict."""
        result: dict[str, Any] = {
            "name": data.get("name", ""),
            "display_name": data.get("displayName", ""),
            "description": data.get("description", ""),
            "help_url": data.get("helpUrl", ""),
            "execution_type": data.get(
                "executionType", "esriExecutionTypeSynchronous"
            ),
            "category": data.get("category", ""),
            "parameters": [],
        }

        for param in data.get("parameters", []):
            p: dict[str, Any] = {
                "name": param.get("name", ""),
                "display_name": param.get("displayName", ""),
                "data_type": param.get("dataType", ""),
                "direction": param.get("direction", ""),
                "default_value": param.get("defaultValue"),
                "parameter_type": param.get("parameterType", ""),
                "category": param.get("category", ""),
            }
            result["parameters"].append(p)

        return result

    def execute_gp_task(
        self,
        gp_url: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute a synchronous geoprocessing task.

        Args:
            gp_url: The GP service REST endpoint (e.g.,
                'https://server/arcgis/rest/services/MyGP/GPServer/MyTask').
            params: Input parameters as a dict.

        Returns:
            Dict with results (outputs, messages).
        """
        url = gp_url.rstrip("/") + "/execute"
        request_params: dict[str, Any] = {"f": "json"}
        if self.token:
            request_params["token"] = self.token
        if params:
            for k, v in params.items():
                request_params[k] = v if isinstance(v, str) else json.dumps(v)

        try:
            resp = self.service_request(url, "POST", data=request_params, timeout=300)
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                return {"error": data["error"]}
            return {
                "status": data.get("executionType", "esriExecutionTypeSynchronous"),
                "results": data.get("results", []),
                "messages": data.get("messages", []),
            }
        except requests.exceptions.RequestException as e:
            logger.error("GP task failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            return {"error": "Non-JSON response from GP service"}

    def submit_gp_job(
        self,
        gp_url: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Submit an asynchronous geoprocessing job.

        Args:
            gp_url: The GP service REST endpoint.
            params: Input parameters as a dict.

        Returns:
            Dict with job ID and status URL for polling.
        """
        url = gp_url.rstrip("/") + "/submitJob"
        request_params: dict[str, Any] = {"f": "json"}
        if self.token:
            request_params["token"] = self.token
        if params:
            for k, v in params.items():
                request_params[k] = v if isinstance(v, str) else json.dumps(v)

        try:
            resp = self.service_request(url, "POST", data=request_params, timeout=120)
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                return {"error": data["error"]}
            job_id = data.get("jobId", "")
            return {
                "job_id": job_id,
                "job_status": data.get("jobStatus", "esriJobSubmitted"),
                "status_url": gp_url.rstrip("/") + f"/jobs/{job_id}",
            }
        except requests.exceptions.RequestException as e:
            logger.error("GP job submission failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            return {"error": "Non-JSON response from GP service"}

    def get_gp_job_status(
        self,
        gp_url: str,
        job_id: str,
    ) -> dict[str, Any]:
        """Get the status of an asynchronous geoprocessing job.

        Args:
            gp_url: The GP service REST endpoint.
            job_id: The job ID returned by submit_gp_job.

        Returns:
            Dict with job status, messages, and results (if complete).
        """
        url = gp_url.rstrip("/") + f"/jobs/{job_id}?f=json"
        if self.token:
            url += f"&token={self.token}"

        try:
            resp = self.service_request(url, "GET", timeout=60)
            resp.raise_for_status()
            data = resp.json()
            if "error" in data:
                return {"error": data["error"]}
            return {
                "job_id": job_id,
                "job_status": data.get("jobStatus", ""),
                "messages": data.get("messages", []),
                "results": data.get("results", {}),
            }
        except requests.exceptions.RequestException as e:
            logger.error("GP job status check failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            return {"error": "Non-JSON response from GP service"}

    # ------------------------------------------------------------------
    # Portal Admin (Phase 3)
    # ------------------------------------------------------------------

    def portal_system_info(self) -> dict[str, Any]:
        """Get portal system/version information (requires admin access)."""
        result = self.admin_request("")
        if not result:
            return {"error": "Could not retrieve portal system info"}
        if "error" in result:
            return result
        return {
            "status": "ok",
            "portal_version": result.get("currentVersion", ""),
            "full_version": result.get("fullVersion", ""),
            "portal_id": result.get("portalId", ""),
            "name": result.get("name", ""),
            "hosting_server_url": result.get("housingServerVersion", ""),
            "platform": result.get("platform", ""),
            "auth_mode": result.get("authMode", ""),
            "available_languages": result.get("availableLanguages", []),
        }

    def list_licenses(self) -> dict[str, Any]:
        """Get license information (requires admin access).

        Returns:
            Dict with license information for the organization.
        """
        result = self.admin_request("/license")
        if not result:
            return {"error": "Could not retrieve license info"}
        return result

    def portal_usage(
        self,
        start_time: str | None = None,
        end_time: str | None = None,
        period: str = "1d",
        host_type: str = "portal",
    ) -> dict[str, Any]:
        """Get portal usage statistics (requires admin access).

        Args:
            start_time: Start time as epoch ms or ISO string. Defaults to 30 days ago.
            end_time: End time as epoch ms or ISO string. Defaults to now.
            period: Aggregation period, 1d, 1w, 1M (1d recommended).
            host_type: 'portal' or 'server'.

        Returns:
            Dict with usage statistics.
        """
        params: dict[str, Any] = {
            "period": period,
            "hostingServerType": host_type,
        }
        if start_time:
            params["startTime"] = start_time
        if end_time:
            params["endTime"] = end_time

        result = self.admin_request("/portalusage", params=params)
        if not result:
            return {"error": "Could not retrieve usage stats"}
        return result

    # ------------------------------------------------------------------
    # Map Export
    # ------------------------------------------------------------------

    def export_map_image(
        self,
        service_url: str,
        bbox: str | None = None,
        width: int = 800,
        height: int = 600,
        image_sr: str = "4326",
        format: str = "png",
        dpi: int = 96,
        transparent: bool = False,
        layers: str | None = None,
        where: str | None = None,
    ) -> dict[str, Any]:
        """Export a map image from a MapServer or FeatureServer.

        Calls the /export endpoint and saves the resulting image to a
        temp file. Works with both ArcGIS Online and Enterprise Portal.

        Args:
            service_url: Full URL to a MapServer or FeatureServer
                (e.g. https://services.arcgis.com/.../MapServer)
            bbox: Bounding box as 'xmin,ymin,xmax,ymax'. If None, uses
                the service's default full extent.
            width: Image width in pixels (default 800).
            height: Image height in pixels (default 600).
            image_sr: Spatial reference for the output image (default 4326).
            format: Image format - 'png', 'jpg', 'gif', 'pdf', 'svg'
                (default 'png').
            dpi: Image DPI (default 96).
            transparent: If true, background is transparent.
            layers: Layer visibility filter, e.g. 'show:0,1' or 'hide:2'.
            where: SQL where clause to filter features (only layers
                that support this).

        Returns:
            Dict with file_path, width, height, format, extent, and URL.
        """
        if not self.is_connected:
            return {"error": "Not connected. Call connect_portal first."}

        # Normalize service URL
        svc = service_url.rstrip("/")
        if not svc.endswith("/MapServer") and not svc.endswith("/FeatureServer"):
            svc = f"{svc}/MapServer"

        # FeatureServer does NOT support /export for map images.
        # Try swapping to MapServer (many services publish both).
        if svc.endswith("/FeatureServer"):
            ms_url = svc.replace("/FeatureServer", "/MapServer")
            try:
                test_resp = self.service_request(
                    f"{ms_url}/export", "GET",
                    params={"f": "json", "token": self._token},
                    timeout=15,
                )
                test_data = test_resp.json()
                if "error" not in test_data and "supportedExportMapImageFormats" in test_data:
                    svc = ms_url
                else:
                    # MapServer not available; FeatureServer-only service
                    return {
                        "error": (
                            "This service is a FeatureServer which does not "
                            "support map image export. Use a MapServer URL "
                            "instead, or convert via: "
                            f"{ms_url}"
                        )
                    }
            except Exception:
                return {
                    "error": (
                        "FeatureServer does not support /export. "
                        "A MapServer equivalent was not found at: "
                        f"{ms_url}"
                    )
                }

        export_url = f"{svc}/export"

        params: dict[str, Any] = {
            "f": "json",
            "size": f"{width},{height}",
            "imageSR": image_sr,
            "format": format,
            "dpi": dpi,
            "transparent": str(transparent).lower(),
        }

        if self._token:
            params["token"] = self._token

        if bbox:
            params["bbox"] = bbox
        elif not svc.endswith("/FeatureServer"):
            # Some services require bbox. Try to auto-detect from service metadata.
            try:
                # Fetch metadata WITHOUT token first (public services).
                # Token is org-specific and may be rejected by other servers.
                meta_resp = self.service_request(svc, "GET", params={"f": "json"}, timeout=15)
                meta_data = meta_resp.json()
                full_extent = meta_data.get("fullExtent") or meta_data.get("initialExtent")
                if full_extent:
                    params["bbox"] = (
                        f"{full_extent['xmin']},{full_extent['ymin']},"
                        f"{full_extent['xmax']},{full_extent['ymax']}"
                    )
                    sr = full_extent.get("spatialReference", {})
                    if sr.get("wkid"):
                        params["imageSR"] = str(sr["wkid"])
            except Exception:
                pass  # will get a 400 if bbox truly required

        if layers:
            params["layers"] = layers
        if where:
            params["where"] = where

        try:
            resp = self.service_request(export_url, "GET", params=params, timeout=60)
            resp.raise_for_status()
            data = resp.json()

            if "error" in data:
                err = data["error"]
                # 498 = invalid token; retry without token for public services
                if isinstance(err, dict) and err.get("code") == 498:
                    params.pop("token", None)
                    resp = self.service_request(export_url, "GET", params=params, timeout=60)
                    resp.raise_for_status()
                    data = resp.json()
                else:
                    return {"error": err}

            image_href = data.get("href")
            if not image_href:
                return {"error": "No image URL returned by export endpoint"}

            # Download the actual image
            img_resp = self.service_request(image_href, "GET", timeout=60)
            img_resp.raise_for_status()

            # Save to temp file
            import tempfile
            ext = format.lower()
            if ext == "jpg":
                ext = "jpeg"
            suffix = f".{'jpg' if ext == 'jpeg' else ext}"
            tmp = tempfile.NamedTemporaryFile(
                suffix=suffix,
                prefix="arcgis_export_",
                delete=False,
                dir=os.path.join(
                    os.path.dirname(os.path.abspath(__file__)), ".."
                ),
            )
            tmp.write(img_resp.content)
            tmp.close()

            result = {
                "file_path": tmp.name,
                "width": data.get("width", width),
                "height": data.get("height", height),
                "format": format,
                "service_url": svc,
            }

            # Include extent if returned
            extent = data.get("extent")
            if extent:
                result["extent"] = extent

            return result

        except requests.exceptions.RequestException as e:
            return {"error": f"Export request failed: {e}"}
        except json.JSONDecodeError:
            return {"error": "Export endpoint returned non-JSON response"}

    # ------------------------------------------------------------------
    # Content Management (v1.4.0)
    # ------------------------------------------------------------------

    def clone_item(
        self,
        item_id: str,
        new_title: str | None = None,
        new_owner: str | None = None,
        folder: str | None = None,
    ) -> dict[str, Any]:
        """Clone an item within the same portal.

        Creates a copy of the item with its data (web maps, apps, etc.).
        The new item gets a new ID but same type, tags, description, and access.

        Args:
            item_id: The ID of the item to clone.
            new_title: Title for the clone. Defaults to original title + " (Copy)".
            new_owner: Owner of the clone. Defaults to connected user.
            folder: Folder to place the clone in. Defaults to root.

        Returns:
            Dict with new item info (id, item, owner, folder, etc.).
        """
        # Get original item details
        item_info = self.get_item_details(item_id)
        if not item_info or "error" in item_info:
            return {"error": f"Could not retrieve item {item_id}: {item_info}"}

        item_type = item_info.get("type", "")
        title = new_title or f"{item_info.get('title', 'Untitled')} (Copy)"
        tags = item_info.get("tags", "")
        if isinstance(tags, list):
            tags = ",".join(tags)
        description = item_info.get("description", "")
        snippet = item_info.get("snippet", "")
        access = item_info.get("access", "private")

        target_owner = new_owner or self.username
        if not target_owner:
            return {"error": "No owner specified and not connected as a user."}

        # Get item data (web map definitions, app configs, etc.)
        item_data = self.get_item_data(item_id)
        data_json = ""
        if item_data and "error" not in item_data:
            import json as _json
            data_json = _json.dumps(item_data)

        # Create the clone
        params: dict[str, Any] = {
            "title": title,
            "type": item_type,
            "access": access,
            "f": "json",
        }
        if tags:
            params["tags"] = tags
        if description:
            params["description"] = description
        if snippet:
            params["snippet"] = snippet
        if folder:
            params["folder"] = folder
        if data_json:
            params["text"] = data_json

        result = self._sharing_request(
            f"/content/users/{target_owner}/addItem",
            params=params,
            method="POST",
        )
        return result or {"error": "Clone failed"}

    def move_items(
        self,
        item_ids: list[str],
        target_owner: str,
        source_owner: str | None = None,
    ) -> dict[str, Any]:
        """Move items from one user to another (reassign ownership).

        Uses the portal sharing API /transfer endpoint.

        Args:
            item_ids: List of item IDs to move.
            target_owner: Username to transfer items to.
            source_owner: Current owner. If not provided, uses connected user.

        Returns:
            Dict with succeeded/failed counts and per-item results.
        """
        if not source_owner:
            source_owner = self.username
        if not source_owner:
            return {"error": "No source owner specified and not connected as a user."}

        import json as _json

        items_payload = [{"itemId": iid, "targetOwner": target_owner} for iid in item_ids]
        result = self._sharing_request(
            f"/content/users/{source_owner}/transfer",
            params={"items": _json.dumps(items_payload)},
            method="POST",
        )

        if not result or "error" in result:
            return {"error": f"Transfer failed: {result}"}

        # Parse results
        transfer_results = result.get("results", [])
        succeeded = []
        failed = []
        for r in transfer_results:
            iid = r.get("itemId", "")
            if r.get("success"):
                succeeded.append(iid)
            else:
                failed.append({"item_id": iid, "error": r.get("error", {}).get("message", "Unknown error")})

        return {
            "total": len(item_ids),
            "succeeded_count": len(succeeded),
            "failed_count": len(failed),
            "succeeded": succeeded,
            "failed": failed,
        }

    def check_service_health(
        self,
        service_url: str,
        timeout: int = 10,
    ) -> dict[str, Any]:
        """Check the health of a GIS service endpoint.

        Pings the service and returns status, latency, and basic metadata.

        Args:
            service_url: The service URL to check (FeatureServer, MapServer, etc.).
            timeout: Request timeout in seconds (default 10).

        Returns:
            Dict with status, latency_ms, status_code, available, and service info.
        """
        import time

        # Validate the supplied base URL, then add ArcGIS response format as a parameter.
        url = normalize_service_url(service_url)
        params = {"f": "json"}

        start = time.monotonic()
        try:
            resp = self.service_request(url, "GET", params=params, timeout=timeout)
            latency_ms = round((time.monotonic() - start) * 1000)
            status_code = resp.status_code

            if status_code != 200:
                return {
                    "status": "error",
                    "available": False,
                    "status_code": status_code,
                    "latency_ms": latency_ms,
                    "error": f"HTTP {status_code}",
                    "service_url": service_url,
                }

            data = resp.json()
            if "error" in data:
                return {
                    "status": "ok",
                    "available": True,
                    "status_code": status_code,
                    "latency_ms": latency_ms,
                    "error": data["error"],
                    "service_url": service_url,
                }

            return {
                "status": "ok",
                "available": True,
                "status_code": status_code,
                "latency_ms": latency_ms,
                "service_url": service_url,
                "service_name": data.get("serviceDescription", ""),
                "service_type": data.get("mapName", ""),
                "version": data.get("currentVersion", ""),
                "max_record_count": data.get("maxRecordCount", 0),
                "has_capabilities": bool(data.get("capabilities", "")),
                "capabilities": data.get("capabilities", ""),
            }
        except requests.exceptions.Timeout:
            latency_ms = round((time.monotonic() - start) * 1000)
            return {
                "status": "error",
                "available": False,
                "status_code": 0,
                "latency_ms": latency_ms,
                "error": "Request timed out",
                "service_url": service_url,
            }
        except requests.exceptions.ConnectionError as e:
            latency_ms = round((time.monotonic() - start) * 1000)
            return {
                "status": "error",
                "available": False,
                "status_code": 0,
                "latency_ms": latency_ms,
                "error": f"Connection failed: {e}",
                "service_url": service_url,
            }
        except Exception as e:
            latency_ms = round((time.monotonic() - start) * 1000)
            return {
                "status": "error",
                "available": False,
                "status_code": 0,
                "latency_ms": latency_ms,
                "error": str(e),
                "service_url": service_url,
            }

    # ------------------------------------------------------------------
    # Server Administration (v1.15.0)
    # ------------------------------------------------------------------

    @staticmethod
    def _service_url_to_admin(service_url: str) -> str:
        """Convert a public service URL to its admin endpoint equivalent.

        e.g. https://host/arcgis/rest/services/Folder/Name.FeatureServer
          -> https://host/arcgis/admin/services/Folder/Name.FeatureServer
        """
        url = service_url.rstrip("/")
        if "/rest/services/" in url:
            url = url.replace("/rest/services/", "/admin/services/")
        return url

    def list_server_services(self, folder: str = "") -> dict[str, Any]:
        """List services on the hosting server (requires admin privileges).

        Args:
            folder: Folder name to list (empty = root folder). Use "*" for all.

        Returns:
            Dict with services array and folder listing.
        """
        admin_url = self._get_server_admin_url()
        if not admin_url:
            return {"error": "Server admin URL unavailable (not connected or derivation failed)"}
        endpoint = f"{admin_url}/services/{folder}" if folder else f"{admin_url}/services"
        return self._server_admin_request(endpoint) or {"error": "Request failed"}

    def get_service_details(self, service_url: str) -> dict[str, Any]:
        """Get full admin configuration of a service (requires admin).

        Args:
            service_url: Full service URL (e.g. .../FeatureServer)

        Returns:
            Service configuration JSON. Stopped services return
            {"status": "error"} from the server — expected behavior.
        """
        return self._server_admin_request(self._service_url_to_admin(service_url)) or {
            "error": "Request failed",
        }

    def start_service(self, service_url: str) -> dict[str, Any]:
        """Start a stopped service on the hosting server (requires admin).

        Args:
            service_url: Full service URL (e.g. .../FeatureServer)

        Returns:
            Start status from the server.
        """
        url = f"{self._service_url_to_admin(service_url)}/start"
        return self._server_admin_request(url, method="POST") or {"error": "Request failed"}

    def stop_service(self, service_url: str) -> dict[str, Any]:
        """Stop a service on the hosting server (requires admin).

        Args:
            service_url: Full service URL (e.g. .../FeatureServer)

        Returns:
            Stop status from the server.
        """
        url = f"{self._service_url_to_admin(service_url)}/stop"
        return self._server_admin_request(url, method="POST") or {"error": "Request failed"}

    def list_server_machines(self) -> dict[str, Any]:
        """List machines in the hosting server site (requires admin).

        Returns:
            Machine list with names, roles, and statuses.
        """
        admin_url = self._get_server_admin_url()
        if not admin_url:
            return {"error": "Server admin URL unavailable (not connected or derivation failed)"}
        return self._server_admin_request(f"{admin_url}/machines") or {"error": "Request failed"}

    def list_data_stores(self) -> dict[str, Any]:
        """List registered data stores on the hosting server (requires admin).

        Returns:
            Data items array (databases, folders, cloud stores) with names,
            types, and connection info.
        """
        admin_url = self._get_server_admin_url()
        if not admin_url:
            return {"error": "Server admin URL unavailable (not connected or derivation failed)"}
        return self._server_admin_request(f"{admin_url}/data/items") or {"error": "Request failed"}

    def apply_edits(
        self,
        service_url: str,
        layer_id: int,
        adds: str | None = None,
        updates: str | None = None,
        deletes: str | None = None,
        rollback_on_failure: bool = True,
    ) -> dict[str, Any]:
        """Apply adds/updates/deletes to a feature layer in one transaction.

        Args:
            service_url: Feature service URL
            layer_id: Layer ID
            adds: JSON array string of features to add
            updates: JSON array string of features to update (each needs OBJECTID)
            deletes: Comma-separated OBJECTIDs to delete
            rollback_on_failure: Roll back the whole transaction if any edit fails

        Returns:
            Dict with addResults, updateResults, deleteResults arrays.
        """
        if not adds and not updates and not deletes:
            return {"error": "Provide at least one of adds, updates, deletes"}

        url = f"{service_url.rstrip('/')}/{layer_id}/applyEdits"
        data: dict[str, Any] = {
            "f": "json",
            "rollbackOnFailure": str(rollback_on_failure).lower(),
        }
        if adds:
            data["adds"] = adds
        if updates:
            data["updates"] = updates
        if deletes:
            data["deletes"] = deletes
        t = self.token
        if t:
            data["token"] = t
        try:
            resp = self.service_request(url, "POST", data=data, timeout=60)
            resp.raise_for_status()
            result = resp.json()
            if "error" in result:
                return {"error": result["error"]}
            return result
        except requests.exceptions.RequestException as e:
            return {"error": str(e)}

    def get_item_thumbnail(self, item_id: str) -> dict[str, Any]:
        """Download an item's thumbnail image to a local file.

        Args:
            item_id: The item ID

        Returns:
            Dict with the local file path and size, or error.
        """
        import tempfile
        from pathlib import Path

        # Item IDs are 32 hex characters. Strict validation keeps a hostile
        # item_id from escaping the thumbnails folder via the local filename
        # or skewing the REST URL path below.
        if not re.fullmatch(r"[0-9a-fA-F]{32}", item_id or ""):
            return {"error": "item_id must be a 32-character hex ArcGIS item ID"}

        details = self.get_item_details(item_id)
        if not details or "error" in details:
            return {"error": f"Could not retrieve item {item_id}"}

        thumb_name = details.get("thumbnail", "")
        if not thumb_name:
            return {"error": "Item has no thumbnail"}

        # Thumbnail may be a bare filename (relative to the sharing REST info
        # endpoint) or an absolute URL (some items store full URLs).
        if thumb_name.startswith("http"):
            thumb_url = thumb_name
        else:
            thumb_url = (
                f"{self.sharing_url.rstrip('/')}/content/items/"
                f"{item_id}/info/{thumb_name}"
            )

        try:
            resp = self._portal_request(thumb_url, "GET", timeout=30)
            resp.raise_for_status()
        except requests.exceptions.RequestException as e:
            return {"error": f"Thumbnail download failed: {e}"}

        out_dir = Path(tempfile.gettempdir()) / "arcgis_portal_mcp" / "thumbnails"
        out_dir.mkdir(parents=True, exist_ok=True)
        filename = thumb_name.split("/")[-1].split("?")[0] or f"{item_id}.png"
        # Sanitize the portal-provided name to a safe basename charset so a
        # crafted thumbnail name cannot introduce separators or traversal.
        filename = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or f"{item_id}.png"
        out_path = out_dir / f"{item_id.lower()}_{filename}"
        out_path.write_bytes(resp.content)
        return {"file_path": str(out_path), "bytes": len(resp.content)}

    # ------------------------------------------------------------------
    # Batch Operations (Phase 3)
    # ------------------------------------------------------------------

    def batch_delete_items(
        self,
        item_ids: list[str],
        owner: str | None = None,
    ) -> dict[str, Any]:
        """Delete multiple items at once.

        Args:
            item_ids: List of item IDs to delete.
            owner: Owner username. If not provided, looks up each item.

        Returns:
            Dict with per-item results.
        """
        results: dict[str, Any] = {"succeeded": [], "failed": []}
        for item_id in item_ids:
            res = self.delete_item(item_id, owner=owner)
            if res and "error" not in res:
                results["succeeded"].append(item_id)
            else:
                results["failed"].append({
                    "item_id": item_id,
                    "error": res.get("error", "Unknown error") if res else "No response",
                })
        results["total"] = len(item_ids)
        results["succeeded_count"] = len(results["succeeded"])
        results["failed_count"] = len(results["failed"])
        return results

    def batch_share_items(
        self,
        item_ids: list[str],
        owner: str | None = None,
        everyone: bool = False,
        org: bool = False,
        groups: str | None = None,
    ) -> dict[str, Any]:
        """Share or unshare multiple items.

        Args:
            item_ids: List of item IDs to share.
            owner: Owner username.
            everyone: Share with everyone (public).
            org: Share with the organization.
            groups: Comma-separated group IDs.

        Returns:
            Dict with per-item results.
        """
        results: dict[str, Any] = {"succeeded": [], "failed": []}
        for item_id in item_ids:
            res = self.share_item(
                item_id, owner=owner, everyone=everyone, org=org, groups=groups,
            )
            if res and "error" not in res:
                results["succeeded"].append(item_id)
            else:
                results["failed"].append({
                    "item_id": item_id,
                    "error": res.get("error", "Unknown error") if res else "No response",
                })
        results["total"] = len(item_ids)
        results["succeeded_count"] = len(results["succeeded"])
        results["failed_count"] = len(results["failed"])
        return results

    def batch_update_items(
        self,
        item_ids: list[str],
        owner: str | None = None,
        title: str | None = None,
        description: str | None = None,
        snippet: str | None = None,
        tags: str | None = None,
        access: str | None = None,
    ) -> dict[str, Any]:
        """Update properties of multiple items.

        Args:
            item_ids: List of item IDs to update.
            owner: Owner username.
            title: New title (applied to all items).
            description: New description.
            snippet: New snippet/summary.
            tags: New comma-separated tags.
            access: New access level.

        Returns:
            Dict with per-item results.
        """
        results: dict[str, Any] = {"succeeded": [], "failed": []}
        for item_id in item_ids:
            res = self.update_item(
                item_id, owner=owner, title=title, description=description,
                snippet=snippet, tags=tags, access=access,
            )
            if res and "error" not in res:
                results["succeeded"].append(item_id)
            else:
                results["failed"].append({
                    "item_id": item_id,
                    "error": res.get("error", "Unknown error") if res else "No response",
                })
        results["total"] = len(item_ids)
        results["succeeded_count"] = len(results["succeeded"])
        results["failed_count"] = len(results["failed"])
        return results

    # ------------------------------------------------------------------
    # Internal methods
    # ------------------------------------------------------------------

    def _set_portal_url(self, portal_url: str) -> None:
        """Validate and set portal and sharing URLs from a base URL."""
        normalized_url = validate_portal_destination(
            portal_url,
            allowlist=os.environ.get("MCP_ALLOWED_PORTAL_URLS", ""),
        )
        if self.portal_url and normalized_url != self.portal_url:
            # Never carry an old Portal's token or reconnect credentials over
            # to a new destination, including when the new login later fails.
            self._token = None
            self._token_expires = None
            self._username = None
            self._user_info = None
            self._auth_method = None
            self._reconnect_params = {}
        self.portal_url = normalized_url
        self.sharing_url = f"{self.portal_url}/sharing/rest"
        self._server_admin_url = ""
        self._service_roots = None
        self._server_admin_roots = []
        self._hosting_admin_roots = []
        self._portal_org_id = None

    def _sharing_request(
        self,
        endpoint: str,
        params: dict[str, Any] | None = None,
        token: str | None = None,
        method: str = "GET",
        _retried: bool = False,
    ) -> dict[str, Any] | None:
        """Internal Sharing API request."""
        url = f"{self.sharing_url}{endpoint}"
        params = dict(params or {})
        params["f"] = "json"

        t = token if token is not None else self.token

        try:
            request_options = {
                "authenticated": bool(t),
                "token": token,
                "timeout": 30,
            }
            if method.upper() == "GET":
                resp = self._portal_request(url, "GET", params=params, **request_options)
            else:
                resp = self._portal_request(url, "POST", data=params, **request_options)

            resp.raise_for_status()
            data = resp.json()

            # Check for auth errors (code 498 = invalid token, or error message)
            error = data.get("error")
            if error:
                error_code = error.get("code") if isinstance(error, dict) else 0
                error_msg = error.get("message", str(error)) if isinstance(error, dict) else str(error)
                is_auth_error = (
                    error_code in (498, 499)
                    or "Invalid token" in str(error_msg)
                    or "token expired" in str(error_msg).lower()
                )
                if is_auth_error and not _retried and self._try_reconnect():
                    return self._sharing_request(
                        endpoint, params=params, token=None,
                        method=method, _retried=True,
                    )
                logger.warning("Sharing API error at %s: %s", endpoint, error)
                return {"error": error}

            return data
        except requests.exceptions.RequestException as e:
            logger.error("Sharing API request failed: %s", e)
            return {"error": str(e)}
        except json.JSONDecodeError:
            logger.error("Sharing API returned non-JSON at %s", endpoint)
            return {"error": "Non-JSON response"}

    # ------------------------------------------------------------------
    # v1.5.0: Relationship & Dependency Analysis Tools
    # ------------------------------------------------------------------

    # ----- Tool 1: Item Relationship Explorer -----

    def explore_item_relationships(self, item_id: str) -> dict[str, Any]:
        """Get all relationships for a portal item, walking both directions.

        Queries the /content/items/{id}/relatedItems endpoint for forward
        relationships, then queries each related item for reverse relationships.

        Args:
            item_id: The ID of the item to explore.

        Returns:
            Dict with item info and its relationships, or error dict.
        """
        try:
            # Get base item details first
            item_info = self._sharing_request(f"/content/items/{item_id}")
            if not item_info or "error" in item_info:
                error_msg = (item_info.get("error", "Item not found")
                             if item_info else "No response")
                return {"error": error_msg}

            relationships = []

            # Forward relationships (items this item relates TO)
            forward = self._sharing_request(
                f"/content/items/{item_id}/relatedItems"
            )
            if forward and "relatedItems" in forward:
                for related in forward["relatedItems"]:
                    relationships.append({
                        "related_item_id": related.get("id", ""),
                        "related_title": related.get("title", ""),
                        "related_type": related.get("type", ""),
                        "relationship_type": related.get("relationshipType", ""),
                        "direction": "forward",
                    })

            # Reverse relationships (items that relate TO this item)
            reverse = self._sharing_request(
                f"/content/items/{item_id}/relatedItems",
                params={"direction": "reverse"},
            )
            if reverse and "relatedItems" in reverse:
                for related in reverse["relatedItems"]:
                    relationships.append({
                        "related_item_id": related.get("id", ""),
                        "related_title": related.get("title", ""),
                        "related_type": related.get("type", ""),
                        "relationship_type": related.get("relationshipType", ""),
                        "direction": "reverse",
                    })

            return {
                "item_id": item_id,
                "title": item_info.get("title", ""),
                "type": item_info.get("type", ""),
                "owner": item_info.get("owner", ""),
                "relationships": relationships,
                "total_relationships": len(relationships),
            }

        except Exception as e:
            return {"error": str(e)}

    # ----- Tool 2: Group Membership Auditor -----

    def audit_group_members(self, group_id: str) -> dict[str, Any]:
        """List all members of a group with their roles and details.

        Paginates through /content/groups/{id}/users to get every member.

        Args:
            group_id: The ID of the group to audit.

        Returns:
            Dict with group info and full member listing, or error dict.
        """
        try:
            # Get group metadata
            group_info = self._sharing_request(f"/content/groups/{group_id}")
            if not group_info or "error" in group_info:
                error_msg = (group_info.get("error", "Group not found")
                             if group_info else "No response")
                return {"error": error_msg}

            # Paginate through all members
            members = []
            start = 1
            num = 100  # max per page

            while True:
                users_resp = self._sharing_request(
                    f"/content/groups/{group_id}/users",
                    params={"start": start, "num": num},
                )

                if not users_resp or "error" in users_resp:
                    break

                batch = users_resp.get("users", [])
                if not batch:
                    break

                for user in batch:
                    members.append({
                        "username": user.get("username", ""),
                        "full_name": user.get("fullName", ""),
                        "email": user.get("email", ""),
                        "role": user.get("role", ""),
                        "last_login": user.get("lastLogin", -1),
                        "disabled": user.get("disabled", False),
                    })

                # Advance pagination
                next_start = users_resp.get("nextStart", 0)
                total = users_resp.get("total", 0)
                if next_start <= 0 or next_start >= total:
                    break
                start = next_start

            return {
                "group_id": group_id,
                "title": group_info.get("title", ""),
                "owner": group_info.get("owner", ""),
                "description": group_info.get("description", ""),
                "access": group_info.get("access", ""),
                "member_count": group_info.get("memberCount", len(members)),
                "members": members,
            }

        except Exception as e:
            return {"error": str(e)}

    # ----- Group Lifecycle (v1.10.0) -----

    def update_group(
        self,
        group_id: str,
        title: str | None = None,
        description: str | None = None,
        access: str | None = None,
        is_invitation_only: bool | None = None,
    ) -> dict[str, Any]:
        """Update group properties.

        Args:
            group_id: The group ID to update.
            title: New group title.
            description: New group description.
            access: New access level (private, org, public).
            is_invitation_only: If True, users must be invited.

        Returns:
            Dict with update result.
        """
        data: dict[str, Any] = {}
        if title is not None:
            data["title"] = title
        if description is not None:
            data["description"] = description
        if access is not None:
            data["access"] = access
        if is_invitation_only is not None:
            data["isInvitationOnly"] = str(is_invitation_only).lower()

        if not data:
            return {"error": "No fields to update"}

        result = self._sharing_request(
            f"/community/groups/{group_id}/update",
            params=data,
            method="POST",
        )
        return result or {"error": "Group update failed"}

    def delete_group(self, group_id: str) -> dict[str, Any]:
        """Delete a group.

        Args:
            group_id: The group ID to delete.

        Returns:
            Dict with delete result.
        """
        result = self._sharing_request(
            f"/community/groups/{group_id}/delete",
            params={},
            method="POST",
        )
        return result or {"error": "Group delete failed"}

    def remove_from_group(self, group_id: str, users: str) -> dict[str, Any]:
        """Remove users from a group.

        Args:
            group_id: The group ID.
            users: Comma-separated usernames to remove.

        Returns:
            Dict with removal results.
        """
        result = self._sharing_request(
            f"/community/groups/{group_id}/removeUsers",
            params={"users": users},
            method="POST",
        )
        return result or {"error": "Remove users failed"}

    def list_group_users(self, group_id: str, max_users: int = 100) -> list[dict[str, Any]]:
        """List users in a specific group.

        Lighter than audit_group_members -- returns just the user list
        without group metadata.

        Args:
            group_id: The group ID.
            max_users: Maximum users to return.

        Returns:
            List of user dicts with username, fullName, role.
        """
        result = self._sharing_request(
            f"/community/groups/{group_id}/users",
            params={"num": max_users},
        )
        if not result or "error" in result:
            return []
        return result.get("users", [])

    def list_user_groups(self, username: str) -> list[dict[str, Any]]:
        """Get all groups a user belongs to.

        Args:
            username: The username to look up.

        Returns:
            List of group dicts (id, title, owner, membershipType).
        """
        result = self._sharing_request(
            f"/community/users/{username}/groups",
            params={"num": 100},
        )
        if not result or "error" in result:
            return []
        return result.get("groups", [])

    def update_user(
        self,
        username: str,
        disabled: bool | None = None,
        role_id: str = "",
    ) -> dict[str, Any]:
        """Update user properties (disable, change role, etc.).

        Uses POST /community/users/{username}/update.

        Args:
            username: The user to update.
            disabled: Set True to disable, False to enable. None = no change.
            role_id: New role ID. Empty = no change.

        Returns:
            Dict with update result.
        """
        data: dict[str, Any] = {}
        if disabled is not None:
            data["userLicense"] = "viewer" if disabled else "editor"  # placeholder
            data["status"] = "disabled" if disabled else "active"
        if role_id:
            data["roleId"] = role_id

        if not data:
            return {"error": "No update parameters provided"}

        result = self._sharing_request(
            f"/community/users/{username}/update",
            params=data,
            method="POST",
        )
        if not result:
            return {"error": f"Failed to update user {username}"}
        if "error" in result:
            return result
        return {"success": True, "username": username, "updated_fields": list(data.keys())}

    # ----- v1.12.0: Bulk Reassign Ownership -----

    def bulk_reassign_ownership(
        self,
        source_owner: str,
        target_owner: str,
        item_types: str = "",
        folder: str = "",
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Find and transfer ALL items owned by source_owner to target_owner.

        Filters by item type and/or folder when specified.

        Args:
            source_owner: Current owner whose items to transfer.
            target_owner: New owner to receive the items.
            item_types: Comma-separated types to filter (empty = all).
            folder: Folder name to filter (empty = all folders + root).
            dry_run: If True, only preview what would be transferred.

        Returns:
            Dict with items found, transfer results, and summary.
        """
        types_list = [t.strip() for t in item_types.split(",") if t.strip()] if item_types else []

        # Search for all items owned by source_owner
        all_items: list[dict[str, Any]] = []
        if types_list:
            per_type = max(200 // len(types_list), 20)
            for t in types_list:
                results = self.search_items(
                    query="*", item_type=t,
                    owner=source_owner, max_items=per_type,
                )
                all_items.extend(results)
        else:
            all_items = self.search_items(
                query="*", owner=source_owner, max_items=500,
            )

        # Filter by folder if specified
        if folder:
            # Fetch items with folder info (need get_item_details for each)
            folder_items = []
            for item in all_items:
                details = self.get_item_details(item.get("id", ""))
                if details and details.get("folder", {}).get("title", "") == folder:
                    folder_items.append(item)
            all_items = folder_items

        item_ids = [i["id"] for i in all_items if i.get("id")]

        if not item_ids:
            return {
                "dry_run": dry_run,
                "source_owner": source_owner,
                "target_owner": target_owner,
                "items_found": 0,
                "items": [],
                "message": f"No items found for user '{source_owner}'"
                + (f" in folder '{folder}'" if folder else "")
                + (f" of types {item_types}" if item_types else ""),
            }

        if dry_run:
            return {
                "dry_run": True,
                "source_owner": source_owner,
                "target_owner": target_owner,
                "items_found": len(item_ids),
                "items": [
                    {"id": i["id"], "title": i.get("title", ""), "type": i.get("type", "")}
                    for i in all_items
                ],
                "message": f"Would transfer {len(item_ids)} items. Set dry_run=false to execute.",
            }

        # Execute transfer
        transfer_result = self.move_items(
            item_ids=item_ids,
            target_owner=target_owner,
            source_owner=source_owner,
        )
        return {
            "dry_run": False,
            "source_owner": source_owner,
            "target_owner": target_owner,
            "transfer_result": transfer_result,
        }

    # ----- v1.12.0: Portal Inventory -----

    def portal_inventory(
        self,
        owner: str = "",
        include_storage: bool = True,
        include_owners: bool = True,
        include_age_distribution: bool = True,
        exclude_system_content: bool = True,
    ) -> dict[str, Any]:
        """Generate a structured inventory of portal content.

        Provides counts by type, by owner, by access level, and
        optional age distribution and storage breakdown.

        Args:
            owner: Filter by owner (empty = all content).
            include_storage: Include storage breakdown (default True).
            include_owners: Include per-owner counts (default True).
            include_age_distribution: Include age buckets (default True).
            exclude_system_content: Filter out Esri system accounts
                (esri_*, portaladmin) that come pre-installed with every
                Enterprise deployment (default True).

        Returns:
            Dict with inventory summary, type/owner/access breakdowns.
        """
        from datetime import datetime, timezone

        # On AGOL, q=* returns 0 items. Use orgid: filter instead.
        effective_query = "*"
        if not owner and self.portal_url and "arcgis.com" in self.portal_url:
            portal_info = self.get_portal_info()
            if portal_info and "id" in portal_info:
                effective_query = f'orgid:"{portal_info["id"]}"'

        all_items = self.search_items(
            query=effective_query, owner=owner or None, max_items=1000,
        )

        if not all_items:
            return {
                "summary": {
                    "total_items": 0,
                    "total_storage_mb": 0.0,
                    "system_items_filtered": 0,
                },
                "by_type": {},
                "by_owner": {},
                "by_access": {},
            }

        # Filter out Esri system accounts (esri_*, portaladmin) that
        # inflate inventory counts on Enterprise deployments.
        _SYSTEM_OWNER_PREFIXES = ("esri_",)
        _SYSTEM_OWNER_NAMES = ("portaladmin",)
        system_items_filtered = 0
        if exclude_system_content:
            filtered = []
            for item in all_items:
                o = item.get("owner", "")
                if o.startswith(_SYSTEM_OWNER_PREFIXES) or o in _SYSTEM_OWNER_NAMES:
                    system_items_filtered += 1
                else:
                    filtered.append(item)
            all_items = filtered

        by_type: dict[str, int] = {}
        by_owner: dict[str, int] = {}
        by_access: dict[str, int] = {}
        age_buckets = {
            "< 30 days": 0,
            "30-90 days": 0,
            "90-180 days": 0,
            "180-365 days": 0,
            "> 1 year": 0,
        }
        total_storage = 0
        now = datetime.now(timezone.utc)

        for item in all_items:
            # Type counts
            t = item.get("type", "Unknown")
            by_type[t] = by_type.get(t, 0) + 1

            # Owner counts
            if include_owners:
                o = item.get("owner", "Unknown")
                by_owner[o] = by_owner.get(o, 0) + 1

            # Access level counts
            # Access isn't in search results; default to "unknown"
            # We'll use the item detail if needed, but for performance
            # skip per-item detail calls here.
            a = "unknown"
            by_access[a] = by_access.get(a, 0) + 1

            # Storage
            if include_storage:
                total_storage += item.get("size", 0)

            # Age distribution
            if include_age_distribution:
                modified_str = item.get("modified", "")
                if modified_str:
                    try:
                        mod_dt = datetime.strptime(
                            modified_str, "%Y-%m-%d %H:%M"
                        ).replace(tzinfo=timezone.utc)
                        days_old = (now - mod_dt).days
                        if days_old < 30:
                            age_buckets["< 30 days"] += 1
                        elif days_old < 90:
                            age_buckets["30-90 days"] += 1
                        elif days_old < 180:
                            age_buckets["90-180 days"] += 1
                        elif days_old < 365:
                            age_buckets["180-365 days"] += 1
                        else:
                            age_buckets["> 1 year"] += 1
                    except (ValueError, TypeError):
                        pass

        # Sort by_type and by_owner descending
        by_type_sorted = dict(sorted(by_type.items(), key=lambda x: x[1], reverse=True))
        by_owner_sorted = dict(sorted(by_owner.items(), key=lambda x: x[1], reverse=True))

        result: dict[str, Any] = {
            "summary": {
                "total_items": len(all_items),
                "total_storage_mb": round(total_storage / (1024 * 1024), 2) if include_storage else None,
                "owner_filter": owner or "(all)",
                "scan_limit": 1000,
                "truncated": len(all_items) >= 1000,
                "system_items_filtered": system_items_filtered,
            },
            "by_type": by_type_sorted,
            "by_access": by_access,
        }
        if include_owners:
            result["by_owner"] = by_owner_sorted
        if include_age_distribution:
            result["age_distribution"] = age_buckets
        return result

    # ----- v1.12.0: Offboard User -----

    def offboard_user(
        self,
        username: str,
        target_owner: str,
        disable_account: bool = True,
        remove_from_groups: bool = True,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Complete user offboarding workflow.

        Chains: list user's items -> transfer to target_owner ->
        remove from all groups -> optionally disable account.

        Args:
            username: The user to offboard.
            target_owner: Who receives the user's content.
            disable_account: Disable the user account after transfer (default True).
            remove_from_groups: Remove user from all groups (default True).
            dry_run: Preview only, no changes made (default True).

        Returns:
            Dict with step-by-step results and summary.
        """
        steps: list[dict[str, Any]] = []
        user_details = self.get_user_details(username)
        if "error" in user_details:
            return {
                "error": f"Could not look up user '{username}': {user_details.get('error', 'unknown')}",
            }

        # Step 1: Discover user's items
        items = self.search_items(query="*", owner=username, max_items=500)
        steps.append({
            "step": 1,
            "action": "discover_items",
            "items_found": len(items),
            "items": [
                {"id": i["id"], "title": i.get("title", ""), "type": i.get("type", "")}
                for i in items
            ],
        })

        # Step 2: Discover user's groups
        groups = []
        if remove_from_groups:
            groups = self.list_user_groups(username)
            # Filter out groups the user owns (cannot remove owner)
            non_owned = [g for g in groups if g.get("owner", "") != username]
            steps.append({
                "step": 2,
                "action": "discover_groups",
                "groups_found": len(groups),
                "groups_removable": len(non_owned),
                "groups_owned_skipped": len(groups) - len(non_owned),
                "groups": [
                    {"id": g["id"], "title": g.get("title", ""), "owner": g.get("owner", "")}
                    for g in groups
                ],
            })

        if dry_run:
            return {
                "dry_run": True,
                "username": username,
                "target_owner": target_owner,
                "disable_account": disable_account,
                "steps": steps,
                "message": "Preview only. Set dry_run=false to execute the offboarding.",
            }

        # Step 3: Transfer items
        if items:
            item_ids = [i["id"] for i in items if i.get("id")]
            transfer = self.move_items(
                item_ids=item_ids,
                target_owner=target_owner,
                source_owner=username,
            )
            steps.append({
                "step": 3,
                "action": "transfer_items",
                "result": transfer,
            })

        # Step 4: Remove from groups
        if remove_from_groups and groups:
            non_owned = [g for g in groups if g.get("owner", "") != username]
            removal_results = []
            for g in non_owned:
                gid = g.get("id", "")
                result = self._sharing_request(
                    f"/community/groups/{gid}/removeUser",
                    params={"users": username},
                    method="POST",
                )
                removal_results.append({
                    "group_id": gid,
                    "group_title": g.get("title", ""),
                    "success": bool(result and not result.get("error")),
                })
            steps.append({
                "step": 4,
                "action": "remove_from_groups",
                "results": removal_results,
            })

        # Step 5: Disable account
        if disable_account:
            update_result = self.update_user(username, disabled=True)
            steps.append({
                "step": 5,
                "action": "disable_account",
                "result": update_result,
            })

        return {
            "dry_run": False,
            "username": username,
            "target_owner": target_owner,
            "steps": steps,
            "message": f"Offboarding complete for '{username}'.",
        }

    # ----- Folder Lifecycle (v1.10.0) -----

    def delete_folder(self, folder_id: str, owner: str | None = None) -> dict[str, Any]:
        """Delete a content folder.

        WARNING: Deleting a folder also deletes all items it contains.

        Args:
            folder_id: The folder ID to delete.
            owner: Folder owner username. Defaults to connected user.

        Returns:
            Dict with delete result.
        """
        user = owner or self.username
        if not user:
            return {"error": "No owner specified and not connected"}
        result = self._sharing_request(
            f"/content/users/{user}/{folder_id}/delete",
            params={},
            method="POST",
        )
        return result or {"error": "Folder delete failed"}

    # ----- User Search (v1.10.0) -----

    def search_users(self, query: str, max_users: int = 100) -> list[dict[str, Any]]:
        """Search portal users by name, email, or username.

        Args:
            query: Search string (matches name, email, username).
            max_users: Maximum results to return.

        Returns:
            List of matching user dicts.
        """
        result = self._sharing_request(
            "/portals/self/users",
            params={"q": query, "num": max_users},
        )
        if not result or "error" in result:
            return []
        return result.get("users", [])

    # ----- Tool 3: Service Dependency Scanner -----

    def scan_service_dependencies(self, service_item_id: str) -> dict[str, Any]:
        """Find all portal items that depend on a given service item.

        Searches for web maps, apps, and dashboards that reference this
        service by URL, and checks explicit item relationships.

        Args:
            service_item_id: The item ID of the service to scan.

        Returns:
            Dict listing all items that depend on this service.
        """
        try:
            # Get the service item details to find its URL
            item_info = self._sharing_request(
                f"/content/items/{service_item_id}"
            )
            if not item_info or "error" in item_info:
                error_msg = (item_info.get("error", "Item not found")
                             if item_info else "No response")
                return {"error": error_msg}

            service_url = item_info.get("url", "")
            service_title = item_info.get("title", "")
            service_type = item_info.get("type", "")

            depended_on_by = []
            seen_ids: set[str] = set()

            # Strategy 1: Search for items referencing this service URL.
            # Extract a searchable portion of the URL (last meaningful segment).
            if service_url:
                url_parts = service_url.rstrip("/").split("/")
                search_term = url_parts[-1] if url_parts else service_url

                search_types = [
                    "Web Map",
                    "Web Mapping Application",
                    "Dashboard",
                    "Web Experience",
                ]
                for item_type in search_types:
                    results = self.search_items(
                        query=f'"{search_term}"',
                        item_type=item_type,
                        max_items=100,
                    )
                    for item in results:
                        item_id = item.get("id", "")
                        if item_id in seen_ids:
                            continue
                        # Verify by checking item data for the service URL
                        item_data = self._sharing_request(
                            f"/content/items/{item_id}/data"
                        )
                        data_str = str(item_data) if item_data else ""
                        if service_url in data_str:
                            seen_ids.add(item_id)
                            depended_on_by.append({
                                "item_id": item_id,
                                "title": item.get("title", ""),
                                "type": item.get("type", ""),
                                "match_method": "url_in_data",
                            })

            # Strategy 2: Check explicit item relationships
            related = self._sharing_request(
                f"/content/items/{service_item_id}/relatedItems"
            )
            if related and "relatedItems" in related:
                for rel in related["relatedItems"]:
                    rel_id = rel.get("id", "")
                    if rel_id not in seen_ids:
                        seen_ids.add(rel_id)
                        depended_on_by.append({
                            "item_id": rel_id,
                            "title": rel.get("title", ""),
                            "type": rel.get("type", ""),
                            "match_method": "related_item",
                        })

            return {
                "service_id": service_item_id,
                "title": service_title,
                "type": service_type,
                "url": service_url,
                "depended_on_by": depended_on_by,
                "dependency_count": len(depended_on_by),
            }

        except Exception as e:
            return {"error": str(e)}

    # ----- Tool 4: Item Impact Analysis -----

    def analyze_item_impact(self, item_id: str) -> dict[str, Any]:
        """Assess the impact of deleting or modifying a portal item.

        Combines relationship exploration, dependency scanning, and sharing
        analysis to produce a blast radius assessment.

        Args:
            item_id: The ID of the item to analyze.

        Returns:
            Dict with impact assessment including blast radius and recommendation.
        """
        try:
            # Get base item details
            item_info = self._sharing_request(f"/content/items/{item_id}")
            if not item_info or "error" in item_info:
                error_msg = (item_info.get("error", "Item not found")
                             if item_info else "No response")
                return {"error": error_msg}

            # Get relationships (forward + reverse)
            relationships = self.explore_item_relationships(item_id)
            direct_deps = relationships.get("relationships", [])

            # Get dependencies (who uses this as a data source)
            scan = self.scan_service_dependencies(item_id)
            reverse_deps = scan.get("depended_on_by", [])

            # Get group sharing info
            sharing = self._sharing_request(
                f"/content/items/{item_id}/share"
            )
            shared_groups = []
            if sharing and "groups" in sharing:
                shared_groups = [
                    {"group_id": g.get("id", ""), "title": g.get("title", "")}
                    for g in sharing["groups"]
                ]

            # Compute blast radius based on downstream impact count
            total_reverse = len(reverse_deps) + len([
                r for r in direct_deps if r.get("direction") == "reverse"
            ])

            if total_reverse == 0 and len(shared_groups) == 0:
                blast_radius = "low"
                recommendation = (
                    "Safe to delete. No items depend on this "
                    "and it is not shared with any group."
                )
            elif total_reverse == 0 and len(shared_groups) > 0:
                blast_radius = "low"
                recommendation = (
                    f"Shared with {len(shared_groups)} group(s) but no "
                    "items depend on it. Removing will revoke group access."
                )
            elif total_reverse <= 3:
                blast_radius = "medium"
                recommendation = (
                    f"{total_reverse} item(s) depend on this. Coordinate "
                    "with owners before removing."
                )
            elif total_reverse <= 10:
                blast_radius = "high"
                recommendation = (
                    f"{total_reverse} items depend on this. High risk of "
                    "breaking maps/apps. Requires migration plan."
                )
            else:
                blast_radius = "critical"
                recommendation = (
                    f"{total_reverse} items depend on this. Critical "
                    "infrastructure item. Do not remove without full "
                    "dependency resolution."
                )

            return {
                "item_id": item_id,
                "title": item_info.get("title", ""),
                "type": item_info.get("type", ""),
                "owner": item_info.get("owner", ""),
                "impact": {
                    "direct_dependencies": direct_deps,
                    "reverse_dependencies": reverse_deps,
                    "shared_with_groups": shared_groups,
                    "total_reverse_dependencies": total_reverse,
                    "blast_radius": blast_radius,
                    "recommendation": recommendation,
                },
            }

        except Exception as e:
            return {"error": str(e)}

    # ----- Tool 5: Usage Analytics (Enhanced) -----

    def get_usage_analytics(
        self,
        start_time: str | None = None,
        end_time: str | None = None,
    ) -> dict[str, Any]:
        """Get enhanced portal usage analytics with user and content breakdown.

        Extends the basic portal_usage with per-user activity ranking and
        content type distribution.

        Args:
            start_time: Epoch milliseconds or ISO string for period start.
                        Defaults to 30 days ago.
            end_time: Epoch milliseconds or ISO string for period end.
                      Defaults to now.

        Returns:
            Dict with portal stats, user activity, and content breakdown.
        """
        try:
            # Portal-wide usage stats via admin endpoint
            portal_stats = self.portal_usage(
                start_time=start_time, end_time=end_time
            )

            # Content breakdown by type
            content_breakdown: list[dict[str, Any]] = []
            search_types = [
                "Feature Service",
                "Map Service",
                "Image Service",
                "Web Map",
                "Web Mapping Application",
                "Dashboard",
                "CSV",
                "Shapefile",
                "File Geodatabase",
                "KML",
                "Scene Layer",
                "Web Experience",
            ]
            for item_type in search_types:
                # search_items with max_items=0 would still return items,
                # so we search with max_items=1 to get total count from results
                # Use _sharing_request to get the count directly.
                search_data = self._sharing_request(
                    "/search",
                    params={
                        "q": f'type:"{item_type}"',
                        "start": 1,
                        "num": 1,
                    },
                )
                count = search_data.get("total", 0) if search_data else 0
                if count > 0:
                    content_breakdown.append({
                        "type": item_type,
                        "count": count,
                    })

            # Sort by count descending
            content_breakdown.sort(key=lambda x: x["count"], reverse=True)

            # Top users by content ownership (sample from recent items)
            user_counts: dict[str, int] = {}
            recent = self.search_items(query="*", max_items=100)
            for item in recent:
                owner = item.get("owner", "")
                if owner:
                    user_counts[owner] = user_counts.get(owner, 0) + 1

            user_activity = sorted(
                [{"username": u, "item_count": c}
                 for u, c in user_counts.items()],
                key=lambda x: x["item_count"],
                reverse=True,
            )[:20]

            return {
                "period": {
                    "start": start_time or "30 days ago",
                    "end": end_time or "now",
                },
                "portal_stats": portal_stats,
                "user_activity": user_activity,
                "content_breakdown": content_breakdown,
                "total_content_types": len(content_breakdown),
            }

        except Exception as e:
            return {"error": str(e)}

    # ------------------------------------------------------------------
    # v1.7.0: Webhooks, Logs, Org Settings, Folders
    # ------------------------------------------------------------------

    def list_webhooks(self) -> list[dict[str, Any]]:
        """List all organization webhooks."""
        data = self._sharing_request("/portals/self/webhooks")
        if not data or "error" in data:
            return []
        return data.get("webhooks", [])

    def create_webhook(
        self,
        name: str,
        hook_url: str,
        change_types: list[str] | None = None,
        payload_format: str = "json",
        secret: str = "",
        active: bool = True,
        tags: str = "",
    ) -> dict[str, Any]:
        """Create a new organization webhook."""
        params: dict[str, Any] = {
            "name": name,
            "hookUrl": hook_url,
            "payloadFormat": payload_format,
            "active": str(active).lower(),
        }
        if change_types:
            params["changeTypes"] = ",".join(change_types)
        if secret:
            params["secret"] = secret
        if tags:
            params["tags"] = tags
        return self._sharing_request(
            "/portals/self/webhooks/add", params=params, method="POST"
        ) or {"error": "Create webhook failed"}

    def update_webhook(
        self,
        webhook_id: int,
        name: str = "",
        hook_url: str = "",
        change_types: list[str] | None = None,
        payload_format: str = "",
        active: bool | None = None,
        tags: str = "",
    ) -> dict[str, Any]:
        """Update an existing webhook. Only provided params are changed."""
        params: dict[str, Any] = {"id": webhook_id}
        if name:
            params["name"] = name
        if hook_url:
            params["hookUrl"] = hook_url
        if change_types:
            params["changeTypes"] = ",".join(change_types)
        if payload_format:
            params["payloadFormat"] = payload_format
        if active is not None:
            params["active"] = str(active).lower()
        if tags:
            params["tags"] = tags
        return self._sharing_request(
            f"/portals/self/webhooks/{webhook_id}/update",
            params=params, method="POST",
        ) or {"error": f"Update webhook {webhook_id} failed"}

    def delete_webhook(self, webhook_id: int) -> dict[str, Any]:
        """Delete a webhook by ID."""
        return self._sharing_request(
            f"/portals/self/webhooks/{webhook_id}/delete",
            params={}, method="POST",
        ) or {"error": f"Delete webhook {webhook_id} failed"}

    def test_webhook(self, webhook_id: int) -> dict[str, Any]:
        """Send a test payload to a webhook."""
        return self._sharing_request(
            f"/portals/self/webhooks/{webhook_id}/test",
            params={}, method="POST",
        ) or {"error": f"Test webhook {webhook_id} failed"}

    def query_logs(
        self,
        level: str = "WARNING",
        source: str = "",
        start_time: str = "",
        end_time: str = "",
        max_records: int = 100,
    ) -> dict[str, Any]:
        """Query portal logs. Requires admin privileges."""
        params: dict[str, Any] = {
            "level": level,
            "num": str(min(max_records, 1000)),
        }
        if source:
            params["source"] = source
        if start_time:
            params["startTime"] = start_time
        if end_time:
            params["endTime"] = end_time
        return self.admin_request("/logs/query", params=params) or {
            "error": "Log query failed"
        }

    def clean_logs(self, start_time: str = "") -> dict[str, Any]:
        """Delete portal logs older than start_time."""
        params: dict[str, Any] = {}
        if start_time:
            params["startTime"] = start_time
        return self.admin_request(
            "/logs/clean", params=params, method="POST"
        ) or {"error": "Log cleanup failed"}

    def get_org_settings(self) -> dict[str, Any]:
        """Get organization settings."""
        return self._sharing_request("/portals/self/settings") or {
            "error": "Failed to get org settings"
        }

    def update_org_settings(self, settings: dict[str, Any]) -> dict[str, Any]:
        """Update organization settings."""
        params: dict[str, Any] = {"settings": json.dumps(settings)}
        return self._sharing_request(
            "/portals/self/settings/update", params=params, method="POST"
        ) or {"error": "Failed to update org settings"}

    def create_folder(self, title: str, owner: str | None = None) -> dict[str, Any]:
        """Create a content folder."""
        user = owner or self.username
        if not user:
            return {"error": "No owner specified and not connected"}
        return self._sharing_request(
            f"/content/users/{user}/createFolder",
            params={"title": title}, method="POST",
        ) or {"error": f"Create folder '{title}' failed"}

    def list_folders(self, owner: str | None = None) -> list[dict[str, Any]]:
        """List content folders for a user."""
        user = owner or self.username
        if not user:
            return []
        data = self._sharing_request(f"/content/users/{user}")
        if not data or "error" in data:
            return []
        return data.get("folders", [])

    # ------------------------------------------------------------------
    # Collaborations (v1.8.0)
    # ------------------------------------------------------------------

    def list_collaborations(self) -> list[dict[str, Any]]:
        """List all collaborations the portal participates in."""
        data = self._sharing_request("/portals/self/collaborations")
        if not data or "error" in data:
            return []
        return data.get("collaborations", [])

    def get_collaboration(self, collaboration_id: str) -> dict[str, Any]:
        """Get details of a specific collaboration."""
        data = self._sharing_request(
            f"/portals/self/collaborations/{collaboration_id}"
        )
        if not data:
            return {"error": f"Collaboration {collaboration_id} not found"}
        return data

    def sync_collaboration(
        self, collaboration_id: str, workspace_id: str
    ) -> dict[str, Any]:
        """Trigger sync for a collaboration workspace."""
        return self._sharing_request(
            f"/portals/self/collaborations/{collaboration_id}"
            f"/workspaces/{workspace_id}/sync",
            params={}, method="POST",
        ) or {"error": f"Sync failed for workspace {workspace_id}"}

    # ------------------------------------------------------------------
    # Roles & Privileges (v1.8.0)
    # ------------------------------------------------------------------

    def list_roles(self, return_privileges: bool = True) -> list[dict[str, Any]]:
        """List organization roles."""
        params: dict[str, Any] = {"num": 100}
        if return_privileges:
            params["returnPrivileges"] = "true"
        data = self._sharing_request("/portals/self/roles", params=params)
        if not data or "error" in data:
            return []
        return data.get("roles", [])

    def get_role_privileges(self, role_id: str) -> dict[str, Any]:
        """Get privileges for a specific role."""
        data = self._sharing_request(
            f"/portals/self/roles/{role_id}/privileges"
        )
        if not data:
            return {"error": f"Role {role_id} not found"}
        return data

    # ------------------------------------------------------------------
    # Scheduled Tasks (v1.8.0)
    # ------------------------------------------------------------------

    def list_scheduled_tasks(
        self,
        task_type: str = "",
        user_filter: str = "",
        active: bool | None = None,
    ) -> list[dict[str, Any]]:
        """List all scheduled tasks in the organization (admin only)."""
        params: dict[str, Any] = {}
        if task_type:
            params["types"] = task_type
        if user_filter:
            params["userFilter"] = user_filter
        if active is not None:
            params["active"] = str(active).lower()
        data = self._sharing_request(
            "/portals/self/allScheduledTasks", params=params
        )
        if not data or "error" in data:
            return []
        return data.get("tasks", [])

    def get_user_scheduled_tasks(self, username: str) -> list[dict[str, Any]]:
        """List scheduled tasks for a specific user."""
        data = self._sharing_request(
            f"/community/users/{username}/tasks"
        )
        if not data or "error" in data:
            return []
        return data.get("tasks", [])

    # ------------------------------------------------------------------
    # v1.11.0: Admin Problem Solvers
    # ------------------------------------------------------------------

    # --- Helpers ---

    def _extract_urls_from_item_data(
        self,
        data: dict[str, Any],
        check_layers: bool = True,
        check_basemap: bool = True,
    ) -> list[dict[str, Any]]:
        """Extract all service URLs from web map/app JSON.

        Walks the standard ArcGIS web map structure and collects every
        service URL with its location in the JSON hierarchy.

        Args:
            data: Parsed JSON from get_item_data (web map definition).
            check_layers: Include operationalLayers URLs.
            check_basemap: Include baseMap and reference layer URLs.

        Returns:
            List of dicts, each with "url" and "referenced_by" path.
        """
        urls: list[dict[str, Any]] = []

        def _walk_layers(
            layers: list[dict[str, Any]],
            prefix: str,
        ) -> None:
            """Recursively walk layers, including nested folder groups."""
            for i, layer in enumerate(layers):
                url = layer.get("url", "")
                if url:
                    urls.append({
                        "url": url.rstrip("/"),
                        "referenced_by": f"{prefix}[{i}]",
                    })
                for sub_key in ("layers", "featureCollection"):
                    sub = layer.get(sub_key)
                    if isinstance(sub, list):
                        _walk_layers(sub, f"{prefix}[{i}].{sub_key}")
                    elif isinstance(sub, dict):
                        nested = sub.get("layers", [])
                        if isinstance(nested, list):
                            _walk_layers(
                                nested,
                                f"{prefix}[{i}].{sub_key}.layers",
                            )

        if check_layers:
            operational = data.get("operationalLayers", [])
            if isinstance(operational, list):
                _walk_layers(operational, "operationalLayers")

        if check_basemap:
            basemap = data.get("baseMap", {})
            if isinstance(basemap, dict):
                bm_layers = basemap.get("baseMapLayers", [])
                if isinstance(bm_layers, list):
                    _walk_layers(bm_layers, "baseMap.baseMapLayers")
                ref_layers = basemap.get("referenceLayers", [])
                if isinstance(ref_layers, list):
                    _walk_layers(ref_layers, "baseMap.referenceLayers")

        tables = data.get("tables", [])
        if isinstance(tables, list):
            for i, tbl in enumerate(tables):
                url = tbl.get("url", "")
                if url:
                    urls.append({
                        "url": url.rstrip("/"),
                        "referenced_by": f"tables[{i}]",
                    })

        return urls

    def _ping_url(self, url: str, timeout: int = 5) -> dict[str, Any]:
        """Check if a service URL is reachable via HTTP HEAD.

        Uses HEAD first (no body download), falls back to GET if
        the server doesn't support HEAD.

        Args:
            url: The service URL to check.
            timeout: Request timeout in seconds.

        Returns:
            Dict with url, status, http_status, latency_ms, error.
        """
        import time
        start = time.monotonic()
        try:
            # Item data can contain arbitrary URLs. Validate each destination,
            # and refuse redirects so a trusted URL cannot bounce elsewhere.
            resp = self.service_request(url, "HEAD", timeout=timeout)
            if resp.status_code == 405:
                resp = self.service_request(
                    url, "GET", params={"f": "json"}, timeout=timeout,
                )
            latency = int((time.monotonic() - start) * 1000)
            status = "healthy" if resp.status_code < 400 else "unreachable"
            result: dict[str, Any] = {
                "url": url, "status": status,
                "http_status": resp.status_code, "latency_ms": latency,
            }
            if status == "unreachable":
                try:
                    err_data = resp.json()
                    result["error"] = err_data.get(
                        "error", {}
                    ).get("message", resp.reason)
                except Exception:
                    result["error"] = resp.reason or f"HTTP {resp.status_code}"
            return result
        except requests.exceptions.Timeout:
            latency = int((time.monotonic() - start) * 1000)
            return {
                "url": url, "status": "timeout", "http_status": 0,
                "latency_ms": latency, "error": f"No response within {timeout}s",
            }
        except requests.exceptions.ConnectionError as e:
            latency = int((time.monotonic() - start) * 1000)
            return {
                "url": url, "status": "error", "http_status": 0,
                "latency_ms": latency, "error": str(e)[:200],
            }
        except Exception as e:
            latency = int((time.monotonic() - start) * 1000)
            return {
                "url": url, "status": "error", "http_status": 0,
                "latency_ms": latency, "error": str(e)[:200],
            }

    @staticmethod
    def _classify_staleness(
        item: dict[str, Any],
        days_threshold: int,
        min_views: int,
    ) -> dict[str, Any]:
        """Classify a single item for staleness and governance.

        Args:
            item: Item dict (needs id, title, type, owner, modified,
                  num_views, size, access, snippet, tags, description).
            days_threshold: Items older than this are stale.
            min_views: Items with fewer views are stale.

        Returns:
            Dict with staleness classification and governance info.
        """
        import time
        now_ms = time.time() * 1000
        modified_str = item.get("modified", "")
        days_stale = 0
        if modified_str:
            try:
                from datetime import datetime
                dt = datetime.strptime(modified_str, "%Y-%m-%d %H:%M")
                modified_ms = dt.timestamp() * 1000
                days_stale = int((now_ms - modified_ms) / 86_400_000)
            except (ValueError, OSError):
                days_stale = 0

        num_views = item.get("num_views", 0)
        is_stale = days_stale > days_threshold or num_views < min_views

        has_description = bool(item.get("description", ""))
        has_tags = bool(item.get("tags", []))
        has_snippet = bool(item.get("snippet", ""))
        access = item.get("access", "private")

        issues: list[str] = []
        if not has_description:
            issues.append("missing_description")
        if not has_tags:
            issues.append("missing_tags")
        if not has_snippet:
            issues.append("missing_snippet")
        non_compliant = len(issues) > 0

        if not is_stale:
            recommendation = "Active (within threshold)"
        elif access == "private" and num_views == 0 and days_stale > days_threshold * 2:
            recommendation = "Delete (private, zero views, very old)"
        elif access == "private" and num_views == 0:
            recommendation = "Delete (private, zero views)"
        elif access == "org" and num_views < 5 and days_stale > days_threshold:
            recommendation = "Archive (org-shared, low views)"
        else:
            recommendation = "Review (meets staleness criteria)"

        return {
            "item_id": item.get("id", ""),
            "title": item.get("title", ""),
            "type": item.get("type", ""),
            "owner": item.get("owner", ""),
            "modified": modified_str,
            "days_stale": days_stale,
            "num_views": num_views,
            "size_mb": round(item.get("size", 0) / 1_048_576, 1),
            "access": access,
            "is_stale": is_stale,
            "governance": {
                "has_description": has_description,
                "has_tags": has_tags,
                "has_snippet": has_snippet,
                "non_compliant": non_compliant,
                "issues": issues,
            },
            "recommendation": recommendation,
        }

    def _get_items_in_group(self, group_id: str) -> list[dict[str, Any]]:
        """Get all items shared with a group."""
        data = self._sharing_request(
            f"/content/groups/{group_id}",
            params={"num": 100},
        )
        if not data or "error" in data:
            return []
        return data.get("items", [])

    # --- Tool: scan_broken_references ---

    def scan_broken_references(
        self,
        target_id: str,
        target_type: str = "item",
        timeout: int = 5,
        check_layers: bool = True,
        check_basemap: bool = True,
    ) -> dict[str, Any]:
        """Scan item or group for broken service URL references.

        For a single item: reads its JSON data, extracts service URLs,
        requests each to check reachability.
        For a group: iterates all scannable items and checks each one.

        Returns:
            Dict with scan results including healthy/broken URL counts.
        """
        try:
            if target_type == "group":
                return self._scan_broken_references_group(
                    target_id, timeout, check_layers, check_basemap,
                )
            return self._scan_broken_references_item(
                target_id, timeout, check_layers, check_basemap,
            )
        except Exception as e:
            return {"error": str(e)}

    def _scan_broken_references_item(
        self, item_id: str, timeout: int,
        check_layers: bool, check_basemap: bool,
    ) -> dict[str, Any]:
        """Scan a single item for broken service references."""
        item_info = self.get_item_details(item_id)
        if not item_info or "error" in item_info:
            error_msg = (
                item_info.get("error", "Item not found")
                if item_info else "No response"
            )
            return {"error": error_msg}

        item_data = self.get_item_data(item_id)
        if not item_data or "error" in item_data:
            return {"error": f"Could not read item data for {item_id}"}

        url_entries = self._extract_urls_from_item_data(
            item_data, check_layers=check_layers, check_basemap=check_basemap,
        )

        # De-duplicate
        seen_urls: set[str] = set()
        unique_entries: list[dict[str, Any]] = []
        for entry in url_entries:
            if entry["url"] not in seen_urls:
                seen_urls.add(entry["url"])
                unique_entries.append(entry)

        url_results: list[dict[str, Any]] = []
        for entry in unique_entries:
            result = self._ping_url(entry["url"], timeout=timeout)
            result["referenced_by"] = entry["referenced_by"]
            url_results.append(result)

        healthy = sum(1 for r in url_results if r["status"] == "healthy")
        broken = sum(1 for r in url_results if r["status"] != "healthy")

        return {
            "target_id": item_id, "target_type": "item",
            "item_title": item_info.get("title", ""),
            "item_type": item_info.get("type", ""),
            "total_urls": len(url_results),
            "healthy": healthy, "broken": broken,
            "urls": url_results,
        }

    def _scan_broken_references_group(
        self, group_id: str, timeout: int,
        check_layers: bool, check_basemap: bool,
    ) -> dict[str, Any]:
        """Scan all items in a group for broken service references."""
        group_info = self._sharing_request(f"/content/groups/{group_id}")
        if not group_info or "error" in group_info:
            error_msg = (
                group_info.get("error", "Group not found")
                if group_info else "No response"
            )
            return {"error": error_msg}

        items = self._get_items_in_group(group_id)
        scannable_types = {
            "Web Map", "Web Mapping Application", "Dashboard",
            "Web Experience", "StoryMap", "Instant App",
        }

        all_results: list[dict[str, Any]] = []
        total_healthy = 0
        total_broken = 0
        broken_items_summary: list[dict[str, Any]] = []

        for item in items:
            item_type = item.get("type", "")
            if item_type not in scannable_types:
                continue
            item_id = item.get("id", "")
            scan = self._scan_broken_references_item(
                item_id, timeout, check_layers, check_basemap,
            )
            if "error" in scan:
                continue
            total_healthy += scan.get("healthy", 0)
            total_broken += scan.get("broken", 0)
            all_results.append(scan)
            if scan.get("broken", 0) > 0:
                broken_items_summary.append({
                    "item_id": item_id,
                    "title": scan.get("item_title", ""),
                    "type": item_type,
                    "broken_count": scan.get("broken", 0),
                })

        return {
            "target_id": group_id, "target_type": "group",
            "group_title": group_info.get("title", ""),
            "items_scanned": len(all_results),
            "total_urls": total_healthy + total_broken,
            "healthy": total_healthy, "broken": total_broken,
            "broken_items_summary": broken_items_summary,
            "items": all_results,
        }

    # --- Tool: find_stale_items ---

    def find_stale_items(
        self, owner: str = "", days_threshold: int = 180,
        min_views: int = 0, item_types: str = "",
        include_storage: bool = True, max_items: int = 200,
    ) -> dict[str, Any]:
        """Find items that have not been accessed or modified in a while.

        Scans portal content for stale items based on modification date,
        view count, and governance compliance.

        Returns:
            Dict with stale items, summary stats, governance violations.
        """
        try:
            types_list = [
                t.strip() for t in item_types.split(",") if t.strip()
            ] if item_types else []

            all_items: list[dict[str, Any]] = []
            if types_list:
                per_type = max(max_items // len(types_list), 20)
                for t in types_list:
                    results = self.search_items(
                        query="*", item_type=t,
                        owner=owner or None, max_items=per_type,
                    )
                    all_items.extend(results)
            else:
                all_items = self.search_items(
                    query="*", owner=owner or None, max_items=max_items,
                )

            stale_items: list[dict[str, Any]] = []
            governance_violations: list[dict[str, Any]] = []
            type_counts: dict[str, int] = {}
            total_stale_storage = 0.0

            for item in all_items[:max_items]:
                # Phase 1: Classify staleness using search results directly
                # (modified, num_views, size, access are all in the search response)
                merged = {
                    **item,
                    "modified": item.get("modified", ""),
                }
                classification = self._classify_staleness(
                    merged, days_threshold, min_views,
                )
                item_type = merged.get("type", "Unknown")
                type_counts[item_type] = type_counts.get(item_type, 0) + 1

                if classification["is_stale"]:
                    # Phase 2: Only fetch full details for governance checks
                    # on items that are actually stale
                    details = self.get_item_details(item.get("id", ""))
                    if details and "error" not in details:
                        classification["governance"] = {
                            "has_description": bool(details.get("description", "")),
                            "has_tags": bool(details.get("tags", [])),
                            "has_snippet": bool(details.get("snippet", "")),
                            "non_compliant": not bool(
                                details.get("description", "")
                            ) or not bool(details.get("tags", []))
                            or not bool(details.get("snippet", "")),
                            "issues": (
                                (["missing_description"] if not details.get("description") else [])
                                + (["missing_tags"] if not details.get("tags") else [])
                                + (["missing_snippet"] if not details.get("snippet") else [])
                            ),
                        }
                    stale_items.append(classification)
                    total_stale_storage += classification["size_mb"]
                    if classification["governance"]["non_compliant"]:
                        governance_violations.append({
                            "item_id": classification["item_id"],
                            "title": classification["title"],
                            "type": item_type,
                            "owner": classification["owner"],
                            "access": classification["access"],
                            "issues": classification["governance"]["issues"],
                        })

            stale_items.sort(key=lambda x: x["days_stale"], reverse=True)
            by_type = dict(
                sorted(type_counts.items(), key=lambda x: x[1], reverse=True)
            )
            return {
                "scan_params": {
                    "owner": owner or "(all)",
                    "days_threshold": days_threshold,
                    "min_views": min_views,
                    "item_types": item_types or "(all)",
                },
                "summary": {
                    "total_scanned": len(all_items[:max_items]),
                    "stale_count": len(stale_items),
                    "total_stale_storage_mb": round(total_stale_storage, 1),
                    "governance_violations": len(governance_violations),
                    "by_type": by_type,
                },
                "stale_items": stale_items,
                "governance_violations": governance_violations,
            }
        except Exception as e:
            return {"error": str(e)}

    # --- Tool: export_group_content ---

    def export_group_content(
        self, group_id: str,
        items: list[str] | None = None, title: str = "",
    ) -> dict[str, Any]:
        """Export a group content to an export package (.epk).

        Creates a downloadable package containing the group items and their
        data. Can later be imported via import_group_content.

        Returns:
            Dict with export package info including download URL.
        """
        try:
            group_info = self._sharing_request(f"/content/groups/{group_id}")
            if not group_info or "error" in group_info:
                error_msg = (
                    group_info.get("error", "Group not found")
                    if group_info else "No response"
                )
                return {"error": error_msg}

            params: dict[str, Any] = {}
            if title:
                params["title"] = title
            if items:
                params["items"] = json.dumps(
                    [{"id": item_id} for item_id in items]
                )

            result = self._sharing_request(
                f"/content/groups/{group_id}/export",
                params=params, method="POST",
            )
            if not result or "error" in result:
                error_msg = (
                    result.get("error", "Export failed")
                    if result else "No response from export"
                )
                return {"error": error_msg}

            exported_items = []
            if items:
                for item_id in items:
                    details = self.get_item_details(item_id)
                    if details and "error" not in details:
                        exported_items.append({
                            "item_id": item_id,
                            "title": details.get("title", ""),
                            "type": details.get("type", ""),
                        })
            else:
                group_items = self._get_items_in_group(group_id)
                for item in group_items:
                    exported_items.append({
                        "item_id": item.get("id", ""),
                        "title": item.get("title", ""),
                        "type": item.get("type", ""),
                    })

            return {
                "group_id": group_id,
                "group_title": group_info.get("title", ""),
                "export_package": {
                    "item_id": result.get("itemId", ""),
                    "title": result.get("title", title or "Group Export"),
                    "download_url": result.get("downloadUrl", ""),
                    "item_count": len(exported_items),
                },
                "exported_items": exported_items,
            }
        except Exception as e:
            return {"error": str(e)}

    # --- Tool: import_group_content ---

    def import_group_content(
        self, group_id: str, import_url: str = "",
        item_id: str = "", owner: str = "", title_prefix: str = "",
    ) -> dict[str, Any]:
        """Import content from an export package into a group.

        Imports items from a .epk export package (created by
        export_group_content) into the specified target group.

        Returns:
            Dict with import results including per-item success/failure.
        """
        try:
            group_info = self._sharing_request(f"/content/groups/{group_id}")
            if not group_info or "error" in group_info:
                error_msg = (
                    group_info.get("error", "Target group not found")
                    if group_info else "No response"
                )
                return {"error": error_msg}

            if not import_url and not item_id:
                return {"error": "Either import_url or item_id is required"}

            params: dict[str, Any] = {}
            if import_url:
                params["importUrl"] = import_url
            if item_id:
                params["itemId"] = item_id
            if owner:
                params["owner"] = owner
            if title_prefix:
                params["titlePrefix"] = title_prefix

            result = self._sharing_request(
                f"/content/groups/{group_id}/import",
                params=params, method="POST",
            )
            if not result or "error" in result:
                error_msg = (
                    result.get("error", "Import failed")
                    if result else "No response from import"
                )
                return {"error": error_msg}

            imported = result.get("importedItems", [])
            succeeded = [
                {
                    "original_id": item.get("sourceItemId", ""),
                    "new_id": item.get("itemId", ""),
                    "title": item.get("title", ""),
                    "type": item.get("type", ""),
                    "status": "ok",
                }
                for item in imported
                if not item.get("error")
            ]
            failures = [
                {
                    "original_id": item.get("sourceItemId", ""),
                    "title": item.get("title", ""),
                    "error": item.get("error", "Unknown error"),
                }
                for item in imported
                if item.get("error")
            ]

            return {
                "target_group_id": group_id,
                "target_group_title": group_info.get("title", ""),
                "import_results": {
                    "total": len(imported),
                    "succeeded": len(succeeded),
                    "failed": len(failures),
                    "imported_items": succeeded,
                    "failures": failures,
                },
            }
        except Exception as e:
            return {"error": str(e)}


# ------------------------------------------------------------------
# OAuth callback handler
# ------------------------------------------------------------------


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    """HTTP handler to capture OAuth2 authorization code callback."""

    def do_GET(self) -> None:
        query = urllib.parse.urlparse(self.path).query
        params = urllib.parse.parse_qs(query)

        if "code" in params:
            self.server.auth_code = params["code"][0]  # type: ignore[attr-defined]
            self.send_response(200)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            self.wfile.write(
                b"<html><body><h2>Authentication successful!</h2>"
                b"<p>You can close this window.</p></body></html>"
            )
        elif "error" in params:
            self.server.auth_error = params.get("error", ["unknown"])[0]  # type: ignore[attr-defined]
            self.send_response(400)
            self.send_header("Content-type", "text/html")
            self.end_headers()
            msg = (
                f"<html><body><h2>Authentication failed: "
                f"{html_escape(str(self.server.auth_error))}</h2></body></html>"  # type: ignore[attr-defined]
            )
            self.wfile.write(msg.encode())
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:
        pass  # Suppress HTTP server logs


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _epoch_to_str(epoch_ms: int | float | None) -> str:
    """Convert epoch milliseconds to readable date string."""
    if not epoch_ms:
        return ""
    try:
        return datetime.fromtimestamp(epoch_ms / 1000).strftime("%Y-%m-%d %H:%M")
    except (ValueError, OSError):
        return str(epoch_ms)


def _truncate(text: str | None, max_len: int) -> str:
    """Truncate text to max_len characters."""
    if not text:
        return ""
    return (text[:max_len] + "...") if len(text) > max_len else text
