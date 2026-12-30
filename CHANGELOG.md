# Changelog

## v1.15.1 (2026-12-29)

### Security
- Hardened outbound requests by validating Portal, service, geoprocessing, and federated Server Admin destinations against trusted roots; rejected redirects and removed caller-supplied tokens before attaching the connected Portal token.
- Bound credentials loaded from configuration to their configured Portal and replaced prefix-based allowlist checks with exact normalized URL matching.
- Added regression coverage for untrusted destinations, token handling, redirects, URL boundaries, and read-only enforcement.
- `upload_item` now refuses sensitive files (.env and other dotfiles, private keys, credential-store filenames) from any allowed upload location; the working-directory default could otherwise publish the server's own `.env` credentials as a portal item (Dmitry Sergeev).
- `get_item_thumbnail` accepts only 32-character hex item IDs, so a hostile item ID cannot escape the thumbnails folder via the local filename (Dmitry Sergeev).
- Accepted regional ArcGIS Online hosted-service hosts (`services-eu1.arcgis.com`, `services-ap1.arcgis.com`, per Esri domain requirements v2.3) in the organization-scoped trust check.

### Bug Fixes
- Correctly normalized ArcGIS `generateToken` millisecond expiry timestamps to seconds, preventing misleading token-lifetime reporting.
- Narrowed federated Server Admin roots when discovery returns only a Server base URL, keeping trusted service URLs usable without broadening Admin API access.
- Selected the hosting Server for default admin operations from the Portal's federation metadata (`serverRole` "HOSTING_SERVER" or `isHosted` true) instead of the first discovered admin root; with several federated Servers and no hosting marker, no admin URL is auto-selected and callers must pass an explicit URL.

### Verification
- Local verification for this revision: 285 tests passed, targeted Ruff, `compileall`, and `git diff --check` passed. DC staging has not been revalidated against this revised patch.

### Security Report Credit
- Dmitry Sergeev ([SergeevDmitry](https://github.com/SergeevDmitry)), using [mcp-scanner](https://github.com/devlab-group/mcp-scanner).

## v1.15.0 (2026-10-03)

### New Tools (8, total 81)
- **Server administration** (Enterprise only, requires admin): `list_server_services`, `get_service_details`, `start_service`, `stop_service` (requires `confirm=true`), `list_server_machines`, `list_data_stores`. The hosting server admin URL is derived from `helperServices.geometry.url` because ArcGIS Enterprise 12.x no longer exposes a `servicesServer` field in `/portals/self`.
- **`apply_edits_batch`**: adds, updates, and deletes in one atomic `applyEdits` transaction with `rollback_on_failure` (default true). JSON payloads validated before sending.
- **`get_item_thumbnail`**: downloads an item's thumbnail to a local file (`%TEMP%/arcgis_portal_mcp/thumbnails/`).

### Enhancements
- **`update_item`**: new `access_information` (accessInformation) and `license_info` (licenseInfo) parameters.
- **`query_features`**: new `return_distinct_values` parameter (SQL DISTINCT behavior; geometry suppressed, pagination params dropped per ArcGIS requirements).

### Documentation
- New `docs/enterprise-12x-wire-format.md`: live-verified wire-format notes for ArcGIS Enterprise 12.x (upload/publish endpoints, GUID requirement, server admin URL derivation, stopped-service error behavior).

### Tests
- 27 new tests (223 total): server admin URL derivation and caching, rest-to-admin URL conversion, start/stop endpoints, applyEdits payload wire format, thumbnail download, distinct-values query params, stop_service confirm guard, JSON payload validation.

## v1.14.0 (2026-10-01)

### Bug Fixes
- **Upload endpoint fix**: `upload_item` now POSTs to `/content/users/{owner}/addItem` (was using the invalid `/add` endpoint).
- **Publish wire format fix**: `publish_from_item` now sends the parameters ArcGIS actually expects: `fileType` (was `serviceType`), lowercase `itemid`, and `publishParameters` always present with `type` set to the source file type. Without these, publish silently failed with `{"services":[{"success":false}]}` and no error message.
- **ArcGIS Enterprise 12.x publish fix**: the publish URL now uses the user's GUID (fetched from `/community/self` at connect time) instead of the username. Enterprise 12.x requires the GUID; the username path returned success but the hosted service was never created on ArcGIS Server.

### Improvements
- **CSV publish auto layerInfo**: when `publish_parameters` omits `layerInfo` for a CSV publish, it is auto-generated from the CSV headers and first data row, including lat/lon field detection by header name (value-based inference alone misclassified coordinate fields as plain doubles). ArcGIS silently fails CSV publish without a layerInfo that defines fields.
- Recommended publish defaults from the ArcGIS Python API wire format (`useBulkInserts`, source/target SR, editor tracking, `maxRecordCount`).

### Tests
- 3 new tests (196 total): addItem endpoint, publish fileType/GUID/layerInfo wire format, username fallback when no GUID available.
- Live end-to-end test against AGOL (`dargis.maps.arcgis.com`): upload CSV, publish, query FeatureServer (3 features verified), cleanup. Script at `scripts/live_test_upload_publish.py`.

## v1.13.0 (2026-09-22)

### Bug Fixes
- **Enterprise search fix**: `search_items("*")` now works on Enterprise portals. When `q=*` is used on a non-arcgis.com portal, it automatically falls back to `access:"private" OR access:"shared" OR access:"org" OR access:"public"` which matches all content (fixes 0-item results on Enterprise).

### Improvements
- **`portal_inventory` system content filtering**: new `exclude_system_content` parameter (default `true`) filters out Esri system accounts (`esri_*`, `portaladmin`) that inflate inventory counts on Enterprise deployments. Set to `false` to include system content.
- `portal_inventory` summary now includes `system_items_filtered` count when filtering is active.

### Tests
- 4 new tests (165 total): Enterprise fallback query, AGOL star preservation, system content exclusion, system content opt-in

## v1.12.0 (2026-09-20)

### New Tools (3)
- `portal_inventory`: scan portal content by type, owner, age, and storage
- `bulk_reassign_ownership`: transfer content ownership between users in bulk
- `offboard_user`: offboard a user by transferring content and removing from groups

### Bug Fixes
- `portal_inventory` AGOL fix: uses `orgid:` filter instead of `q=*` for org-wide scans (which returned 0 items on AGOL)
- `connect_portal` username/password auth now reads credentials from `.env` file instead of stale parent-process env vars
- `_load_env` no longer caches `.env` values across the server lifetime; always reads fresh from disk

### Improvements
- Auto-connect error messages now surface the actual connection error details

## v1.11.1 (2026-09-15)

### Bug Fixes
- Fixed broken `list_portal_users` import (same day as v1.11.0)

## v1.11.0 (2026-09-15)

### New Tools (4)
- `scan_broken_references`: scan web maps/apps for unreachable service URLs
- `find_stale_items`: find items not modified in N days with governance violation detection
- `export_group_content`: export group items to .epk package (Enterprise only)
- `import_group_content`: import items from .epk package into a target group (Enterprise only)

### Improvements
- 4 new client methods for admin operations
- Auto-connect now reports actual error details instead of generic failure
