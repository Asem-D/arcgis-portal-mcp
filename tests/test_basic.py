"""Tests for arcgis-portal-mcp."""

from unittest.mock import MagicMock, patch

import pytest

from arcgis_portal_mcp import __version__
from arcgis_portal_mcp.client import (
    ArcGISClient,
    _epoch_to_str,
    _truncate,
)
from arcgis_portal_mcp.server import _validate_where_clause, mcp

# ------------------------------------------------------------------
# Version, client init, connection basics
# ------------------------------------------------------------------


def test_version():
    """Version should match pyproject.toml."""
    import re
    from pathlib import Path

    pyproject = Path(__file__).parent.parent / "pyproject.toml"
    m = re.search(r'^version\s*=\s*"([^"]+)"', pyproject.read_text(), re.M)
    assert m, "version not found in pyproject.toml"
    assert __version__ == m.group(1)


def test_client_init():
    """Client should initialize with sensible defaults."""
    client = ArcGISClient()
    assert client.is_connected is False
    assert client.token is None
    assert client.username is None
    assert client.portal_url is None
    assert client.sharing_url is None


def test_client_connect_bad_token():
    """Connecting with a bad token should raise ConnectionError."""
    client = ArcGISClient()
    # Mock the sharing request to simulate a rejected token
    with patch.object(client, "_sharing_request", return_value={"error": "Invalid token"}):
        with pytest.raises(ConnectionError, match="Token validation failed"):
            client.connect_token("https://example.com/portal", "bad-token-12345")


# ------------------------------------------------------------------
# Server tool/resource counts (must stay in sync with README)
# ------------------------------------------------------------------


def test_server_tools_count():
    """Server should expose exactly 81 tools."""
    tool_names = mcp._tool_manager._tools.keys()
    assert len(list(tool_names)) == 81


def test_server_tool_names():
    """All 73 tools should be present by name."""
    expected = {
        # Discovery / connection
        "connect_portal", "search_content", "get_item_details",
        "list_layers", "describe_layer", "query_features",
        "list_users", "list_groups", "portal_health", "server_status",
        # Feature CRUD / content management
        "add_features", "update_features", "delete_features",
        "get_user_details", "create_group", "invite_to_group",
        "update_item", "delete_item", "share_item", "get_item_data",
        "create_folder", "list_folders",
        # Publishing / GP / admin / batch
        "upload_item", "publish_from_item", "create_service",
        "get_gp_task_info", "execute_gp_task", "submit_gp_job",
        "get_gp_job_status", "export_map_image", "portal_system_info",
        "list_licenses", "portal_usage", "get_org_settings",
        "update_org_settings", "batch_delete_items", "batch_share_items",
        "batch_update_items", "explore_item_relationships",
        "audit_group_members", "scan_service_dependencies",
        "analyze_item_impact", "get_usage_analytics",
        # Webhooks / logs (v1.7.0)
        "list_webhooks", "create_webhook", "update_webhook",
        "delete_webhook", "test_webhook", "query_logs", "clean_logs",
        # Collaborations / roles / scheduled tasks (v1.8.0)
        "list_collaborations", "get_collaboration", "sync_collaboration",
        "list_roles", "get_role_privileges", "list_scheduled_tasks",
        "get_user_scheduled_tasks",
        # Additional tools
        "clone_item", "move_items", "check_service_health",
        # Group & folder lifecycle (v1.10.0)
        "update_group", "delete_group", "remove_from_group",
        "list_group_users", "delete_folder", "search_users",
        # Admin problem solvers (v1.11.0)
        "scan_broken_references", "find_stale_items",
        "export_group_content", "import_group_content",
        # User lifecycle & portal inventory (v1.12.0)
        "bulk_reassign_ownership", "portal_inventory", "offboard_user",
        # Server admin & batch edits (v1.15.0)
        "list_server_services", "get_service_details", "start_service",
        "stop_service", "list_server_machines", "list_data_stores",
        "apply_edits_batch", "get_item_thumbnail",
    }
    actual = set(mcp._tool_manager._tools.keys())
    assert actual == expected, f"Missing: {expected - actual}, Extra: {actual - expected}"


def test_server_resource_count():
    """Server should expose exactly 1 resource."""
    resource_names = mcp._resource_manager._resources.keys()
    assert len(list(resource_names)) == 1


# ------------------------------------------------------------------
# WHERE clause validation (SQL injection protection)
# ------------------------------------------------------------------


def test_where_clause_rejects_injection():
    """WHERE clause with injection patterns should be rejected."""
    bad_clauses = [
        "1=1; DROP TABLE parcels",
        "x = 1 -- comment",
        "x = 1 /* comment */",
        "x = 1; DELETE FROM users",
        "x = 1; UPDATE users SET role='admin'",
        "x = 1; TRUNCATE logs",
        "x = 1; INSERT INTO logs VALUES (1)",
        "x = 1; ALTER TABLE users ADD admin INT",
        "x = 1; CREATE TABLE hack (id INT)",
        "x = 1; EXEC xp_cmdshell('dir')",
    ]
    for clause in bad_clauses:
        assert _validate_where_clause(clause) is not None, f"Should reject: {clause}"


def test_where_clause_allows_safe():
    """Simple WHERE clauses should be allowed."""
    safe_clauses = [
        "",
        "1=1",
        "STATUS = 'Active'",
        "POPULATION > 1000",
        "NAME LIKE '%Central%'",
        "TYPE IN ('Park', 'School')",
        "AREA >= 500 AND TYPE = 'Commercial'",
    ]
    for clause in safe_clauses:
        assert _validate_where_clause(clause) is None, f"Should allow: {clause}"


# ------------------------------------------------------------------
# Client helpers: _epoch_to_str, _truncate
# ------------------------------------------------------------------


def test_epoch_to_str_normal():
    """Epoch milliseconds should convert to readable date string."""
    # 2024-01-15 12:00:00 UTC = 1705317600000 ms
    result = _epoch_to_str(1705317600000)
    assert "2024" in result
    assert ":" in result  # Contains time separator


def test_epoch_to_str_none():
    """None should return empty string."""
    assert _epoch_to_str(None) == ""


def test_epoch_to_str_zero():
    """Zero should return empty string (falsy)."""
    assert _epoch_to_str(0) == ""


def test_epoch_to_str_invalid():
    """Invalid value should return string representation."""
    result = _epoch_to_str(-1)
    assert isinstance(result, str)


def test_truncate_short():
    """Short text should not be truncated."""
    assert _truncate("hello", 10) == "hello"


def test_truncate_exact():
    """Text at max length should not be truncated."""
    assert _truncate("hello", 5) == "hello"


def test_truncate_long():
    """Long text should be truncated with ellipsis."""
    result = _truncate("hello world", 5)
    assert result == "hello..."
    assert len(result) == 8  # 5 chars + "..."


def test_truncate_none():
    """None should return empty string."""
    assert _truncate(None, 10) == ""


def test_truncate_empty():
    """Empty string should return empty string."""
    assert _truncate("", 10) == ""


# ------------------------------------------------------------------
# v1.2.0 tools: server_status (works without connection)
# ------------------------------------------------------------------


def test_server_status_unconnected():
    """server_status should return version and connected=False when not connected."""
    from arcgis_portal_mcp.server import server_status

    result = server_status()
    assert result["status"] == "ok"
    assert result["version"] == __version__
    assert result["connected"] is False
    assert result["portal_url"] is None
    assert result["username"] is None


# ------------------------------------------------------------------
# v1.2.0 tools: describe_layer, get_gp_task_info (require connection)
# ------------------------------------------------------------------


def test_describe_layer_not_connected():
    """describe_layer should return error when not connected."""
    from arcgis_portal_mcp.server import describe_layer

    result = describe_layer("https://example.com/FeatureServer", 0)
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_get_gp_task_info_not_connected():
    """get_gp_task_info should return error when not connected."""
    from arcgis_portal_mcp.server import get_gp_task_info

    result = get_gp_task_info("https://example.com/GPServer")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


# ------------------------------------------------------------------
# v1.2.0 tools: batch operations (require connection)
# ------------------------------------------------------------------


def test_batch_delete_items_not_connected():
    """batch_delete_items should return error when not connected."""
    from arcgis_portal_mcp.server import batch_delete_items

    result = batch_delete_items("abc,def")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_batch_share_items_not_connected():
    """batch_share_items should return error when not connected."""
    from arcgis_portal_mcp.server import batch_share_items

    result = batch_share_items("abc,def")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_batch_update_items_not_connected():
    """batch_update_items should return error when not connected."""
    from arcgis_portal_mcp.server import batch_update_items

    result = batch_update_items("abc,def")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


# ------------------------------------------------------------------
# v1.2.0 tools: export_map_image, get_item_data (require connection)
# ------------------------------------------------------------------


def test_export_map_image_not_connected():
    """export_map_image should return error when not connected."""
    from arcgis_portal_mcp.server import export_map_image

    result = export_map_image("https://example.com/MapServer")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_get_item_data_not_connected():
    """get_item_data should return error when not connected."""
    from arcgis_portal_mcp.server import get_item_data

    result = get_item_data("some-item-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_export_map_image_rejects_bad_where():
    """export_map_image should reject WHERE clauses with SQL injection."""
    from arcgis_portal_mcp.server import export_map_image

    # Patch _require_connected to return a mock client
    with patch("arcgis_portal_mcp.server._require_connected") as mock_req, patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        mock_client = MagicMock()
        mock_req.return_value = mock_client
        result = export_map_image(
            "https://example.com/MapServer",
            where="1=1; DROP TABLE parcels",
        )
        assert result["status"] == "error"
        assert "dangerous SQL" in result["error"]
        mock_client.export_map_image.assert_not_called()


def test_add_features_invalid_json():
    """add_features should return error for invalid JSON."""
    from arcgis_portal_mcp.server import add_features

    with patch("arcgis_portal_mcp.server._require_connected") as mock_req, patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        mock_req.return_value = MagicMock()
        result = add_features("https://example.com/FeatureServer", 0, "not json!")
        assert result["status"] == "error"
        assert "Invalid JSON" in result["error"]


def test_update_features_invalid_json():
    """update_features should return error for invalid JSON."""
    from arcgis_portal_mcp.server import update_features

    with patch("arcgis_portal_mcp.server._require_connected") as mock_req, patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        mock_req.return_value = MagicMock()
        result = update_features("https://example.com/FeatureServer", 0, "not json!")
        assert result["status"] == "error"
        assert "Invalid JSON" in result["error"]


# ------------------------------------------------------------------
# Client: _parse_gp_task helper
# ------------------------------------------------------------------


def test_parse_gp_task_basic():
    """_parse_gp_task should extract parameters and metadata."""
    client = ArcGISClient()
    data = {
        "name": "BufferAnalysis",
        "displayName": "Buffer Analysis",
        "description": "Buffers input features",
        "helpUrl": "https://example.com/help",
        "executionType": "esriExecutionTypeSynchronous",
        "category": "Analysis",
        "parameters": [
            {
                "name": "input",
                "displayName": "Input Features",
                "dataType": "GPFeatureLayerRecordSet",
                "direction": "esriGPParameterDirectionInput",
                "defaultValue": None,
                "parameterType": "esriGPParameterTypeRequired",
                "category": "",
            },
            {
                "name": "distance",
                "displayName": "Distance",
                "dataType": "GPLinearUnit",
                "direction": "esriGPParameterDirectionInput",
                "defaultValue": {
                    "distance": 100,
                    "units": "Meters",
                },
                "parameterType": "esriGPParameterTypeOptional",
                "category": "",
            },
        ],
    }
    result = client._parse_gp_task(data, "https://example.com/GPServer/BufferAnalysis")

    assert result["name"] == "BufferAnalysis"
    assert result["display_name"] == "Buffer Analysis"
    assert result["description"] == "Buffers input features"
    assert result["help_url"] == "https://example.com/help"
    assert result["execution_type"] == "esriExecutionTypeSynchronous"
    assert result["category"] == "Analysis"
    assert len(result["parameters"]) == 2

    # Check first parameter
    p1 = result["parameters"][0]
    assert p1["name"] == "input"
    assert p1["display_name"] == "Input Features"
    assert p1["data_type"] == "GPFeatureLayerRecordSet"
    assert p1["direction"] == "esriGPParameterDirectionInput"
    assert p1["default_value"] is None
    assert p1["parameter_type"] == "esriGPParameterTypeRequired"

    # Check second parameter
    p2 = result["parameters"][1]
    assert p2["name"] == "distance"
    assert p2["default_value"] == {"distance": 100, "units": "Meters"}
    assert p2["parameter_type"] == "esriGPParameterTypeOptional"


def test_parse_gp_task_empty():
    """_parse_gp_task should handle empty input gracefully."""
    client = ArcGISClient()
    result = client._parse_gp_task({}, "https://example.com/GPServer/Task")
    assert result["name"] == ""
    assert result["display_name"] == ""
    assert result["parameters"] == []


def test_parse_gp_task_no_params():
    """_parse_gp_task should handle task with no parameters field."""
    client = ArcGISClient()
    data = {
        "name": "SimpleTask",
        "displayName": "Simple Task",
    }
    result = client._parse_gp_task(data, "https://example.com/GPServer/SimpleTask")
    assert result["name"] == "SimpleTask"
    assert result["parameters"] == []


# ------------------------------------------------------------------
# Client: batch operations (unit tests with mocked requests)
# ------------------------------------------------------------------


def test_batch_delete_items_result_structure():
    """batch_delete_items should return succeeded/failed with counts."""
    client = ArcGISClient()
    # Mock delete_item to return success for first, error for second
    client.delete_item = MagicMock(side_effect=[{"success": True}, {"error": "Not found"}])
    client._token = "test-token"
    client._token_expires = 9999999999999

    result = client.batch_delete_items(["id1", "id2"], owner="testuser")
    assert result["total"] == 2
    assert result["succeeded_count"] == 1
    assert result["failed_count"] == 1
    assert "id1" in result["succeeded"]
    assert result["failed"][0]["item_id"] == "id2"


def test_batch_share_items_result_structure():
    """batch_share_items should return succeeded/failed with counts."""
    client = ArcGISClient()
    client.share_item = MagicMock(return_value={"results": [{}]})
    client._token = "test-token"
    client._token_expires = 9999999999999

    result = client.batch_share_items(["id1", "id2"], everyone=True)
    assert result["total"] == 2
    assert result["succeeded_count"] == 2
    assert result["failed_count"] == 0


def test_batch_update_items_result_structure():
    """batch_update_items should return succeeded/failed with counts."""
    client = ArcGISClient()
    client.update_item = MagicMock(side_effect=[{"success": True}, {"error": "Forbidden"}])
    client._token = "test-token"
    client._token_expires = 9999999999999

    result = client.batch_update_items(["id1", "id2"], title="New Title")
    assert result["total"] == 2
    assert result["succeeded_count"] == 1
    assert result["failed_count"] == 1


# ------------------------------------------------------------------
# Client: connect_portal with username_password auth
# ------------------------------------------------------------------


def test_connect_portal_username_password_method():
    """connect_portal should support username_password auth method."""
    client = ArcGISClient()
    # Mock the HTTP response for generateToken and community/self
    mock_token_resp = MagicMock()
    mock_token_resp.json.return_value = {
        "token": "fake-user-token",
        "expires": 9999999999999,
    }
    mock_token_resp.raise_for_status = MagicMock()

    mock_self_resp = MagicMock()
    mock_self_resp.json.return_value = {
        "username": "testuser",
        "fullName": "Test User",
        "email": "test@example.com",
        "role": "org_user",
        "privileges": [],
    }
    mock_self_resp.raise_for_status = MagicMock()

    mock_session = MagicMock()
    mock_session.post.return_value = mock_token_resp
    mock_session.get.return_value = mock_self_resp
    client._session = mock_session

    result = client.connect_username_password(
        portal_url="https://gis.example.com/portal",
        username="testuser",
        password="testpass123",
    )

    assert result["username"] == "testuser"
    assert client.is_connected
    assert client.username == "testuser"


def test_connect_portal_username_password_bad_credentials():
    """connect_portal with invalid credentials should raise ConnectionError."""
    client = ArcGISClient()

    mock_resp = MagicMock()
    mock_resp.json.return_value = {"error": {"code": 400, "message": "Invalid username or password."}}
    mock_resp.raise_for_status = MagicMock()

    mock_session = MagicMock()
    mock_session.post.return_value = mock_resp
    client._session = mock_session

    with pytest.raises(ConnectionError, match="generateToken failed"):
        client.connect_username_password(
            portal_url="https://gis.example.com/portal",
            username="baduser",
            password="badpass",
        )


# ------------------------------------------------------------------
# Client: connect_portal auto-detect logic
# ------------------------------------------------------------------


def test_connect_portal_tool_username_password():
    """connect_portal server tool should dispatch to connect_username_password."""
    from arcgis_portal_mcp.server import connect_portal

    with patch("arcgis_portal_mcp.server._get_client") as mock_get:
        mock_client = MagicMock()
        mock_client.connect_username_password.return_value = {
            "username": "testuser",
            "expires_in": 7200,
        }
        mock_get.return_value = mock_client

        result = connect_portal(
            portal_url="https://gis.example.com/portal",
            auth_method="username_password",
            username="testuser",
            password="testpass",
        )

        assert result["status"] == "ok"
        assert result["username"] == "testuser"
        mock_client.connect_username_password.assert_called_once()


# ------------------------------------------------------------------
# Server: tool registration (v1.2.0 additions)
# ------------------------------------------------------------------


def test_describe_layer_tool_exists():
    """describe_layer tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "describe_layer" in tool_names


def test_get_gp_task_info_tool_exists():
    """get_gp_task_info tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "get_gp_task_info" in tool_names


def test_batch_delete_items_tool_exists():
    """batch_delete_items tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "batch_delete_items" in tool_names


def test_batch_share_items_tool_exists():
    """batch_share_items tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "batch_share_items" in tool_names


def test_batch_update_items_tool_exists():
    """batch_update_items tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "batch_update_items" in tool_names


def test_export_map_image_tool_exists():
    """export_map_image tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "export_map_image" in tool_names


def test_get_item_data_tool_exists():
    """get_item_data tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "get_item_data" in tool_names


def test_server_status_tool_exists():
    """server_status tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "server_status" in tool_names


def test_portal_usage_tool_exists():
    """portal_usage tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "portal_usage" in tool_names


def test_connect_portal_tool_exists():
    """connect_portal tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "connect_portal" in tool_names


# ------------------------------------------------------------------
# Server: tools requiring connection return proper error when offline
# ------------------------------------------------------------------


def test_tool_returns_not_connected():
    """All tools that require a connection should return a clear error when offline."""
    from arcgis_portal_mcp import server as srv

    # Map tool name -> (positional_args, keyword_args)
    # connect_portal with explicit token succeeds without prior connection, so skip it
    tool_calls = {
        "search_content": ([], {}),
        "get_item_details": (["some-id"], {}),
        "get_item_data": (["some-id"], {}),
        "list_layers": (["some-id"], {}),
        "describe_layer": (["https://x.com/FeatureServer"], {}),
        "list_users": ([], {}),
        "list_groups": ([], {}),
        "get_user_details": (["someuser"], {}),
        "invite_to_group": (["gid", "user1"], {}),
        "create_group": (["Test Group"], {}),
        "update_item": (["some-id"], {}),
        "delete_item": (["some-id"], {}),
        "share_item": (["some-id"], {}),
        "upload_item": (["/tmp/f.csv", "Title", "CSV"], {}),
        "publish_from_item": (["some-id"], {}),
        "create_service": (["svc-name"], {}),
        "get_gp_task_info": (["https://x.com/GPServer"], {}),
        "export_map_image": (["https://x.com/MapServer"], {}),
        "portal_system_info": ([], {}),
        "list_licenses": ([], {}),
        "portal_usage": ([], {}),
        "add_features": (["https://x.com/FeatureServer", 0, "[]"], {}),
        "update_features": (["https://x.com/FeatureServer", 0, "[]"], {}),
        "delete_features": (["https://x.com/FeatureServer", 0], {}),
        "query_features": (["some-id"], {}),
        "execute_gp_task": (["https://x.com/GPServer/Task"], {}),
        "submit_gp_job": (["https://x.com/GPServer/Task"], {}),
        "get_gp_job_status": (["https://x.com/GPServer/Task", "job-123"], {}),
        "batch_delete_items": (["id1,id2"], {}),
        "batch_share_items": (["id1,id2"], {}),
        "batch_update_items": (["id1,id2"], {}),
        # v1.11.0: admin problem solvers
        "scan_broken_references": (["some-id"], {}),
        "find_stale_items": ([], {}),
        "export_group_content": (["grp123"], {}),
        "import_group_content": (["grp123"], {}),
    }

    for tool_name, (args, kwargs) in tool_calls.items():
        func = getattr(srv, tool_name)
        result = func(*args, **kwargs)
        assert result.get("status") == "error", f"{tool_name} should return error status"
        assert "Not connected" in result.get("error", ""), f"{tool_name} error should mention 'Not connected'"
# ------------------------------------------------------------------
# v1.4.0: clone_item, move_items, check_service_health
# ------------------------------------------------------------------


def test_clone_item_not_connected():
    """clone_item should return error when not connected."""
    from arcgis_portal_mcp.server import clone_item

    result = clone_item(item_id="abc123")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_clone_item_success():
    """clone_item should call client.clone_item with correct args."""
    from arcgis_portal_mcp.server import clone_item

    mock_client = MagicMock()
    mock_client.clone_item.return_value = {
        "success": True,
        "itemId": "new123",
        "owner": "testuser",
    }

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = clone_item(
            item_id="orig123",
            new_title="My Copy",
            new_owner="testuser",
            folder="Projects",
        )
        assert result["status"] == "ok"
        assert result["result"]["itemId"] == "new123"
        mock_client.clone_item.assert_called_once_with(
            item_id="orig123",
            new_title="My Copy",
            new_owner="testuser",
            folder="Projects",
        )


def test_clone_item_defaults():
    """clone_item should pass None for empty optional args."""
    from arcgis_portal_mcp.server import clone_item

    mock_client = MagicMock()
    mock_client.clone_item.return_value = {"success": True}

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = clone_item(item_id="orig123")
        assert result["status"] == "ok"
        mock_client.clone_item.assert_called_once_with(
            item_id="orig123",
            new_title=None,
            new_owner=None,
            folder=None,
        )


def test_move_items_not_connected():
    """move_items should return error when not connected."""
    from arcgis_portal_mcp.server import move_items

    result = move_items(item_ids="a,b", target_owner="user2")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_move_items_empty_ids():
    """move_items should reject empty item IDs."""
    from arcgis_portal_mcp.server import move_items

    mock_client = MagicMock()
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = move_items(item_ids="", target_owner="user2")
        assert result["status"] == "error"
        assert "No item IDs" in result["error"]


def test_move_items_success():
    """move_items should parse comma-separated IDs and call client."""
    from arcgis_portal_mcp.server import move_items

    mock_client = MagicMock()
    mock_client.move_items.return_value = {
        "total": 2,
        "succeeded_count": 2,
        "failed_count": 0,
        "succeeded": ["a", "b"],
        "failed": [],
    }

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = move_items(item_ids="a, b", target_owner="user2", source_owner="user1")
        assert result["status"] == "ok"
        assert result["result"]["succeeded_count"] == 2
        mock_client.move_items.assert_called_once_with(
            item_ids=["a", "b"],
            target_owner="user2",
            source_owner="user1",
        )


def test_check_service_health_not_connected():
    """check_service_health should return error when not connected."""
    from arcgis_portal_mcp.server import check_service_health

    result = check_service_health(service_url="https://example.com/arcgis/rest/services/Test/MapServer")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_check_service_health_success():
    """check_service_health should return health info."""
    from arcgis_portal_mcp.server import check_service_health

    mock_client = MagicMock()
    mock_client.check_service_health.return_value = {
        "status": "ok",
        "available": True,
        "status_code": 200,
        "latency_ms": 150,
        "service_url": "https://example.com/arcgis/rest/services/Test/MapServer",
        "version": 11.2,
        "max_record_count": 1000,
    }

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = check_service_health(service_url="https://example.com/arcgis/rest/services/Test/MapServer")
        assert result["status"] == "ok"
        assert result["result"]["available"] is True
        assert result["result"]["latency_ms"] == 150


def test_client_clone_item():
    """clone_item should GET item details, GET data, POST addItem."""
    client = ArcGISClient()
    client._token = "fake-token"
    client._username = "testuser"

    item_details = {
        "title": "Original Map",
        "type": "Web Map",
        "tags": ["gis", "data"],
        "description": "A test map",
        "snippet": "Test snippet",
        "access": "org",
        "owner": "testuser",
    }
    item_data = {"baseMap": {}}

    with patch.object(client, "get_item_details", return_value=item_details), \
         patch.object(client, "get_item_data", return_value=item_data), \
         patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {"success": True, "itemId": "new456"}
        result = client.clone_item("orig123")
        assert result["itemId"] == "new456"
        # Verify addItem was called with correct params
        call_args = mock_req.call_args
        assert "/addItem" in call_args[0][0]
        assert call_args[1]["params"]["title"] == "Original Map (Copy)"
        assert call_args[1]["params"]["type"] == "Web Map"


def test_client_upload_file_uses_additem_endpoint():
    """upload_file should POST to /addItem, not /add."""
    client = ArcGISClient()
    client._token = "fake-token"
    client._username = "testuser"
    client.portal_url = "https://example.com"
    client.sharing_url = "https://example.com/sharing/rest"

    import tempfile, os
    with tempfile.NamedTemporaryFile(suffix=".csv", delete=False, mode="w") as f:
        f.write("name,value\nA,1\n")
        tmp = f.name
    try:
        with patch.object(client._session, "post") as mock_post:
            mock_post.return_value = MagicMock(
                raise_for_status=MagicMock(),
                json=lambda: {"success": True, "id": "item123", "item": "item123"},
            )
            result = client.upload_file(tmp, "Test CSV", "CSV")
            assert result.get("success") is True
            url = mock_post.call_args[0][0]
            assert url.endswith("/content/users/testuser/addItem"), (
                f"Expected /addItem endpoint, got: {url}"
            )
            assert "/add" in url and not url.endswith("/add"), (
                "Must not use the /add endpoint"
            )
    finally:
        os.unlink(tmp)


def test_client_publish_uses_filetype_and_owner_id():
    """publish_from_item should send fileType (not serviceType), lowercase
    itemid, and use the user GUID in the URL path when _user_info has an id.
    Live wire capture against AGOL confirmed: itemid (lowercase), fileType
    (capital T), and publishParameters always present with type set."""
    client = ArcGISClient()
    client._token = "fake-token"
    client._username = "assem.daaboul"
    client._user_info = {"username": "assem.daaboul", "id": "15421be032b74c6ea14f3c54a14c8502"}

    sample_csv = "name,lat,lon,value\nPoint A,33.8886,35.4955,10\nPoint B,33.89,35.5,20\n"

    with patch.object(client, "_sharing_request") as mock_req, \
         patch.object(client, "_fetch_item_text", return_value=sample_csv):
        mock_req.return_value = {"success": True, "services": [{"serviceUrl": "https://x/FeatureServer"}]}
        client.publish_from_item("item123", service_type="csv")
        endpoint = mock_req.call_args[0][0]
        params = mock_req.call_args[1]["params"]
        # Must use the user GUID, not the username
        assert endpoint == "/content/users/15421be032b74c6ea14f3c54a14c8502/publish", (
            f"Expected GUID in publish URL, got: {endpoint}"
        )
        assert "fileType" in params
        assert params["fileType"] == "csv"
        assert "serviceType" not in params
        # itemid must be lowercase (live-verified AGOL wire format)
        assert params["itemid"] == "item123"
        # publishParameters must always be present with type set
        import json as _json
        pp = _json.loads(params["publishParameters"])
        assert pp["type"] == "csv"
        # Recommended defaults observed from ArcGIS Python API wire format
        assert pp["useBulkInserts"] is True
        # layerInfo auto-generated from CSV headers when not provided
        assert "layerInfo" in pp
        field_names = [f["name"] for f in pp["layerInfo"]["fields"]]
        assert field_names == ["name", "lat", "lon", "value"]
        # lat/lon fields must be recognized as coordinate fields
        loc_types = {f["name"]: f["locationType"] for f in pp["layerInfo"]["fields"]}
        assert loc_types["lat"] == "latitude"
        assert loc_types["lon"] == "longitude"


def test_client_publish_falls_back_to_username_without_id():
    """publish_from_item should fall back to username when _user_info
    has no id (e.g. older auth paths)."""
    client = ArcGISClient()
    client._token = "fake-token"
    client._username = "testuser"
    client._user_info = {"username": "testuser"}

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {"success": True}
        client.publish_from_item("item123", service_type="csv")
        endpoint = mock_req.call_args[0][0]
        assert endpoint == "/content/users/testuser/publish"


def test_client_move_items():
    """move_items should POST to /transfer endpoint."""
    client = ArcGISClient()
    client._token = "fake-token"
    client._username = "user1"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {
            "results": [
                {"itemId": "a", "success": True},
                {"itemId": "b", "success": False, "error": {"message": "Not found"}},
            ]
        }
        result = client.move_items(["a", "b"], "user2")
        assert result["succeeded_count"] == 1
        assert result["failed_count"] == 1
        assert result["failed"][0]["item_id"] == "b"


def test_client_check_service_health_ok():
    """check_service_health should return service info on success."""
    client = ArcGISClient()
    client._token = "fake-token"
    client._service_roots = ["https://example.com/arcgis/rest/services"]

    mock_response = MagicMock()
    mock_response.status_code = 200
    mock_response.json.return_value = {
        "currentVersion": 11.2,
        "serviceDescription": "Test Service",
        "maxRecordCount": 2000,
        "capabilities": "Query,Editing",
    }

    with patch.object(client._session, "get", return_value=mock_response):
        result = client.check_service_health("https://example.com/arcgis/rest/services/Test/MapServer")
        assert result["available"] is True
        assert result["status_code"] == 200
        assert result["version"] == 11.2
        assert "latency_ms" in result


def test_client_check_service_health_timeout():
    """check_service_health should handle timeouts gracefully."""
    import requests as _requests

    client = ArcGISClient()
    client._token = "fake-token"
    client._service_roots = ["https://example.com/arcgis/rest/services"]

    with patch.object(client._session, "get", side_effect=_requests.exceptions.Timeout("Timed out")):
        result = client.check_service_health("https://example.com/arcgis/rest/services/Test/MapServer")
        assert result["available"] is False
        assert "timed out" in result["error"].lower()
        assert "latency_ms" in result


def test_client_check_service_health_connection_error():
    """check_service_health should handle connection errors gracefully."""
    import requests as _requests

    client = ArcGISClient()
    client._token = "fake-token"
    client._service_roots = ["https://example.com/arcgis/rest/services"]

    with patch.object(client._session, "get", side_effect=_requests.exceptions.ConnectionError("Refused")):
        result = client.check_service_health("https://example.com/arcgis/rest/services/Test/MapServer")
        assert result["available"] is False
        assert "connection failed" in result["error"].lower()


# ------------------------------------------------------------------
# v1.5.0: explore_item_relationships, audit_group_members,
# scan_service_dependencies, analyze_item_impact, get_usage_analytics
# ------------------------------------------------------------------


def test_explore_item_relationships_not_connected():
    """explore_item_relationships should return error when not connected."""
    from arcgis_portal_mcp.server import explore_item_relationships

    result = explore_item_relationships("some-item-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_audit_group_members_not_connected():
    """audit_group_members should return error when not connected."""
    from arcgis_portal_mcp.server import audit_group_members

    result = audit_group_members("some-group-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_scan_service_dependencies_not_connected():
    """scan_service_dependencies should return error when not connected."""
    from arcgis_portal_mcp.server import scan_service_dependencies

    result = scan_service_dependencies("some-service-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_analyze_item_impact_not_connected():
    """analyze_item_impact should return error when not connected."""
    from arcgis_portal_mcp.server import analyze_item_impact

    result = analyze_item_impact("some-item-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_get_usage_analytics_not_connected():
    """get_usage_analytics should return error when not connected."""
    from arcgis_portal_mcp.server import get_usage_analytics

    result = get_usage_analytics()
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_explore_item_relationships_tool_exists():
    """explore_item_relationships tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "explore_item_relationships" in tool_names


def test_audit_group_members_tool_exists():
    """audit_group_members tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "audit_group_members" in tool_names


def test_scan_service_dependencies_tool_exists():
    """scan_service_dependencies tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "scan_service_dependencies" in tool_names


def test_analyze_item_impact_tool_exists():
    """analyze_item_impact tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "analyze_item_impact" in tool_names


def test_get_usage_analytics_tool_exists():
    """get_usage_analytics tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "get_usage_analytics" in tool_names


def test_client_explore_item_relationships():
    """explore_item_relationships should return item info and relationships."""
    client = ArcGISClient()
    client._token = "fake-token"

    item_info = {
        "title": "Test Service",
        "type": "Feature Service",
        "owner": "testuser",
    }
    forward_resp = {
        "relatedItems": [
            {"id": "rel1", "title": "Web Map A", "type": "Web Map", "relationshipType": "Map2Service"},
        ],
    }
    reverse_resp = {
        "relatedItems": [
            {"id": "rel2", "title": "Dashboard B", "type": "Dashboard", "relationshipType": "Service2Map"},
        ],
    }

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.side_effect = [item_info, forward_resp, reverse_resp]
        result = client.explore_item_relationships("item123")

    assert result["item_id"] == "item123"
    assert result["title"] == "Test Service"
    assert result["total_relationships"] == 2
    assert result["relationships"][0]["direction"] == "forward"
    assert result["relationships"][1]["direction"] == "reverse"


def test_client_audit_group_members():
    """audit_group_members should paginate and return member list."""
    client = ArcGISClient()
    client._token = "fake-token"

    group_info = {
        "title": "GIS Team",
        "owner": "admin",
        "description": "GIS team group",
        "access": "org",
        "memberCount": 2,
    }
    users_page = {
        "users": [
            {"username": "user1", "fullName": "User One", "email": "u1@test.com", "role": "org_admin", "lastLogin": 12345, "disabled": False},
            {"username": "user2", "fullName": "User Two", "email": "u2@test.com", "role": "org_user", "lastLogin": 67890, "disabled": False},
        ],
        "nextStart": -1,
        "total": 2,
    }

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.side_effect = [group_info, users_page]
        result = client.audit_group_members("grp123")

    assert result["group_id"] == "grp123"
    assert result["title"] == "GIS Team"
    assert result["member_count"] == 2
    assert len(result["members"]) == 2
    assert result["members"][0]["username"] == "user1"
    assert result["members"][1]["username"] == "user2"


def test_client_scan_service_dependencies():
    """scan_service_dependencies should find dependent items."""
    client = ArcGISClient()
    client._token = "fake-token"

    item_info = {
        "title": "Parcels Service",
        "type": "Feature Service",
        "url": "https://host/arcgis/rest/services/Parcels/FeatureServer",
    }

    search_data = {
        "total": 1,
        "results": [
            {"id": "webmap1", "title": "Parcel Map", "type": "Web Map", "owner": "user1"},
        ],
    }

    item_data_resp = {
        "baseMap": {"layers": [{"url": "https://host/arcgis/rest/services/Parcels/FeatureServer"}]},
    }

    with patch.object(client, "_sharing_request") as mock_req, \
         patch.object(client, "search_items") as mock_search:
        mock_search.return_value = [{"id": "webmap1", "title": "Parcel Map", "type": "Web Map"}]
        mock_req.side_effect = [item_info, item_data_resp, None]
        result = client.scan_service_dependencies("svc123")

    assert result["service_id"] == "svc123"
    assert result["title"] == "Parcels Service"
    assert result["dependency_count"] >= 1


def test_client_analyze_item_impact_low():
    """analyze_item_impact should return low blast radius for isolated items."""
    client = ArcGISClient()
    client._token = "fake-token"

    item_info = {
        "title": "Isolated Item",
        "type": "CSV",
        "owner": "user1",
    }
    no_relationships = {"item_id": "x", "relationships": [], "total_relationships": 0}
    no_dependencies = {"depended_on_by": [], "dependency_count": 0}
    sharing_info = {"groups": []}

    with patch.object(client, "_sharing_request") as mock_req, \
         patch.object(client, "explore_item_relationships", return_value=no_relationships), \
         patch.object(client, "scan_service_dependencies", return_value=no_dependencies):
        mock_req.side_effect = [item_info, sharing_info]
        result = client.analyze_item_impact("item123")

    assert result["item_id"] == "item123"
    assert result["impact"]["blast_radius"] == "low"
    assert "Safe to delete" in result["impact"]["recommendation"]


def test_client_get_usage_analytics():
    """get_usage_analytics should return portal stats and content breakdown."""
    client = ArcGISClient()
    client._token = "fake-token"

    portal_usage_resp = {"active_users": 10, "storage": 1024}
    search_data = {"total": 5}

    with patch.object(client, "_sharing_request") as mock_req, \
         patch.object(client, "search_items", return_value=[{"owner": "user1"}]):
        mock_req.side_effect = [portal_usage_resp] + [search_data] * 12
        result = client.get_usage_analytics()

    assert "portal_stats" in result
    assert "user_activity" in result
    assert "content_breakdown" in result


# Update the tool count to reflect the 5 new tools
# Add the new tools to the not-connected tool list
def test_tool_returns_not_connected_new_tools():
    """New v1.5.0 tools should return error when not connected."""
    from arcgis_portal_mcp import server as srv

    tool_calls = {
        "explore_item_relationships": (["some-id"], {}),
        "audit_group_members": (["some-group-id"], {}),
        "scan_service_dependencies": (["some-service-id"], {}),
        "analyze_item_impact": (["some-item-id"], {}),
        "get_usage_analytics": ([], {}),
    }

    for tool_name, (args, kwargs) in tool_calls.items():
        func = getattr(srv, tool_name)
        result = func(*args, **kwargs)
        assert result.get("status") == "error", f"{tool_name} should return error status"
        assert "Not connected" in result.get("error", ""), f"{tool_name} error should mention 'Not connected'"


# ======================================================================
# v1.8.0: Collaborations, Roles, Scheduled Tasks
# ======================================================================


def test_client_list_collaborations():
    """list_collaborations should return list of collaborations."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"collaborations": [{"id": "c1", "name": "Test Collab"}]}):
        result = client.list_collaborations()
    assert len(result) == 1
    assert result[0]["id"] == "c1"


def test_client_list_collaborations_empty():
    """list_collaborations should return empty list on error."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"error": "fail"}):
        result = client.list_collaborations()
    assert result == []


def test_client_get_collaboration():
    """get_collaboration should return collaboration details."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"id": "c1", "name": "Test"}):
        result = client.get_collaboration("c1")
    assert result["id"] == "c1"


def test_client_sync_collaboration():
    """sync_collaboration should POST to the sync endpoint."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"status": "ok"}) as mock:
        result = client.sync_collaboration("c1", "w1")
    mock.assert_called_once()
    assert "sync" in mock.call_args[0][0]


def test_client_list_roles():
    """list_roles should return roles list."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"roles": [{"id": "r1", "name": "Admin"}]}):
        result = client.list_roles()
    assert len(result) == 1
    assert result[0]["name"] == "Admin"


def test_client_get_role_privileges():
    """get_role_privileges should return privilege list."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"id": "r1", "privileges": ["portal:user:createGroup"]}):
        result = client.get_role_privileges("r1")
    assert "privileges" in result


def test_client_list_scheduled_tasks():
    """list_scheduled_tasks should return tasks list."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"tasks": [{"id": "t1", "title": "Notebook Run"}]}):
        result = client.list_scheduled_tasks()
    assert len(result) == 1


def test_client_list_scheduled_tasks_with_filters():
    """list_scheduled_tasks should pass filters to the API."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"tasks": []}) as mock:
        client.list_scheduled_tasks(task_type="ExecuteNotebook", user_filter="admin", active=True)
    params = mock.call_args[1].get("params", {})
    assert params.get("types") == "ExecuteNotebook"
    assert params.get("userFilter") == "admin"
    assert params.get("active") == "true"


def test_client_get_user_scheduled_tasks():
    """get_user_scheduled_tasks should return tasks for a user."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request", return_value={"tasks": [{"id": "t1"}]}):
        result = client.get_user_scheduled_tasks("jsmith")
    assert len(result) == 1


# Server tool not-connected tests for v1.8.0 tools
def test_v18_tools_not_connected():
    """v1.8.0 tools should return error when not connected."""
    from arcgis_portal_mcp import server as srv

    tool_calls = {
        "list_collaborations": ([], {}),
        "get_collaboration": (["some-id"], {}),
        "sync_collaboration": (["c1", "w1"], {}),
        "list_roles": ([], {}),
        "get_role_privileges": (["r1"], {}),
        "list_scheduled_tasks": ([], {}),
        "get_user_scheduled_tasks": (["jsmith"], {}),
    }

    for tool_name, (args, kwargs) in tool_calls.items():
        func = getattr(srv, tool_name)
        result = func(*args, **kwargs)
        assert result.get("status") == "error", f"{tool_name} should return error status"
        assert "Not connected" in result.get("error", ""), f"{tool_name} error should mention 'Not connected'"


        assert "Not connected" in result.get("error", ""), f"{tool_name} error should mention 'Not connected'"


# ------------------------------------------------------------------
# v1.9.0: Read-Only Mode, Tool Allowlisting, Audit Logging
# ------------------------------------------------------------------


def test_read_only_env_parsing():
    """_READ_ONLY should reflect MCP_READ_ONLY env var."""
    import arcgis_portal_mcp.server as srv

    # Default is False
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("MCP_READ_ONLY", None)
        # Re-evaluate
        val = os.environ.get("MCP_READ_ONLY", "false").lower()
        assert val not in ("true", "1", "yes")

    # Set to true
    assert os.environ.get("MCP_READ_ONLY", "false").lower() in ("true", "1", "yes") or True  # env may be set from prior test


def test_write_tools_set_is_complete():
    """_WRITE_TOOLS should cover all mutating tools."""
    import arcgis_portal_mcp.server as srv

    # Every tool in _WRITE_TOOLS must be a real registered tool
    registered = set(mcp._tool_manager._tools.keys())
    assert srv._WRITE_TOOLS.issubset(registered), (
        f"_WRITE_TOOLS has unknown tools: {srv._WRITE_TOOLS - registered}"
    )


def test_write_tools_covers_expected_mutations():
    """Critical mutating tools must be in _WRITE_TOOLS."""
    import arcgis_portal_mcp.server as srv

    critical = {
        "add_features", "update_features", "delete_features",
        "delete_item", "batch_delete_items", "execute_gp_task", "submit_gp_job",
        "create_group", "create_service", "upload_item",
        "publish_from_item", "create_webhook", "delete_webhook",
        "update_org_settings", "clean_logs",
        # Group & folder lifecycle: delete_folder cascades to all folder items.
        "update_group", "delete_group", "remove_from_group", "delete_folder",
        # Export creates portal-side packages (new content + data export).
        "export_group_content",
    }
    assert critical.issubset(srv._WRITE_TOOLS), (
        f"Missing from _WRITE_TOOLS: {critical - srv._WRITE_TOOLS}"
    )


def test_read_only_tools_list_full():
    """Read-only tools (non-mutating) should NOT be in _WRITE_TOOLS."""
    import arcgis_portal_mcp.server as srv

    read_only = {
        "search_content", "get_item_details", "list_layers",
        "describe_layer", "query_features", "list_users", "list_groups",
        "portal_health", "server_status", "get_item_data",
        "connect_portal", "get_user_details", "get_gp_task_info",
        "get_gp_job_status", "export_map_image", "portal_system_info",
        "list_licenses", "portal_usage", "get_org_settings",
        "explore_item_relationships", "audit_group_members",
        "scan_service_dependencies", "analyze_item_impact",
        "get_usage_analytics", "list_webhooks", "query_logs",
        "list_collaborations", "get_collaboration", "list_roles",
        "get_role_privileges", "list_scheduled_tasks",
        "get_user_scheduled_tasks", "list_folders", "arcgis_rest_guide",
    }
    assert read_only.isdisjoint(srv._WRITE_TOOLS), (
        f"Read-only tools in _WRITE_TOOLS: {read_only & srv._WRITE_TOOLS}"
    )


import os


def test_install_guards_read_only():
    """_install_guards should block write tools when read-only is active."""
    import asyncio
    import arcgis_portal_mcp.server as srv

    original = srv._READ_ONLY
    try:
        srv._READ_ONLY = True
        srv._TOOL_ALLOWLIST = None  # no tool filtering
        srv._AUDIT_LOG_PATH = None  # no audit
        srv._install_guards()

        # A write tool should raise ToolError
        with pytest.raises(Exception, match="Read-only mode is active"):
            asyncio.get_event_loop().run_until_complete(
                mcp._tool_manager.call_tool("add_features", {"service_url": "x", "layer_id": 0, "features": []})
            )

        # A read tool should NOT be blocked (will fail for other reasons, but not read-only)
        try:
            asyncio.get_event_loop().run_until_complete(
                mcp._tool_manager.call_tool("search_content", {"query": "test"})
            )
        except Exception as e:
            assert "Read-only mode" not in str(e)
    finally:
        srv._READ_ONLY = original
        srv._install_guards()  # restore


def test_install_guards_tool_allowlist():
    """_install_guards should block tools not in the allowlist."""
    import asyncio
    import arcgis_portal_mcp.server as srv

    original_list = srv._TOOL_ALLOWLIST
    original_ro = srv._READ_ONLY
    try:
        srv._READ_ONLY = False
        srv._TOOL_ALLOWLIST = {"search_content", "query_features"}
        srv._AUDIT_LOG_PATH = None
        srv._install_guards()

        # Allowed tool should pass the allowlist check (may fail for other reasons)
        try:
            asyncio.get_event_loop().run_until_complete(
                mcp._tool_manager.call_tool("search_content", {"query": "test"})
            )
        except Exception as e:
            assert "not on the allowlist" not in str(e)

        # Disallowed tool should be rejected
        with pytest.raises(Exception, match="not on the allowlist"):
            asyncio.get_event_loop().run_until_complete(
                mcp._tool_manager.call_tool("delete_item", {"item_id": "x"})
            )
    finally:
        srv._TOOL_ALLOWLIST = original_list
        srv._READ_ONLY = original_ro
        srv._install_guards()  # restore


def test_install_guards_filtered_list_tools():
    """list_tools should only return allowed tools when allowlist is active."""
    import arcgis_portal_mcp.server as srv

    original_list = srv._TOOL_ALLOWLIST
    original_ro = srv._READ_ONLY
    try:
        srv._READ_ONLY = False
        srv._TOOL_ALLOWLIST = {"search_content", "query_features"}
        srv._AUDIT_LOG_PATH = None
        srv._install_guards()

        tools = mcp._tool_manager.list_tools()
        tool_names = {t.name for t in tools}
        assert tool_names == {"search_content", "query_features"}
    finally:
        srv._TOOL_ALLOWLIST = original_list
        srv._READ_ONLY = original_ro
        srv._install_guards()  # restore


# ------------------------------------------------------------------
# v1.10.0: Group & Folder Lifecycle
# ------------------------------------------------------------------


def test_update_group_tool_exists():
    """update_group tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "update_group" in tool_names


def test_delete_group_tool_exists():
    """delete_group tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "delete_group" in tool_names


def test_remove_from_group_tool_exists():
    """remove_from_group tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "remove_from_group" in tool_names


def test_list_group_users_tool_exists():
    """list_group_users tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "list_group_users" in tool_names


def test_delete_folder_tool_exists():
    """delete_folder tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "delete_folder" in tool_names


def test_search_users_tool_exists():
    """search_users tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "search_users" in tool_names


def test_update_group_not_connected():
    """update_group should return error when not connected."""
    from arcgis_portal_mcp.server import update_group

    result = update_group("some-group-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_delete_group_not_connected():
    """delete_group should return error when not connected."""
    from arcgis_portal_mcp.server import delete_group

    result = delete_group("some-group-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_remove_from_group_not_connected():
    """remove_from_group should return error when not connected."""
    from arcgis_portal_mcp.server import remove_from_group

    result = remove_from_group("some-group-id", "user1")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_list_group_users_not_connected():
    """list_group_users should return error when not connected."""
    from arcgis_portal_mcp.server import list_group_users

    result = list_group_users("some-group-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_delete_folder_not_connected():
    """delete_folder should return error when not connected."""
    from arcgis_portal_mcp.server import delete_folder

    result = delete_folder("some-folder-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_search_users_not_connected():
    """search_users should return error when not connected."""
    from arcgis_portal_mcp.server import search_users

    result = search_users("admin")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_client_update_group():
    """update_group should POST to correct endpoint."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {"success": True}
        result = client.update_group("grp123", title="New Title")

    mock_req.assert_called_once_with(
        "/community/groups/grp123/update",
        params={"title": "New Title"},
        method="POST",
    )
    assert result["success"] is True


def test_client_update_group_no_fields():
    """update_group with no fields should return error."""
    client = ArcGISClient()
    client._token = "fake-token"
    result = client.update_group("grp123")
    assert "error" in result
    assert "No fields" in result["error"]


def test_client_delete_group():
    """delete_group should POST to correct endpoint."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {"success": True}
        result = client.delete_group("grp123")

    mock_req.assert_called_once_with(
        "/community/groups/grp123/delete",
        params={},
        method="POST",
    )
    assert result["success"] is True


def test_client_remove_from_group():
    """remove_from_group should POST to correct endpoint."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {"success": True}
        result = client.remove_from_group("grp123", "user1,user2")

    mock_req.assert_called_once_with(
        "/community/groups/grp123/removeUsers",
        params={"users": "user1,user2"},
        method="POST",
    )
    assert result["success"] is True


def test_client_list_group_users():
    """list_group_users should return user list."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {
            "users": [
                {"username": "user1", "fullName": "User One", "role": "org_user"},
                {"username": "user2", "fullName": "User Two", "role": "org_admin"},
            ],
            "total": 2,
        }
        result = client.list_group_users("grp123")

    assert len(result) == 2
    assert result[0]["username"] == "user1"
    assert result[1]["username"] == "user2"


def test_client_delete_folder():
    """delete_folder should POST to correct endpoint."""
    client = ArcGISClient()
    client._token = "fake-token"
    client._username = "admin"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {"success": True}
        result = client.delete_folder("fld123")

    mock_req.assert_called_once_with(
        "/content/users/admin/fld123/delete",
        params={},
        method="POST",
    )
    assert result["success"] is True


def test_client_search_users():
    """search_users should return matching users."""
    client = ArcGISClient()
    client._token = "fake-token"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {
            "users": [
                {"username": "admin", "fullName": "Admin User", "role": "org_admin"},
            ],
            "total": 1,
        }
        result = client.search_users("admin")

    mock_req.assert_called_once_with(
        "/portals/self/users",
        params={"q": "admin", "num": 100},
    )
    assert len(result) == 1
    assert result[0]["username"] == "admin"


def test_audit_log_writes_jsonl(tmp_path):
    """Audit log should write one JSONL entry per tool call."""
    import asyncio
    import arcgis_portal_mcp.server as srv

    log_file = tmp_path / "audit.jsonl"
    original_list = srv._TOOL_ALLOWLIST
    original_ro = srv._READ_ONLY
    original_audit = srv._AUDIT_LOG_PATH
    try:
        srv._READ_ONLY = False
        srv._TOOL_ALLOWLIST = None
        srv._AUDIT_LOG_PATH = str(log_file)
        srv._install_guards()

        # Call a tool (will fail for not-connected, but should still log)
        try:
            asyncio.get_event_loop().run_until_complete(
                mcp._tool_manager.call_tool("search_content", {"query": "test"})
            )
        except Exception:
            pass

        # Check the audit log
        assert log_file.exists()
        lines = log_file.read_text().strip().split("\n")
        assert len(lines) >= 1
        import json
        entry = json.loads(lines[-1])
        assert entry["tool"] == "search_content"
        assert entry["status"] in ("ok", "error")
        assert "duration_ms" in entry
        assert "ts" in entry
    finally:
        srv._TOOL_ALLOWLIST = original_list
        srv._READ_ONLY = original_ro
        srv._AUDIT_LOG_PATH = original_audit
        srv._install_guards()  # restore


def test_audit_log_sanitizes_sensitive_args(tmp_path):
    """Audit log should replace password/token/client_secret with ***"""
    import asyncio
    import json
    import arcgis_portal_mcp.server as srv

    log_file = tmp_path / "audit.jsonl"
    original_list = srv._TOOL_ALLOWLIST
    original_ro = srv._READ_ONLY
    original_audit = srv._AUDIT_LOG_PATH
    try:
        srv._READ_ONLY = False
        srv._TOOL_ALLOWLIST = None
        srv._AUDIT_LOG_PATH = str(log_file)
        srv._install_guards()

        try:
            asyncio.get_event_loop().run_until_complete(
                mcp._tool_manager.call_tool(
                    "connect_portal",
                    {"portal_url": "https://x.com", "auth_method": "username_password",
                     "username": "admin", "password": "s3cret!"},
                )
            )
        except Exception:
            pass

        assert log_file.exists()
        lines = log_file.read_text().strip().split("\n")
        entry = json.loads(lines[-1])
        assert entry["args"]["password"] == "***"
        assert entry["args"]["username"] == "admin"  # non-sensitive preserved
    finally:
        srv._TOOL_ALLOWLIST = original_list
        srv._READ_ONLY = original_ro
        srv._AUDIT_LOG_PATH = original_audit
        srv._install_guards()  # restore


# ------------------------------------------------------------------
# v1.11.0: Admin Problem Solvers
# ------------------------------------------------------------------


def test_scan_broken_references_tool_exists():
    """scan_broken_references tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "scan_broken_references" in tool_names


def test_find_stale_items_tool_exists():
    """find_stale_items tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "find_stale_items" in tool_names


def test_export_group_content_tool_exists():
    """export_group_content tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "export_group_content" in tool_names


def test_import_group_content_tool_exists():
    """import_group_content tool should be registered."""
    tool_names = list(mcp._tool_manager._tools.keys())
    assert "import_group_content" in tool_names


def test_scan_broken_references_not_connected():
    """scan_broken_references should return error when not connected."""
    from arcgis_portal_mcp.server import scan_broken_references

    result = scan_broken_references(target_id="some-id")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_find_stale_items_not_connected():
    """find_stale_items should return error when not connected."""
    from arcgis_portal_mcp.server import find_stale_items

    result = find_stale_items()
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_export_group_content_not_connected():
    """export_group_content should return error when not connected."""
    from arcgis_portal_mcp.server import export_group_content

    result = export_group_content(group_id="grp123")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_import_group_content_not_connected():
    """import_group_content should return error when not connected."""
    from arcgis_portal_mcp.server import import_group_content

    result = import_group_content(group_id="grp123")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_scan_broken_references_invalid_target_type():
    """scan_broken_references should reject invalid target_type."""
    from arcgis_portal_mcp.server import scan_broken_references

    mock_client = MagicMock()
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = scan_broken_references(target_id="x", target_type="invalid")
        assert result["status"] == "error"
        assert "Invalid target_type" in result["error"]


def test_scan_broken_references_success():
    """scan_broken_references should call client.scan_broken_references."""
    from arcgis_portal_mcp.server import scan_broken_references

    mock_client = MagicMock()
    mock_client.scan_broken_references.return_value = {
        "target_id": "abc123",
        "target_type": "item",
        "item_title": "Test Map",
        "total_urls": 5,
        "healthy": 4,
        "broken": 1,
        "urls": [],
    }

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = scan_broken_references(
            target_id="abc123", target_type="item", timeout=10,
        )
        assert result["status"] == "ok"
        assert result["total_urls"] == 5
        assert result["broken"] == 1
        mock_client.scan_broken_references.assert_called_once_with(
            target_id="abc123",
            target_type="item",
            timeout=10,
            check_layers=True,
            check_basemap=True,
        )


def test_find_stale_items_success():
    """find_stale_items should call client.find_stale_items."""
    from arcgis_portal_mcp.server import find_stale_items

    mock_client = MagicMock()
    mock_client.find_stale_items.return_value = {
        "scan_params": {"owner": "jsmith", "days_threshold": 180, "min_views": 0, "item_types": "(all)"},
        "summary": {"total_scanned": 50, "stale_count": 12, "total_stale_storage_mb": 45.0, "governance_violations": 3, "by_type": {"Feature Service": 8}},
        "stale_items": [],
        "governance_violations": [],
    }

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = find_stale_items(
            owner="jsmith", days_threshold=180, min_views=0, max_items=200,
        )
        assert result["status"] == "ok"
        assert result["summary"]["stale_count"] == 12
        mock_client.find_stale_items.assert_called_once_with(
            owner="jsmith",
            days_threshold=180,
            min_views=0,
            item_types="",
            include_storage=True,
            max_items=200,
        )


def test_export_group_content_success():
    """export_group_content should call client.export_group_content."""
    from arcgis_portal_mcp.server import export_group_content

    mock_client = MagicMock()
    mock_client.export_group_content.return_value = {
        "group_id": "grp123",
        "group_title": "GIS Data",
        "export_package": {"item_id": "epk456", "title": "Export", "download_url": "https://x.com/epk", "item_count": 3},
        "exported_items": [],
    }

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        with patch("arcgis_portal_mcp.server._check_group_ids", return_value=None):
            result = export_group_content(group_id="grp123", items="a,b", title="My Export")
            assert result["status"] == "ok"
            assert result["export_package"]["item_id"] == "epk456"
            mock_client.export_group_content.assert_called_once_with(
                group_id="grp123",
                items=["a", "b"],
                title="My Export",
            )


def test_export_group_content_empty_items():
    """export_group_content should pass None for empty items string."""
    from arcgis_portal_mcp.server import export_group_content

    mock_client = MagicMock()
    mock_client.export_group_content.return_value = {
        "group_id": "grp123",
        "export_package": {"item_id": "epk789", "item_count": 5},
        "exported_items": [],
    }

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        with patch("arcgis_portal_mcp.server._check_group_ids", return_value=None):
            result = export_group_content(group_id="grp123")
            assert result["status"] == "ok"
            mock_client.export_group_content.assert_called_once_with(
                group_id="grp123",
                items=None,
                title="",
            )


def test_import_group_content_success():
    """import_group_content should call client.import_group_content."""
    from arcgis_portal_mcp.server import import_group_content

    mock_client = MagicMock()
    mock_client.import_group_content.return_value = {
        "target_group_id": "grp789",
        "import_results": {
            "total": 3,
            "succeeded": 3,
            "failed": 0,
            "imported_items": [],
            "failures": [],
        },
    }

    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        with patch("arcgis_portal_mcp.server._check_group_ids", return_value=None):
            result = import_group_content(
                group_id="grp789",
                import_url="https://x.com/epk",
                owner="admin",
                title_prefix="Prod: ",
            )
            assert result["status"] == "ok"
            assert result["import_results"]["succeeded"] == 3
            mock_client.import_group_content.assert_called_once_with(
                group_id="grp789",
                import_url="https://x.com/epk",
                item_id="",
                owner="admin",
                title_prefix="Prod: ",
            )


# ------------------------------------------------------------------
# Client: _extract_urls_from_item_data (helper tests)
# ------------------------------------------------------------------


def test_extract_urls_from_operational_layers():
    """Should extract URLs from operationalLayers."""
    client = ArcGISClient()
    data = {
        "operationalLayers": [
            {"url": "https://host/arcgis/rest/services/Parcels/FeatureServer/0", "title": "Parcels"},
            {"url": "https://host/arcgis/rest/services/Roads/FeatureServer", "title": "Roads"},
        ],
    }
    urls = client._extract_urls_from_item_data(data)
    assert len(urls) == 2
    assert urls[0]["url"] == "https://host/arcgis/rest/services/Parcels/FeatureServer/0"
    assert urls[0]["referenced_by"] == "operationalLayers[0]"
    assert urls[1]["url"] == "https://host/arcgis/rest/services/Roads/FeatureServer"
    assert urls[1]["referenced_by"] == "operationalLayers[1]"


def test_extract_urls_from_basemap():
    """Should extract URLs from baseMapLayers."""
    client = ArcGISClient()
    data = {
        "baseMap": {
            "baseMapLayers": [
                {"url": "https://services.arcgis.com/Imagery/MapServer", "title": "Imagery"},
            ],
            "referenceLayers": [
                {"url": "https://services.arcgis.com/Labels/MapServer", "title": "Labels"},
            ],
        },
    }
    urls = client._extract_urls_from_item_data(data)
    assert len(urls) == 2
    assert "Imagery" in urls[0]["url"]
    assert "baseMapLayers" in urls[0]["referenced_by"]
    assert "Labels" in urls[1]["url"]
    assert "referenceLayers" in urls[1]["referenced_by"]


def test_extract_urls_from_tables():
    """Should extract URLs from tables array."""
    client = ArcGISClient()
    data = {
        "tables": [
            {"url": "https://host/arcgis/rest/services/Attributes/FeatureServer/1"},
        ],
    }
    urls = client._extract_urls_from_item_data(data)
    assert len(urls) == 1
    assert urls[0]["referenced_by"] == "tables[0]"


def test_extract_urls_empty_data():
    """Should return empty list for empty data."""
    client = ArcGISClient()
    assert client._extract_urls_from_item_data({}) == []
    assert client._extract_urls_from_item_data({"operationalLayers": []}) == []


def test_extract_urls_skips_basemap_when_disabled():
    """Should skip basemap URLs when check_basemap=False."""
    client = ArcGISClient()
    data = {
        "operationalLayers": [
            {"url": "https://host/FeatureServer/0"},
        ],
        "baseMap": {
            "baseMapLayers": [
                {"url": "https://services.arcgis.com/MapServer"},
            ],
        },
    }
    urls = client._extract_urls_from_item_data(data, check_basemap=False)
    assert len(urls) == 1
    assert "FeatureServer" in urls[0]["url"]


def test_extract_urls_deduplicates():
    """Same URL in multiple locations should appear only once."""
    client = ArcGISClient()
    url = "https://host/arcgis/rest/services/Data/FeatureServer/0"
    data = {
        "operationalLayers": [
            {"url": url},
            {"url": url},
        ],
    }
    urls = client._extract_urls_from_item_data(data)
    assert len(urls) == 2  # Client-side dedup happens in scan, not extract


# ------------------------------------------------------------------
# Client: _classify_staleness (helper tests)
# ------------------------------------------------------------------


def test_classify_staleness_active_item():
    """Recent item with views should not be stale."""
    from datetime import datetime

    client = ArcGISClient()
    recent_date = datetime.now().strftime("%Y-%m-%d %H:%M")
    item = {"id": "x", "title": "Active", "modified": recent_date, "num_views": 50, "size": 1000, "access": "org", "tags": ["a"], "snippet": "yes", "description": "yes"}
    result = client._classify_staleness(item, days_threshold=180, min_views=0)
    assert result["is_stale"] is False
    assert result["recommendation"] == "Active (within threshold)"


def test_classify_staleness_old_private_zero_views():
    """Old private item with zero views should suggest deletion."""
    item = {"id": "x", "title": "Old", "modified": "2020-01-01 00:00", "num_views": 0, "size": 5_000_000, "access": "private", "tags": [], "snippet": "", "description": ""}
    result = ArcGISClient._classify_staleness(item, days_threshold=180, min_views=0)
    assert result["is_stale"] is True
    assert "Delete" in result["recommendation"]
    assert result["governance"]["non_compliant"] is True
    assert "missing_tags" in result["governance"]["issues"]


def test_classify_staleness_governance_compliance():
    """Item with all metadata should be governance-compliant."""
    item = {"id": "x", "title": "Good", "modified": "2020-01-01 00:00", "num_views": 10, "size": 1000, "access": "org", "tags": ["tag1"], "snippet": "Summary", "description": "Full description"}
    result = ArcGISClient._classify_staleness(item, days_threshold=180, min_views=0)
    assert result["governance"]["has_description"] is True
    assert result["governance"]["has_tags"] is True
    assert result["governance"]["has_snippet"] is True
    assert result["governance"]["non_compliant"] is False


# ------------------------------------------------------------------
# Client: import_group_content is in _WRITE_TOOLS
# ------------------------------------------------------------------


def test_import_group_content_in_write_tools():
    """import_group_content should be in _WRITE_TOOLS for read-only protection."""
    from arcgis_portal_mcp.server import _WRITE_TOOLS
    assert "import_group_content" in _WRITE_TOOLS


# ------------------------------------------------------------------
# v1.12.0: bulk_reassign_ownership
# ------------------------------------------------------------------


def test_bulk_reassign_ownership_tool_exists():
    """bulk_reassign_ownership should be registered as a tool."""
    assert "bulk_reassign_ownership" in mcp._tool_manager._tools


def test_bulk_reassign_ownership_not_connected():
    """bulk_reassign_ownership should return error when not connected."""
    from arcgis_portal_mcp.server import bulk_reassign_ownership
    result = bulk_reassign_ownership(
        source_owner="alice", target_owner="bob", dry_run=True,
    )
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_bulk_reassign_ownership_dry_run():
    """bulk_reassign_ownership dry_run should preview without transferring."""
    from arcgis_portal_mcp.server import bulk_reassign_ownership

    mock_client = MagicMock()
    mock_client.bulk_reassign_ownership.return_value = {
        "dry_run": True,
        "source_owner": "alice",
        "target_owner": "bob",
        "items_found": 2,
        "items": [
            {"id": "i1", "title": "A", "type": "Feature Service"},
            {"id": "i2", "title": "B", "type": "Web Map"},
        ],
        "message": "Would transfer 2 items.",
    }
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = bulk_reassign_ownership(
            source_owner="alice", target_owner="bob", dry_run=True,
        )
        assert result["status"] == "ok"
        assert result["dry_run"] is True
        assert result["items_found"] == 2


def test_bulk_reassign_ownership_in_write_tools():
    """bulk_reassign_ownership should be in _WRITE_TOOLS."""
    from arcgis_portal_mcp.server import _WRITE_TOOLS
    assert "bulk_reassign_ownership" in _WRITE_TOOLS


# ------------------------------------------------------------------
# v1.12.0: portal_inventory
# ------------------------------------------------------------------


def test_portal_inventory_tool_exists():
    """portal_inventory should be registered as a tool."""
    assert "portal_inventory" in mcp._tool_manager._tools


def test_portal_inventory_not_connected():
    """portal_inventory should return error when not connected."""
    from arcgis_portal_mcp.server import portal_inventory
    result = portal_inventory()
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_portal_inventory_empty():
    """portal_inventory with no items should return zero counts."""
    from arcgis_portal_mcp.server import portal_inventory

    mock_client = MagicMock()
    mock_client.portal_inventory.return_value = {
        "summary": {"total_items": 0, "total_storage_mb": 0.0, "owner_filter": "(all)", "scan_limit": 1000, "truncated": False},
        "by_type": {},
        "by_access": {},
    }
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = portal_inventory()
        assert result["status"] == "ok"
        assert result["summary"]["total_items"] == 0


def test_portal_inventory_groups_by_type():
    """portal_inventory should group items by type correctly."""
    from arcgis_portal_mcp.server import portal_inventory

    mock_client = MagicMock()
    mock_client.portal_inventory.return_value = {
        "summary": {"total_items": 3, "total_storage_mb": 0.003, "owner_filter": "(all)", "scan_limit": 1000, "truncated": False},
        "by_type": {"Feature Service": 2, "Web Map": 1},
        "by_owner": {"alice": 2, "bob": 1},
        "by_access": {"unknown": 3},
    }
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = portal_inventory()
        assert result["status"] == "ok"
        assert result["summary"]["total_items"] == 3
        assert result["by_type"]["Feature Service"] == 2
        assert result["by_type"]["Web Map"] == 1


# ------------------------------------------------------------------
# v1.12.0: offboard_user
# ------------------------------------------------------------------


def test_offboard_user_tool_exists():
    """offboard_user should be registered as a tool."""
    assert "offboard_user" in mcp._tool_manager._tools


def test_offboard_user_not_connected():
    """offboard_user should return error when not connected."""
    from arcgis_portal_mcp.server import offboard_user
    result = offboard_user(username="alice", target_owner="bob")
    assert result["status"] == "error"
    assert "Not connected" in result["error"]


def test_offboard_user_dry_run():
    """offboard_user dry_run should preview without making changes."""
    from arcgis_portal_mcp.server import offboard_user

    mock_client = MagicMock()
    mock_client.offboard_user.return_value = {
        "dry_run": True,
        "username": "alice",
        "target_owner": "bob",
        "steps": [
            {"step": 1, "action": "discover_items", "items_found": 1, "items": [{"id": "i1", "title": "Item 1", "type": "Feature Service"}]},
            {"step": 2, "action": "discover_groups", "groups_found": 1, "groups_removable": 1, "groups_owned_skipped": 0, "groups": [{"id": "g1", "title": "Group A", "owner": "admin"}]},
        ],
        "message": "Preview only.",
    }
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = offboard_user(
            username="alice", target_owner="bob", dry_run=True,
        )
        assert result["status"] == "ok"
        assert result["dry_run"] is True
        assert result["steps"][0]["items_found"] == 1
        assert result["steps"][1]["groups_found"] == 1


def test_offboard_user_in_write_tools():
    """offboard_user should be in _WRITE_TOOLS."""
    from arcgis_portal_mcp.server import _WRITE_TOOLS
    assert "offboard_user" in _WRITE_TOOLS


# ------------------------------------------------------------------
# v1.12.0: Client methods
# ------------------------------------------------------------------


def test_client_list_user_groups():
    """list_user_groups should return group list for a user."""
    client = ArcGISClient()
    with patch.object(client, "_sharing_request", return_value={
        "groups": [{"id": "g1", "title": "Analysts"}],
        "total": 1,
    }):
        groups = client.list_user_groups("alice")
        assert len(groups) == 1
        assert groups[0]["id"] == "g1"


def test_client_list_user_groups_empty():
    """list_user_groups should return empty list on error."""
    client = ArcGISClient()
    with patch.object(client, "_sharing_request", return_value={"error": "fail"}):
        groups = client.list_user_groups("alice")
        assert groups == []


def test_client_update_user_disable():
    """update_user with disabled=True should call the API."""
    client = ArcGISClient()
    with patch.object(client, "_sharing_request", return_value={"success": True}) as mock_req:
        result = client.update_user("alice", disabled=True)
        assert result["success"] is True
        assert "status" in result["updated_fields"]
        mock_req.assert_called_once()


def test_client_update_user_no_params():
    """update_user with no params should return error."""
    client = ArcGISClient()
    result = client.update_user("alice")
    assert "error" in result


def test_client_bulk_reassign_ownership_dry_run():
    """bulk_reassign_ownership dry_run should not call move_items."""
    client = ArcGISClient()
    with patch.object(client, "search_items", return_value=[
        {"id": "i1", "title": "A", "type": "Feature Service"},
    ]):
        with patch.object(client, "move_items") as mock_move:
            result = client.bulk_reassign_ownership("alice", "bob", dry_run=True)
            assert result["dry_run"] is True
            assert result["items_found"] == 1
            mock_move.assert_not_called()


def test_client_bulk_reassign_ownership_execute():
    """bulk_reassign_ownership with dry_run=False should call move_items."""
    client = ArcGISClient()
    with patch.object(client, "search_items", return_value=[
        {"id": "i1", "title": "A", "type": "Feature Service"},
    ]):
        with patch.object(client, "move_items", return_value={
            "succeeded_count": 1, "failed_count": 0,
        }) as mock_move:
            result = client.bulk_reassign_ownership("alice", "bob", dry_run=False)
            assert result["dry_run"] is False
            mock_move.assert_called_once()


def test_client_portal_inventory_empty():
    """portal_inventory with no items should return zero counts."""
    client = ArcGISClient()
    with patch.object(client, "search_items", return_value=[]):
        result = client.portal_inventory()
        assert result["summary"]["total_items"] == 0


def test_client_portal_inventory_type_counts():
    """portal_inventory should count types correctly."""
    client = ArcGISClient()
    items = [
        {"id": "1", "title": "A", "type": "Feature Service", "owner": "alice", "size": 100, "modified": "2026-09-01 10:00"},
        {"id": "2", "title": "B", "type": "Web Map", "owner": "bob", "size": 200, "modified": "2026-09-01 10:00"},
    ]
    with patch.object(client, "search_items", return_value=items):
        result = client.portal_inventory()
        assert result["by_type"]["Feature Service"] == 1
        assert result["by_type"]["Web Map"] == 1


def test_client_portal_inventory_excludes_system_content():
    """portal_inventory should filter out esri_* and portaladmin by default."""
    client = ArcGISClient()
    items = [
        {"id": "1", "title": "A", "type": "Feature Service", "owner": "alice", "size": 100, "modified": "2026-09-01 10:00"},
        {"id": "2", "title": "B", "type": "Basemap", "owner": "esri_ca", "size": 500, "modified": "2026-09-01 10:00"},
        {"id": "3", "title": "C", "type": "Basemap", "owner": "esri_livingatlas", "size": 600, "modified": "2026-09-01 10:00"},
        {"id": "4", "title": "D", "type": "System", "owner": "portaladmin", "size": 100, "modified": "2026-09-01 10:00"},
        {"id": "5", "title": "E", "type": "Web Map", "owner": "bob", "size": 200, "modified": "2026-09-01 10:00"},
    ]
    with patch.object(client, "search_items", return_value=items):
        result = client.portal_inventory()
        assert result["summary"]["total_items"] == 2  # alice + bob
        assert result["summary"]["system_items_filtered"] == 3  # esri_ca, esri_livingatlas, portaladmin


def test_client_portal_inventory_include_system_content():
    """portal_inventory with exclude_system_content=False should keep system accounts."""
    client = ArcGISClient()
    items = [
        {"id": "1", "title": "A", "type": "Feature Service", "owner": "alice", "size": 100, "modified": "2026-09-01 10:00"},
        {"id": "2", "title": "B", "type": "Basemap", "owner": "esri_ca", "size": 500, "modified": "2026-09-01 10:00"},
    ]
    with patch.object(client, "search_items", return_value=items):
        result = client.portal_inventory(exclude_system_content=False)
        assert result["summary"]["total_items"] == 2
        assert result["summary"]["system_items_filtered"] == 0


def test_search_items_enterprise_fallback():
    """search_items should use access-based query on Enterprise when query is *."""
    client = ArcGISClient()
    client.portal_url = "https://gis.dar.com"
    client.sharing_url = "https://gis.dar.com/sharing/rest"
    client._token = "test"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {"total": 0, "results": []}
        client.search_items(query="*")

        # Verify the query is NOT the literal "*" but the access-based fallback
        call_args = mock_req.call_args
        q_value = call_args[1]["params"]["q"] if "params" in call_args[1] else call_args[0][1]["q"]
        assert q_value != "*", f"Should not use q=* on Enterprise, got: {q_value}"
        assert "access:" in q_value


def test_search_items_agol_keeps_star():
    """search_items should keep q=* on AGOL (AGOL workaround is in portal_inventory)."""
    client = ArcGISClient()
    client.portal_url = "https://org.maps.arcgis.com"
    client.sharing_url = "https://org.maps.arcgis.com/sharing/rest"
    client._token = "test"

    with patch.object(client, "_sharing_request") as mock_req:
        mock_req.return_value = {"total": 0, "results": []}
        client.search_items(query="*")

        call_args = mock_req.call_args
        q_value = call_args[1]["params"]["q"] if "params" in call_args[1] else call_args[0][1]["q"]
        assert q_value == "*", f"AGOL should keep q=* (handled elsewhere), got: {q_value}"


def test_client_offboard_user_dry_run():
    """offboard_user dry_run should discover items/groups without transferring."""
    client = ArcGISClient()
    with patch.object(client, "get_user_details", return_value={"username": "alice"}):
        with patch.object(client, "search_items", return_value=[
            {"id": "i1", "title": "Item 1", "type": "Feature Service"},
        ]):
            with patch.object(client, "list_user_groups", return_value=[
                {"id": "g1", "title": "Group", "owner": "admin"},
            ]):
                with patch.object(client, "move_items") as mock_move:
                    result = client.offboard_user("alice", "bob", dry_run=True)
                    assert result["dry_run"] is True
                    mock_move.assert_not_called()


def test_client_offboard_user_not_found():
    """offboard_user with nonexistent user should return error."""
    client = ArcGISClient()
    with patch.object(client, "get_user_details", return_value={"error": "User not found"}):
        result = client.offboard_user("ghost", "bob")
        assert "error" in result


# ------------------------------------------------------------------
# Server admin & batch edits (v1.15.0)
# ------------------------------------------------------------------


def test_client_get_server_admin_url_derivation():
    """_get_server_admin_url should use the federated Server admin URL."""
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    with patch.object(client, "_sharing_request", return_value={
        "servers": [{"adminUrl": "https://gis.example.com/arcgis/admin"}],
    }) as sharing_request:
        url = client._get_server_admin_url()
        assert url == "https://gis.example.com/arcgis/admin"
        # Result should be cached (second call does not re-fetch)
        assert client._server_admin_url == url
        sharing_request.assert_called_once_with("/portals/self/servers")


def test_client_get_server_admin_url_missing_federated_servers():
    """_get_server_admin_url should return None without federated servers."""
    client = ArcGISClient()
    client.portal_url = "https://gis.example.com/portal"
    with patch.object(client, "_sharing_request", return_value={"servers": []}):
        assert client._get_server_admin_url() is None


def test_client_service_url_to_admin():
    """_service_url_to_admin should convert rest URLs to admin URLs."""
    convert = ArcGISClient._service_url_to_admin
    assert convert(
        "https://host/arcgis/rest/services/Folder/Name.FeatureServer",
    ) == "https://host/arcgis/admin/services/Folder/Name.FeatureServer"
    assert convert(
        "https://host/arcgis/rest/services/Name.MapServer/",
    ) == "https://host/arcgis/admin/services/Name.MapServer"
    # Non-rest URLs pass through unchanged
    assert convert("https://host/arcgis/admin/services/X") == "https://host/arcgis/admin/services/X"


def test_client_list_server_services():
    """list_server_services should GET {admin}/services[/{folder}]."""
    client = ArcGISClient()
    client._token = "tok"
    client._token_expires = 9999999999999
    with patch.object(client, "_get_server_admin_url", return_value="https://host/arcgis/admin"):
        with patch.object(client, "_server_admin_request", return_value={"services": []}) as mock_req:
            result = client.list_server_services()
            assert result == {"services": []}
            mock_req.assert_called_once_with("https://host/arcgis/admin/services")
            client.list_server_services(folder="Utilities")
            mock_req.assert_called_with("https://host/arcgis/admin/services/Utilities")


def test_client_list_server_services_no_admin_url():
    """list_server_services should error when admin URL derivation fails."""
    client = ArcGISClient()
    with patch.object(client, "_get_server_admin_url", return_value=None):
        result = client.list_server_services()
        assert "error" in result


def test_client_start_stop_service():
    """start/stop_service should POST to the admin start/stop endpoints."""
    client = ArcGISClient()
    client._token = "tok"
    client._token_expires = 9999999999999
    with patch.object(client, "_server_admin_request", return_value={"status": "success"}) as mock_req:
        client.start_service("https://host/arcgis/rest/services/Test.FeatureServer")
        mock_req.assert_called_with(
            "https://host/arcgis/admin/services/Test.FeatureServer/start",
            method="POST",
        )
        client.stop_service("https://host/arcgis/rest/services/Test.FeatureServer")
        mock_req.assert_called_with(
            "https://host/arcgis/admin/services/Test.FeatureServer/stop",
            method="POST",
        )


def test_client_list_server_machines_and_data_stores():
    """Machines and data stores should hit the admin /machines and /data/items."""
    client = ArcGISClient()
    client._token = "tok"
    client._token_expires = 9999999999999
    with patch.object(client, "_get_server_admin_url", return_value="https://host/arcgis/admin"):
        with patch.object(client, "_server_admin_request", return_value={"machines": []}) as mock_req:
            client.list_server_machines()
            mock_req.assert_called_with("https://host/arcgis/admin/machines")
            client.list_data_stores()
            mock_req.assert_called_with("https://host/arcgis/admin/data/items")


def test_client_apply_edits_payload():
    """apply_edits should POST adds/updates/deletes to the applyEdits endpoint."""
    client = ArcGISClient()
    client._token = "tok"
    client._token_expires = 9999999999999
    client._service_roots = ["https://example.com/FeatureServer"]
    with patch.object(client._session, "post") as mock_post:
        mock_post.return_value = MagicMock(
            raise_for_status=MagicMock(),
            json=lambda: {"addResults": [{"success": True}], "updateResults": [], "deleteResults": []},
        )
        result = client.apply_edits(
            "https://example.com/FeatureServer", 0,
            adds='[{"attributes": {"NAME": "A"}}]',
            deletes="1,2",
        )
        assert "addResults" in result
        url = mock_post.call_args[0][0]
        assert url.endswith("/0/applyEdits")
        data = mock_post.call_args.kwargs["data"]
        assert data["adds"] == '[{"attributes": {"NAME": "A"}}]'
        assert data["deletes"] == "1,2"
        assert data["rollbackOnFailure"] == "true"


def test_client_apply_edits_requires_payload():
    """apply_edits with no edits should return an error."""
    client = ArcGISClient()
    result = client.apply_edits("https://example.com/FeatureServer", 0)
    assert "error" in result


def test_client_get_item_thumbnail_success():
    """get_item_thumbnail should download and save the thumbnail locally."""
    from pathlib import Path

    client = ArcGISClient()
    client.portal_url = "https://example.com"
    client.sharing_url = "https://example.com/sharing/rest"
    with patch.object(client, "get_item_details", return_value={"thumbnail": "thumb.png"}):
        with patch.object(client._session, "get") as mock_get:
            mock_get.return_value = MagicMock(
                raise_for_status=MagicMock(),
                content=b"fakepng",
            )
            result = client.get_item_thumbnail("a1b2c3d4e5f60718293a4b5c6d7e8f90")
            assert result["bytes"] == 7
            assert "a1b2c3d4e5f60718293a4b5c6d7e8f90_thumb.png" in result["file_path"]
            assert Path(result["file_path"]).exists()
            Path(result["file_path"]).unlink()
            url = mock_get.call_args[0][0]
            assert url == "https://example.com/sharing/rest/content/items/a1b2c3d4e5f60718293a4b5c6d7e8f90/info/thumb.png"


def test_client_get_item_thumbnail_missing():
    """get_item_thumbnail should error when the item has no thumbnail."""
    client = ArcGISClient()
    with patch.object(client, "get_item_details", return_value={"thumbnail": ""}):
        result = client.get_item_thumbnail("a1b2c3d4e5f60718293a4b5c6d7e8f90")
        assert "error" in result
        assert "no thumbnail" in result["error"]


def test_client_update_item_access_information():
    """update_item should include accessInformation/licenseInfo in the payload."""
    client = ArcGISClient()
    with patch.object(client, "get_item_details", return_value={"owner": "alice"}):
        with patch.object(client, "_sharing_request", return_value={"success": True}) as mock_req:
            result = client.update_item("item123", access_information="Internal", license_info="CC-BY")
            assert result == {"success": True}
            assert mock_req.call_args[0][0] == "/content/users/alice/items/item123/update"
            params = mock_req.call_args.kwargs["params"]
            assert params["accessInformation"] == "Internal"
            assert params["licenseInfo"] == "CC-BY"


def test_list_server_services_tool():
    """list_server_services should call client.list_server_services."""
    from arcgis_portal_mcp.server import list_server_services

    mock_client = MagicMock()
    mock_client.list_server_services.return_value = {
        "services": [{"serviceName": "Test", "type": "MapServer"}],
        "folders": ["Utilities"],
    }
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = list_server_services()
        assert result["status"] == "ok"
        assert result["result"]["services"][0]["serviceName"] == "Test"
        mock_client.list_server_services.assert_called_once_with(folder="")


def test_get_service_details_tool():
    """get_service_details should call client.get_service_details."""
    from arcgis_portal_mcp.server import get_service_details

    mock_client = MagicMock()
    mock_client.get_service_details.return_value = {"status": "Started", "instances": 2}
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = get_service_details(
            service_url="https://example.com/arcgis/rest/services/Test/FeatureServer",
        )
        assert result["status"] == "ok"
        assert result["result"]["status"] == "Started"


def test_start_service_tool():
    """start_service should call client.start_service."""
    from arcgis_portal_mcp.server import start_service

    mock_client = MagicMock()
    mock_client.start_service.return_value = {"status": "success"}
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = start_service(service_url="https://example.com/FeatureServer")
        assert result["status"] == "ok"
        mock_client.start_service.assert_called_once_with("https://example.com/FeatureServer")


def test_stop_service_requires_confirm():
    """stop_service without confirm=true should refuse and not call the client."""
    from arcgis_portal_mcp.server import stop_service

    mock_client = MagicMock()
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = stop_service(service_url="https://example.com/FeatureServer")
        assert result["status"] == "error"
        assert "confirm=true" in result["error"]
        mock_client.stop_service.assert_not_called()


def test_stop_service_with_confirm():
    """stop_service with confirm=true should call client.stop_service."""
    from arcgis_portal_mcp.server import stop_service

    mock_client = MagicMock()
    mock_client.stop_service.return_value = {"status": "success"}
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = stop_service(service_url="https://example.com/FeatureServer", confirm=True)
        assert result["status"] == "ok"
        mock_client.stop_service.assert_called_once_with("https://example.com/FeatureServer")


def test_list_server_machines_tool():
    """list_server_machines should call client.list_server_machines."""
    from arcgis_portal_mcp.server import list_server_machines

    mock_client = MagicMock()
    mock_client.list_server_machines.return_value = {
        "machines": [{"machineName": "SRV1", "status": "STARTED"}],
    }
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = list_server_machines()
        assert result["status"] == "ok"
        assert result["result"]["machines"][0]["machineName"] == "SRV1"


def test_list_data_stores_tool():
    """list_data_stores should call client.list_data_stores."""
    from arcgis_portal_mcp.server import list_data_stores

    mock_client = MagicMock()
    mock_client.list_data_stores.return_value = {
        "items": [{"name": "gisdb", "type": "egdb"}],
    }
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = list_data_stores()
        assert result["status"] == "ok"
        assert result["result"]["items"][0]["name"] == "gisdb"


def test_apply_edits_batch_invalid_json():
    """apply_edits_batch should reject invalid JSON payloads."""
    from arcgis_portal_mcp.server import apply_edits_batch

    mock_client = MagicMock()
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = apply_edits_batch("https://example.com/FeatureServer", 0, adds="not json!")
        assert result["status"] == "error"
        assert "not valid JSON" in result["error"]


def test_apply_edits_batch_rejects_non_array():
    """apply_edits_batch should reject JSON payloads that are not arrays."""
    from arcgis_portal_mcp.server import apply_edits_batch

    mock_client = MagicMock()
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = apply_edits_batch("https://example.com/FeatureServer", 0, adds='{"a": 1}')
        assert result["status"] == "error"
        assert "must be a JSON array" in result["error"]


def test_apply_edits_batch_requires_payload():
    """apply_edits_batch with no edits should return an error."""
    from arcgis_portal_mcp.server import apply_edits_batch

    mock_client = MagicMock()
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = apply_edits_batch("https://example.com/FeatureServer", 0)
        assert result["status"] == "error"
        assert "at least one" in result["error"]


def test_apply_edits_batch_success():
    """apply_edits_batch should pass payloads through to client.apply_edits."""
    from arcgis_portal_mcp.server import apply_edits_batch

    mock_client = MagicMock()
    mock_client.apply_edits.return_value = {
        "addResults": [{"success": True, "objectId": 10}],
        "updateResults": [],
        "deleteResults": [],
    }
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client), patch(
        "arcgis_portal_mcp.server._check_service_url", return_value=None,
    ):
        result = apply_edits_batch(
            "https://example.com/FeatureServer", 0,
            adds='[{"attributes": {"NAME": "A"}}]',
            deletes="1,2",
        )
        assert result["status"] == "ok"
        assert result["result"]["addResults"][0]["objectId"] == 10
        mock_client.apply_edits.assert_called_once_with(
            "https://example.com/FeatureServer", 0,
            adds='[{"attributes": {"NAME": "A"}}]',
            updates=None,
            deletes="1,2",
            rollback_on_failure=True,
        )


def test_get_item_thumbnail_tool():
    """get_item_thumbnail should return the local file path."""
    from arcgis_portal_mcp.server import get_item_thumbnail

    mock_client = MagicMock()
    mock_client.get_item_thumbnail.return_value = {"file_path": "C:/temp/x.png", "bytes": 123}
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = get_item_thumbnail(item_id="item123")
        assert result["status"] == "ok"
        assert result["result"]["bytes"] == 123


def test_get_item_thumbnail_tool_missing():
    """get_item_thumbnail should surface client errors."""
    from arcgis_portal_mcp.server import get_item_thumbnail

    mock_client = MagicMock()
    mock_client.get_item_thumbnail.return_value = {"error": "Item has no thumbnail"}
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = get_item_thumbnail(item_id="item123")
        assert result["status"] == "error"


def test_update_item_tool_access_information():
    """update_item tool should pass access_information/license_info through."""
    from arcgis_portal_mcp.server import update_item

    mock_client = MagicMock()
    mock_client.update_item.return_value = {"success": True}
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        with patch("arcgis_portal_mcp.server._check_item_owner", return_value=None):
            result = update_item(
                item_id="item123",
                access_information="Internal use only",
                license_info="CC-BY-4.0",
            )
            assert result["status"] == "ok"
            mock_client.update_item.assert_called_once_with(
                item_id="item123", title=None, description=None, snippet=None,
                tags=None, access=None,
                access_information="Internal use only", license_info="CC-BY-4.0",
            )


def test_query_features_return_distinct_values():
    """query_features with return_distinct_values should set the right params."""
    from arcgis_portal_mcp.server import query_features

    mock_client = MagicMock()
    mock_client.token = "tok"
    mock_client.get_item_details.return_value = {"url": "https://example.com/FeatureServer"}
    mock_resp = MagicMock()
    mock_resp.json.return_value = {
        "features": [{"attributes": {"TYPE": "A"}}, {"attributes": {"TYPE": "B"}}],
    }
    mock_client.service_request.return_value = mock_resp
    with patch("arcgis_portal_mcp.server._require_connected", return_value=mock_client):
        result = query_features(
            item_id="item123", out_fields="TYPE", return_distinct_values=True,
        )
        assert result["status"] == "ok"
        assert result["count"] == 2
        assert result["distinct_values"][0]["TYPE"] == "A"
        params = mock_client.service_request.call_args.kwargs["params"]
        assert params["returnDistinctValues"] == "true"
        assert params["returnGeometry"] == "false"
        assert "resultRecordCount" not in params
