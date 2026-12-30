"""Validate Portal and service destinations before making outbound requests."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit, urlunsplit


def _normalize_url(url: str, label: str, *, allow_query: bool = False) -> str:
    if not isinstance(url, str) or not url or url != url.strip():
        raise ValueError(f"{label} must be a non-empty, whitespace-free URL")
    if any(ord(char) < 32 or char in "\\;" for char in url):
        raise ValueError(f"{label} contains invalid characters")
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"{label} is invalid") from exc
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"{label} must use http or https and include a hostname")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError(f"{label} must not contain embedded credentials")
    if parsed.fragment or (parsed.query and not allow_query):
        raise ValueError(f"{label} must not contain a query or fragment")

    path = parsed.path.rstrip("/")
    decoded_path = path
    while True:
        if any(part in {".", ".."} for part in decoded_path.split("/")):
            raise ValueError(f"{label} must not contain path traversal segments")
        lowered_path = decoded_path.lower()
        if ";" in decoded_path:
            raise ValueError(f"{label} contains invalid characters")
        if "%2f" in lowered_path or "%5c" in lowered_path:
            raise ValueError(f"{label} must not contain encoded path separators")
        next_path = unquote(decoded_path)
        if next_path == decoded_path:
            break
        decoded_path = next_path
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    # Preserve an explicit port. Trust checks require an exact scheme/host/port
    # match, so https://host and https://host:443 are intentionally distinct.
    netloc = f"{host}:{port}" if port is not None else host
    return urlunsplit((parsed.scheme.lower(), netloc, path, "", "")).rstrip("/")


def normalize_portal_url(url: str) -> str:
    """Normalize a Portal base URL and reject ambiguous or unsafe URLs."""
    normalized = _normalize_url(url, "Portal URL")
    if normalized.lower().endswith("/sharing/rest"):
        normalized = normalized[:-len("/sharing/rest")]
    return normalized


def validate_portal_destination(
    url: str, allowlist: str = "", configured_url: str | None = None
) -> str:
    """Normalize a Portal URL and enforce exact configured destination checks."""
    normalized = normalize_portal_url(url)
    allowed_urls = [
        normalize_portal_url(item.strip())
        for item in allowlist.split(",")
        if item.strip()
    ]
    if allowed_urls and normalized not in allowed_urls:
        raise ValueError("Portal URL is not an exact match for MCP_ALLOWED_PORTAL_URLS")
    if configured_url and normalized != normalize_portal_url(configured_url):
        raise ValueError("Portal URL does not match the Portal configured for these credentials")
    return normalized


def normalize_service_url(url: str) -> str:
    """Normalize an ArcGIS service URL without accepting URL suffix tricks.

    Query parameters are ignored for destination matching, since ArcGIS requests
    commonly include ``f=json`` and tokens as query parameters. The original
    request URL is still used for the HTTP call after its origin/path is checked.
    """
    return _normalize_url(url, "Service URL", allow_query=True)


def url_is_within(url: str, root: str) -> bool:
    """Match identical origins and exact or slash-boundary path descendants."""
    candidate = urlsplit(normalize_service_url(url))
    base = urlsplit(normalize_service_url(root))
    return (
        candidate.scheme == base.scheme
        and candidate.netloc == base.netloc
        and (
            candidate.path.lower() == base.path.lower()
            or candidate.path.lower().startswith(base.path.rstrip("/").lower() + "/")
        )
    )


def validate_service_destination(
    url: str,
    trusted_roots: list[str],
    allowlist: str = "",
) -> str:
    """Require a service URL under an approved Portal/federated/allowlisted root.

    Configured service roots further restrict trusted roots when present. A
    service URL must always be under a root discovered from the connected Portal.
    """
    normalized = normalize_service_url(url)
    configured_roots = [
        normalize_service_url(entry.strip())
        for entry in allowlist.split(",")
        if entry.strip()
    ]
    trusted = [normalize_service_url(root) for root in trusted_roots]
    if not any(url_is_within(normalized, root) for root in trusted):
        raise ValueError("Service URL is outside the connected Portal's trusted service roots")
    if configured_roots and not any(url_is_within(normalized, root) for root in configured_roots):
        raise ValueError("Service URL is outside MCP_ALLOWED_SERVICE_URLS")
    return normalized


# Hosted services live on regional AGOL clusters (Esri "ArcGIS Online Domain
# & FQDN Requirements" v2.3): services.arcgis.com, services1..9.arcgis.com,
# services-eu1.arcgis.com (EU), services-ap1.arcgis.com (AP), plus any future
# regional shard. All are Esri-controlled *.arcgis.com subdomains.
_ARCGIS_ONLINE_SERVICE_HOST = re.compile(
    r"services(?:\d*|-[a-z0-9]+)\.arcgis\.com", re.IGNORECASE
)


def is_arcgis_online_service_for_org(
    url: str, portal_url: str | None, org_id: str | None,
) -> bool:
    """Accept only AGOL hosted-service URLs scoped to the connected organization."""
    if not portal_url or not isinstance(org_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", org_id):
        return False
    try:
        portal_host = urlsplit(normalize_portal_url(portal_url)).hostname or ""
        service = urlsplit(normalize_service_url(url))
    except ValueError:
        return False

    is_agol_portal = (
        portal_host.lower() in {"arcgis.com", "www.arcgis.com"}
        or portal_host.lower().endswith(".maps.arcgis.com")
    )
    if not is_agol_portal or service.scheme != "https" or service.port is not None:
        return False
    if not _ARCGIS_ONLINE_SERVICE_HOST.fullmatch(service.hostname or ""):
        return False

    expected_prefix = f"/{org_id}/arcgis/rest/services"
    path = service.path.lower()
    expected_prefix = expected_prefix.lower()
    return path == expected_prefix or path.startswith(expected_prefix + "/")
