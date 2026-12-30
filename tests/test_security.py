"""Regression tests for authentication destination validation."""

import time
from unittest.mock import MagicMock, patch

import pytest

from arcgis_portal_mcp.client import ArcGISClient
from arcgis_portal_mcp.security import (
    is_arcgis_online_service_for_org,
    normalize_portal_url,
    normalize_service_url,
    url_is_within,
    validate_portal_destination,
    validate_service_destination,
)
from arcgis_portal_mcp.server import _check_portal_url, _check_service_url


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://GIS.Example.com/portal/", "https://gis.example.com/portal"),
        ("https://gis.example.com/portal/sharing/rest", "https://gis.example.com/portal"),
        ("https://gis.example.com:7443/portal", "https://gis.example.com:7443/portal"),
    ],
)
def test_normalize_portal_url(url, expected):
    assert normalize_portal_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "//gis.example.com/portal",
        "ftp://gis.example.com/portal",
        "https://user:pass@gis.example.com/portal",
        "https://gis.example.com/portal?next=https://evil.test",
        "https://gis.example.com/portal#fragment",
        "https://gis.example.com\\@evil.test/portal",
        "https://gis.example.com/portal/%252e%252e/other",
        "https://gis.example.com/portal/%252f%252fevil.test",
    ],
)
def test_reject_unsafe_or_ambiguous_portal_urls(url):
    with pytest.raises(ValueError):
        normalize_portal_url(url)


def test_allowlist_requires_exact_host_and_path_match():
    assert validate_portal_destination(
        "https://gis.example.com/portal/",
        allowlist="https://gis.example.com/portal",
    ) == "https://gis.example.com/portal"
    with pytest.raises(ValueError, match="exact match"):
        validate_portal_destination(
            "https://gis.example.com.evil.test/portal",
            allowlist="https://gis.example.com/portal",
        )
    with pytest.raises(ValueError, match="exact match"):
        validate_portal_destination(
            "https://gis.example.com/other",
            allowlist="https://gis.example.com/portal",
        )


def test_configured_portal_binds_credentials_destination():
    with pytest.raises(ValueError, match="configured for these credentials"):
        validate_portal_destination(
            "https://other.example.com/portal",
            configured_url="https://gis.example.com/portal",
        )


def test_client_rejects_wrong_destination_before_sending_credentials():
    client = ArcGISClient()
    with patch.dict("os.environ", {"MCP_ALLOWED_PORTAL_URLS": "https://gis.example.com/portal"}):
        with patch.object(client._session, "post") as post:
            with pytest.raises(ValueError, match="exact match"):
                client.connect_username_password("https://other.example.com/portal", "u", "p")
    post.assert_not_called()


def test_server_allowlist_is_exact_not_prefix():
    with patch("arcgis_portal_mcp.server._load_allowlists", return_value={"portal_urls": ["https://gis.example.com/portal"], "owners": None, "groups": None, "service_urls": None}):
        assert _check_portal_url("https://gis.example.com.evil.test/portal") is not None
        assert _check_portal_url("https://gis.example.com/portal-evil") is not None
        assert _check_portal_url("https://gis.example.com/portal/") is None


def test_server_rejects_env_credentials_for_overridden_portal():
    from arcgis_portal_mcp.server import connect_portal

    with patch("arcgis_portal_mcp.server._get_client") as get_client:
        with patch("arcgis_portal_mcp.server._load_env", return_value={
            "portal_url": "https://gis.example.com/portal",
            "username": "env-user",
            "password": "env-password",
        }):
            result = connect_portal(
                portal_url="https://other.example.com/portal",
                auth_method="username_password",
            )
    assert result["status"] == "error"
    assert "does not match" in result["error"]
    get_client.return_value.connect_username_password.assert_not_called()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://gis.example.com/arcgis/rest/services/Roads/FeatureServer?f=json&token=secret",
            "https://gis.example.com/arcgis/rest/services/Roads/FeatureServer",
        ),
        (
            "https://GIS.example.com:443/arcgis/rest/services/Roads/FeatureServer/",
            "https://gis.example.com:443/arcgis/rest/services/Roads/FeatureServer",
        ),
    ],
)
def test_normalize_service_url_for_destination_comparison(url, expected):
    assert normalize_service_url(url) == expected


def test_service_root_matching_is_origin_and_path_boundary_safe():
    root = "https://gis.example.com/arcgis/rest/services"
    assert url_is_within(
        "https://gis.example.com/arcgis/rest/services/Roads/FeatureServer?f=json",
        root,
    )
    assert not url_is_within("https://gis.example.com.evil.test/arcgis/rest/services/X", root)
    assert not url_is_within("https://gis.example.com/arcgis/rest/services-evil/X", root)
    assert not url_is_within("https://gis.example.com/other/rest/services/X", root)


def test_service_destination_requires_trusted_root_and_allowlist():
    root = "https://gis.example.com/arcgis/rest/services"
    assert validate_service_destination(
        root + "/Roads/FeatureServer?f=json",
        [root],
        allowlist=root,
    ).endswith("/Roads/FeatureServer")
    with pytest.raises(ValueError):
        validate_service_destination(
            "https://evil.example.com/arcgis/rest/services/Roads/FeatureServer",
            [root],
        )
    with pytest.raises(ValueError, match="MCP_ALLOWED_SERVICE_URLS"):
        validate_service_destination(
            root + "/Roads/FeatureServer",
            [root],
            allowlist="https://gis.example.com/other",
        )


def test_server_service_allowlist_uses_path_boundaries():
    roots = ["https://gis.example.com/arcgis/rest/services"]
    with patch("arcgis_portal_mcp.server._load_allowlists", return_value={
        "portal_urls": None, "owners": None, "groups": None, "service_urls": roots,
    }), patch("arcgis_portal_mcp.server._get_client") as get_client:
        get_client.return_value._trusted_service_roots.return_value = roots
        assert _check_service_url(roots[0] + "/Roads/FeatureServer") is None
        assert _check_service_url(roots[0] + "-evil/Roads/FeatureServer") is not None


def test_service_request_rejects_untrusted_destination_before_network():
    client = ArcGISClient()
    client._service_roots = ["https://gis.example.com/arcgis/rest/services"]
    with patch.object(client._session, "get") as get:
        with pytest.raises(ValueError):
            client.service_request("https://evil.example.com/secret?token=abc")
    get.assert_not_called()


def test_service_request_refuses_redirects_to_untrusted_host():
    client = ArcGISClient()
    client._service_roots = ["https://gis.example.com/arcgis/rest/services"]
    response = pytest.importorskip("requests").Response()
    response.status_code = 302
    response.headers["Location"] = "https://attacker.example/collect"

    with patch.object(client._session, "request", return_value=response) as request:
        with pytest.raises(Exception, match="Service redirect refused"):
            client.service_request(
                "https://gis.example.com/arcgis/rest/services/Roads/FeatureServer"
            )

    request.assert_called_once()
    assert request.call_args.kwargs["allow_redirects"] is False


@pytest.mark.parametrize("url", [
    "https://services.arcgis.com.attacker.example/org/arcgis/rest/services/roads/FeatureServer",
    "https://services.arcgis.com@attacker.example/org/arcgis/rest/services/roads/FeatureServer",
])
def test_service_destination_rejects_arcgis_lookalike_authorities(url):
    with pytest.raises(ValueError):
        validate_service_destination(
            url,
            ["https://services.arcgis.com/org/arcgis/rest/services"],
        )


def test_federation_discovery_uses_sharing_api_for_non_admin_users():
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    client._sharing_request = lambda endpoint: {
        "servers": [{
            "url": "https://hosted.example.com/arcgis",
            "adminUrl": "https://admin.example.com:6443/arcgis/admin",
        }]
    }
    client.admin_request = lambda endpoint: pytest.fail("Admin API must not be used for trust discovery")

    roots = client._trusted_service_roots()

    assert "https://hosted.example.com/arcgis/rest/services" in roots
    assert client._server_admin_roots == ["https://admin.example.com:6443/arcgis/admin"]


def test_server_admin_url_prefers_hosting_server_role():
    """The hosting Server (serverRole) is selected over other federated Servers."""
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    client._sharing_request = lambda endpoint: {
        "servers": [
            {
                "url": "https://gis.example.com/gis",
                "adminUrl": "https://gis.example.com/gis/admin",
                "serverRole": "FEDERATED_SERVER",
            },
            {
                "url": "https://hosting.example.com/arcgis",
                "adminUrl": "https://hosting.example.com/arcgis/admin",
                "serverRole": "HOSTING_SERVER",
            },
        ]
    }

    assert client._get_server_admin_url() == "https://hosting.example.com/arcgis/admin"
    # Every federated admin root stays trusted for explicit caller URLs.
    assert client._server_admin_roots == [
        "https://gis.example.com/gis/admin",
        "https://hosting.example.com/arcgis/admin",
    ]


def test_server_admin_url_prefers_isHosted_marker():
    """isHosted true marks the hosting server when serverRole is absent."""
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    client._sharing_request = lambda endpoint: {
        "servers": [
            {
                "url": "https://a.example.com/arcgis",
                "adminUrl": "https://a.example.com/arcgis/admin",
            },
            {
                "url": "https://b.example.com/arcgis",
                "adminUrl": "https://b.example.com/arcgis/admin",
                "isHosted": True,
            },
        ]
    }

    assert client._get_server_admin_url() == "https://b.example.com/arcgis/admin"


def test_server_admin_url_fails_closed_without_hosting_marker():
    """Several federated Servers and no hosting marker must not pick arbitrarily."""
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    client._sharing_request = lambda endpoint: {
        "servers": [
            {
                "url": "https://a.example.com/arcgis",
                "adminUrl": "https://a.example.com/arcgis/admin",
                "serverRole": "FEDERATED_SERVER",
            },
            {
                "url": "https://b.example.com/arcgis",
                "adminUrl": "https://b.example.com/arcgis/admin",
                "serverRole": "FEDERATED_SERVER",
            },
        ]
    }

    assert client._get_server_admin_url() is None
    # Both admin roots remain trusted for explicit caller-supplied URLs.
    assert len(client._server_admin_roots) == 2


def test_dc_admin_url_base_does_not_block_services_and_derives_admin_path():
    client = ArcGISClient()
    client.portal_url = "https://dc-gisweb.dar.com/portal"
    client._sharing_request = lambda endpoint: {
        "servers": [{
            "url": "https://dc-gisweb.dar.com/arcgis",
            "adminUrl": "https://dc-gisweb.dar.com/arcgis",
        }]
    }
    response = pytest.importorskip("requests").Response()
    response.status_code = 200
    response._content = b'{"machines": []}'
    client._token = "connected-token"
    client._token_expires = time.time() + 3600

    with patch.object(client._session, "get", return_value=response) as get:
        result = client.service_request(
            "https://dc-gisweb.dar.com/arcgis/rest/services/Roads/FeatureServer",
        )

    assert result.status_code == 200
    assert client._service_roots == ["https://dc-gisweb.dar.com/arcgis/rest/services"]
    assert client._get_server_admin_url() == "https://dc-gisweb.dar.com/arcgis/admin"
    assert client._server_admin_roots == ["https://dc-gisweb.dar.com/arcgis/admin"]
    get.assert_called_once()

    # Admin calls remain usable at the derived path and service calls cannot
    # reach the Admin API subtree.
    with patch.object(client._session, "get", return_value=response) as admin_get:
        assert client._server_admin_request(
            "https://dc-gisweb.dar.com/arcgis/admin/machines",
        ) == {"machines": []}
    assert admin_get.call_args.args[0] == "https://dc-gisweb.dar.com/arcgis/admin/machines"

    with patch.object(client._session, "get") as blocked_get:
        with pytest.raises(ValueError, match="Server Admin API root"):
            client.service_request("https://dc-gisweb.dar.com/arcgis/admin/services")
    blocked_get.assert_not_called()


def test_arcgis_online_service_trust_is_scoped_to_authenticated_org_id():
    client = ArcGISClient()
    client.portal_url = "https://dargis.maps.arcgis.com"
    client._sharing_request = lambda endpoint: {"id": "vGF3lXiKRQ9gsHPc"}

    roots = client._trusted_service_roots()

    assert roots == []
    assert client._portal_org_id == "vGF3lXiKRQ9gsHPc"
    assert is_arcgis_online_service_for_org(
        "https://services7.arcgis.com/vGF3lXiKRQ9gsHPc/arcgis/rest/services/Roads/FeatureServer",
        client.portal_url,
        client._portal_org_id,
    )
    assert not is_arcgis_online_service_for_org(
        "https://services7.arcgis.com/otherOrg/arcgis/rest/services/Roads/FeatureServer",
        client.portal_url,
        client._portal_org_id,
    )


def test_arcgis_online_service_request_uses_only_connected_org_id():
    client = ArcGISClient()
    client.portal_url = "https://dargis.maps.arcgis.com"
    client._token = "portal-token"
    client._token_expires = 9999999999
    client._sharing_request = lambda endpoint: {"id": "org123"}
    response = pytest.importorskip("requests").Response()
    response.status_code = 200

    with patch.object(client._session, "get", return_value=response) as get:
        client.service_request(
            "https://services.arcgis.com/org123/arcgis/rest/services/Roads/FeatureServer",
        )

    assert get.call_args.args[0].startswith("https://services.arcgis.com/org123/")
    assert get.call_args.kwargs["params"]["token"] == "portal-token"


def test_arcgis_online_trust_rejects_other_hosts_and_path_prefix_tricks():
    portal = "https://dargis.maps.arcgis.com"
    org_id = "org123"
    assert not is_arcgis_online_service_for_org(
        "https://services.arcgis.com.evil.test/org123/arcgis/rest/services/Roads/FeatureServer",
        portal,
        org_id,
    )
    assert not is_arcgis_online_service_for_org(
        "https://services.arcgis.com/org123/arcgis/rest/services-evil/Roads/FeatureServer",
        portal,
        org_id,
    )
    assert not is_arcgis_online_service_for_org(
        "http://services.arcgis.com/org123/arcgis/rest/services/Roads/FeatureServer",
        portal,
        org_id,
    )
    assert not is_arcgis_online_service_for_org(
        "https://services.arcgis.com/org123/arcgis/rest/services/Roads/FeatureServer",
        "https://enterprise.example.com/portal",
        org_id,
    )


def test_generate_token_millisecond_expiry_is_normalized():
    client = ArcGISClient()
    expires_ms = (time.time() + 3600) * 1000
    response = MagicMock()
    response.json.return_value = {"token": "portal-token", "expires": expires_ms}

    with patch.object(client, "_portal_request", return_value=response), patch.object(
        client, "_sharing_request", return_value={"username": "tester", "id": "user-id"},
    ):
        client.connect_username_password(
            "https://gis.example.com/portal", "tester", "not-a-real-password",
        )

    assert client._token_expires == expires_ms / 1000
    assert client._token_expires < 10_000_000_000
    assert client.is_connected


def test_server_admin_request_rejects_untrusted_admin_url_before_network():
    client = ArcGISClient()
    client._token = "portal-token"
    client._token_expires = 9999999999
    client._server_admin_roots = ["https://admin.example.com/arcgis/admin"]
    result = client._server_admin_request(
        "https://attacker.example.com/arcgis/admin/services"
    )
    assert "trusted federated admin root" in result["error"]


def test_read_only_blocks_new_authentication_but_allows_reused_auto_connection():
    from arcgis_portal_mcp import server

    with patch.object(server, "_READ_ONLY", True), patch.object(server, "_get_client") as get_client:
        get_client.return_value.is_connected = False
        blocked = server.connect_portal(
            portal_url="https://gis.example.com/portal",
            auth_method="token",
            token="secret",
        )
        assert blocked["status"] == "error"
        assert "read-only" in blocked["error"].lower()
        get_client.return_value.connect_with_token.assert_not_called()

        get_client.return_value.is_connected = True
        with patch.object(server, "_auto_connect", return_value=(True, "reused")):
            reused = server.connect_portal(auth_method="auto")
        assert reused["status"] == "ok"


def test_server_gp_tools_validate_destinations_before_calling_client():
    from arcgis_portal_mcp import server

    client = ArcGISClient()
    client._service_roots = ["https://gis.example.com/arcgis/rest/services"]
    roots = client._service_roots
    with patch.object(server, "_require_connected", return_value=client), patch.object(
        server, "_load_allowlists", return_value={
            "portal_urls": None, "owners": None, "groups": None, "service_urls": roots,
        },
    ):
        result = server.execute_gp_task(
            "https://attacker.example.com/arcgis/rest/services/Tool/GPServer/Run",
            "{}",
        )
    assert result["status"] == "error"


@pytest.mark.parametrize("bad_url", [
    "https://gis.example.com:444/arcgis/rest/services/Roads/FeatureServer",
    "https://gis.example.com/arcgis/rest/services-evil/Roads/FeatureServer",
    "https://gis.example.com/arcgis/rest/services/Roads/FeatureServer/../../admin",
])
def test_service_request_rejects_untrusted_port_and_path_before_network(bad_url):
    client = ArcGISClient()
    client._service_roots = ["https://gis.example.com/arcgis/rest/services"]
    with patch.object(client._session, "get") as get:
        with pytest.raises(ValueError):
            client.service_request(bad_url)
    get.assert_not_called()


def test_shared_request_strips_caller_tokens_and_attaches_only_connected_token():
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    client._token = "connected-token"
    client._token_expires = 9999999999
    response = pytest.importorskip("requests").Response()
    response.status_code = 200
    with patch.object(client._session, "get", return_value=response) as get:
        client._portal_request(
            "https://gis.example.com/portal/sharing/rest/search?token=url-token",
            "GET",
            authenticated=True,
            params={"f": "json", "token": "param-token"},
        )
    assert "token" not in get.call_args.args[0]
    assert get.call_args.kwargs["params"] == {"f": "json", "token": "connected-token"}


def test_untrusted_destination_rejected_before_connected_token_is_sent():
    client = ArcGISClient()
    client._token = "connected-token"
    client._token_expires = 9999999999
    client._service_roots = ["https://gis.example.com/arcgis/rest/services"]
    with patch.object(client._session, "get") as get:
        with pytest.raises(ValueError):
            client.service_request(
                "https://gis.example.com:444/arcgis/rest/services/Roads/FeatureServer",
                params={"token": "attacker-supplied"},
            )
    get.assert_not_called()


def test_portal_url_comparison_requires_exact_explicit_port():
    with pytest.raises(ValueError, match="exact match"):
        validate_portal_destination(
            "https://gis.example.com:443/portal",
            allowlist="https://gis.example.com/portal",
        )


def test_switching_portals_clears_old_authentication_before_new_login():
    client = ArcGISClient()
    client.portal_url = "https://old.example.com/portal"
    client.sharing_url = "https://old.example.com/portal/sharing/rest"
    client._token = "old-portal-token"
    client._token_expires = 9999999999
    client._username = "old-user"
    client._user_info = {"username": "old-user"}
    client._auth_method = "token"
    client._reconnect_params = {"portal_url": "https://old.example.com/portal"}
    client._server_admin_url = "https://old.example.com/arcgis/admin"
    client._service_roots = ["https://old.example.com/arcgis/rest/services"]
    client._server_admin_roots = ["https://old.example.com/arcgis/admin"]

    client._set_portal_url("https://new.example.com/portal")

    assert client.portal_url == "https://new.example.com/portal"
    assert client.token is None
    assert client._username is None
    assert client._user_info is None
    assert client._auth_method is None
    assert client._reconnect_params == {}
    assert client._server_admin_url == ""
    assert client._service_roots is None
    assert client._server_admin_roots == []


@pytest.mark.parametrize("url", [
    "https://gis.example.com/arcgis/rest/services;evil/Roads/FeatureServer",
    "https://gis.example.com/arcgis/rest/services%3Bevil/Roads/FeatureServer",
])
def test_semicolons_rejected_in_urls(url):
    with pytest.raises(ValueError, match="invalid characters"):
        normalize_service_url(url)


def test_token_auth_dispatches_to_supported_client_method():
    from arcgis_portal_mcp import server
    client = MagicMock()
    client.connect_token.return_value = {"username": "tester", "fullName": "Test"}
    with patch.object(server, "_get_client", return_value=client), patch.object(server, "_check_portal_url", return_value=None):
        result = server.connect_portal(portal_url="https://gis.example.com/portal", auth_method="token", token="tkn")
    assert result["status"] == "ok"
    client.connect_token.assert_called_once_with("https://gis.example.com/portal", "tkn")


def test_read_only_or_token_auth_cannot_auto_reconnect_with_password():
    client = ArcGISClient()
    client._reconnect_params = {"portal_url": "https://gis.example.com/portal", "username": "u", "password": "p"}
    client._auth_method = "token"
    assert client._try_reconnect() is False


def test_upload_tool_rejects_outside_file_before_client_call(tmp_path):
    from arcgis_portal_mcp import server
    outside = tmp_path / "private.csv"
    outside.write_text("a\n1", encoding="utf8")
    client = MagicMock()
    with patch.object(server, "_require_connected", return_value=client), patch.dict("os.environ", {"MCP_ALLOWED_UPLOAD_DIRS": str(tmp_path / "allowed")}):
        result = server.upload_item(str(outside), "x", "CSV")
    assert result["status"] == "error"
    client.upload_file.assert_not_called()


def test_upload_tool_blocks_sensitive_files_even_inside_allowed_roots(tmp_path):
    from arcgis_portal_mcp import server

    client = MagicMock()
    sensitive_names = [
        ".env",
        ".env.local",
        ".git-credentials",
        "portal.env",
        "server.key",
        "id_rsa",
        "id_ed25519",
        "my-credentials.txt",
        "Secrets.zip",
        "db.password",
    ]
    for name in sensitive_names:
        sensitive = tmp_path / name
        sensitive.write_text("x", encoding="utf8")
        with patch.object(server, "_require_connected", return_value=client), patch.dict(
            "os.environ", {"MCP_ALLOWED_UPLOAD_DIRS": str(tmp_path)}
        ):
            result = server.upload_item(str(sensitive), "x", "CSV")
        assert result["status"] == "error", name
        assert "blocked" in result["error"], name
        client.upload_file.assert_not_called()


def test_upload_tool_still_allows_regular_gis_files(tmp_path):
    from arcgis_portal_mcp import server

    for name in ("sites.csv", "parcels.zip", "roads.geojson", "notes.txt", "Parcel Map.kmz"):
        ok = tmp_path / name
        ok.write_text("a\n1", encoding="utf8")
        client = MagicMock()
        with patch.object(server, "_require_connected", return_value=client), patch.dict(
            "os.environ", {"MCP_ALLOWED_UPLOAD_DIRS": str(tmp_path)}
        ):
            result = server.upload_item(str(ok), "x", "CSV")
        assert result["status"] == "ok", name
        client.upload_file.assert_called_once()


def test_get_item_thumbnail_rejects_non_hex_item_ids():
    from arcgis_portal_mcp.client import ArcGISClient

    for bad in (
        "../../etc/passwd",
        "C:\\Users\\hp\\.env",
        "..\\..\\evil.png",
        "",
        "short",
        "z" * 32,
        "a" * 31,
    ):
        result = ArcGISClient.get_item_thumbnail(MagicMock(), bad)
        assert "error" in result, bad
        assert "32-character hex" in result["error"], bad


def test_get_item_thumbnail_valid_id_proceeds_to_details_lookup():
    from arcgis_portal_mcp.client import ArcGISClient

    self_mock = MagicMock()
    self_mock.get_item_details.return_value = {"error": "boom"}
    valid_id = "0ad3f4b6c7d8e9f01122334455667788"
    result = ArcGISClient.get_item_thumbnail(self_mock, valid_id)
    self_mock.get_item_details.assert_called_once_with(valid_id)
    assert result == {"error": "Could not retrieve item 0ad3f4b6c7d8e9f01122334455667788"}


def test_service_path_matching_is_case_insensitive_and_allows_regional_agol():
    from arcgis_portal_mcp.security import is_arcgis_online_service_for_org
    assert url_is_within(
        "https://gis.example.com/ArcGIS/rest/services/Roads/FeatureServer",
        "https://gis.example.com/arcgis/rest/services",
    )
    assert is_arcgis_online_service_for_org(
        "https://services12.arcgis.com/Org123/ArcGIS/rest/services/Roads/FeatureServer",
        "https://example.maps.arcgis.com", "Org123",
    )


def test_regional_agol_hosted_service_hosts_are_accepted():
    from arcgis_portal_mcp.security import is_arcgis_online_service_for_org

    portal = "https://example.maps.arcgis.com"
    for host in ("services-eu1.arcgis.com", "services-ap1.arcgis.com", "services-eu2.arcgis.com"):
        assert is_arcgis_online_service_for_org(
            f"https://{host}/Org123/arcgis/rest/services/Roads/FeatureServer",
            portal,
            "Org123",
        ), host
    # Lookalike hosts still rejected.
    assert not is_arcgis_online_service_for_org(
        "https://services-eu1.arcgis.com.evil.test/Org123/arcgis/rest/services/Roads/FeatureServer",
        portal,
        "Org123",
    )


def test_read_only_client_refuses_automatic_credential_reconnect():
    client = ArcGISClient()
    client._read_only = True
    client._auth_method = "username_password"
    client._reconnect_params = {"portal_url": "https://gis.example.com/portal", "username": "u", "password": "p"}
    with patch.object(client, "connect_username_password") as reconnect:
        assert client._try_reconnect() is False
    reconnect.assert_not_called()


def test_http_error_response_url_has_no_token_query():
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    response = pytest.importorskip("requests").Response()
    response.status_code = 403
    response.url = "https://gis.example.com/portal/sharing/rest?token=private&f=json"
    with patch.object(client._session, "get", return_value=response):
        result = client._portal_request(response.url, params={"token": "private"})
    assert "token=" not in result.url
    assert "private" not in result.url



def test_sharing_request_uses_refreshed_token_after_498():
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    client.sharing_url = client.portal_url + "/sharing/rest"
    client._token = "old-token"
    client._token_expires = 9999999999
    import requests
    responses = []
    for payload in ({"error": {"code": 498, "message": "Invalid token"}}, {"ok": True}):
        response = requests.Response()
        response.status_code = 200
        response._content = __import__("json").dumps(payload).encode()
        responses.append(response)
    seen = []

    def request(url, **kwargs):
        seen.append(kwargs["params"].get("token"))
        response = responses.pop(0)
        response.url = url
        return response

    with patch.object(client._session, "get", side_effect=request), patch.object(
        client, "_try_reconnect", side_effect=lambda: setattr(client, "_token", "new-token") or True,
    ):
        assert client._sharing_request("/content/items") == {"ok": True}
    assert seen == ["old-token", "new-token"]


@pytest.mark.parametrize("error_type", [
    pytest.importorskip("requests").exceptions.ConnectionError,
    pytest.importorskip("requests").exceptions.Timeout,
])
def test_request_exception_redacts_tokens_and_drops_request_context(error_type):
    client = ArcGISClient()
    client._service_roots = ["https://gis.example.com/arcgis/rest/services"]
    client._token = "CONNECTED_SECRET_TOKEN"
    client._token_expires = time.time() + 3600
    original = error_type(
        "Request failed: https://gis.example.com/arcgis/rest/services/Roads/FeatureServer"
        "?f=json&token=CONNECTED_SECRET_TOKEN&other=ok"
    )
    with patch.object(client._session, "get", side_effect=original):
        with pytest.raises(error_type) as caught:
            client.service_request(
                "https://gis.example.com/arcgis/rest/services/Roads/FeatureServer",
                params={"f": "json"},
            )

    assert "CONNECTED_SECRET_TOKEN" not in str(caught.value)
    assert "token=[REDACTED]" in str(caught.value)
    assert caught.value.__cause__ is None
    assert getattr(caught.value, "request", None) is None
    assert getattr(caught.value, "response", None) is None


def test_request_exception_redacts_explicit_portal_token():
    import requests

    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    original = requests.exceptions.ConnectionError(
        "Failed: https://gis.example.com/portal/sharing/rest/community/self?token=CALLER_SECRET"
    )
    with patch.object(client._session, "get", side_effect=original):
        with pytest.raises(requests.exceptions.ConnectionError) as caught:
            client._portal_request(
                "https://gis.example.com/portal/sharing/rest/community/self",
                token="CALLER_SECRET",
            )
    assert "CALLER_SECRET" not in str(caught.value)
    assert "token=[REDACTED]" in str(caught.value)


def test_read_only_dispatch_blocks_arbitrary_gp_execution_and_submission():
    import asyncio

    from mcp.server.fastmcp.exceptions import ToolError

    from arcgis_portal_mcp import server

    original_read_only = server._READ_ONLY
    original_allowlist = server._TOOL_ALLOWLIST
    original_audit = server._AUDIT_LOG_PATH
    try:
        server._READ_ONLY = True
        server._TOOL_ALLOWLIST = None
        server._AUDIT_LOG_PATH = None
        server._install_guards()

        async def assert_blocked(name):
            with pytest.raises(ToolError, match="Read-only mode is active"):
                await server.mcp._tool_manager.call_tool(name, {})

        asyncio.run(assert_blocked("execute_gp_task"))
        asyncio.run(assert_blocked("submit_gp_job"))
    finally:
        server._READ_ONLY = original_read_only
        server._TOOL_ALLOWLIST = original_allowlist
        server._AUDIT_LOG_PATH = original_audit
        server._install_guards()
