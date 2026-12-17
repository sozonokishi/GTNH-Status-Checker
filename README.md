# GTNH-Status-Checker
A way to check crafts that are currently on going.

Feature
-Show crafts for the past minute that are still ongoing.
-Shows if the craft has been stucked and for how long. 

## API notes (2026-12-17)

- **Compression:** JSON replies over 500 bytes are gzipped when the request's `Accept-Encoding` allows it. Only reads are compressed (GET, and `POST /inventory/query`); never a request that carries `X-API-Key` (the in-game script), whatever it sends. Replies carry `Vary: Accept-Encoding`.
- **Caching:** GET replies with status 200 have a weak `ETag` (from the uncompressed body) and `Cache-Control: no-cache`. A matching `If-None-Match` gets `304` with no body. POST replies and errors have no ETag.
- **`POST /inventory/query` with `"keys_only": true`:** needs a non-empty `keys` list (400 otherwise) and cannot be combined with `sparkline`. The reply is `{status, updated_at, total, matched_keys}` with no items; `total` counts rows, so it can exceed `len(matched_keys)`. `matched_keys` lists every distinct matching item_key, not paged.
- **`GET /get-crafts?latest=true`** without `from` or `to`: the reply's `from` and `to` are `null` (they used to be the current time, which changed the ETag on every call).

## Credits

Item and fluid icons come from the [gtnh-craft-monitor-data](https://github.com/Maselkov/gtnh-craft-monitor-data) release `gtnh-data-2.9.2` (icons and `icons_lookup.json`). Reference item data (names, IDs, mods) comes from an NEI data dump exported from our own game.

The icons are renders of textures that belong to their owners: Mojang/Microsoft for Minecraft, and the GTNH mod authors. They are not covered by this project's license or the source project's. This project is not affiliated with or endorsed by Mojang, Microsoft, the GTNH team or the gtnh-craft-monitor project. To have an icon removed, open an issue.

`tools/build_icons.py` copies only the icons our base uses into `gtnh-dashboard/public/icons/`.
