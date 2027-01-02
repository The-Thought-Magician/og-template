"""Exports and imports of an Azure cache's RDB file, kept in the cache's own backup volume.

Azure writes an export to a storage container and reads an import from storage files. Here the file
stays on this server: an export saves the cache and copies its dump.rdb into the cache's backup
volume, and an import copies that file back into the data volume before the cache restarts (the
copy is done by helper containers, see valkey_snaps.py). The file is named from a counter kept on
the row, never from client text. The `prefix` and `container` Azure sends are kept on the export's
record as labels: an import names an export by its prefix, and only this cache's exports match.
"""

import re
from typing import Any

from app.cloud.call import Call, Refused
from app.cloud.sql import azure_engine as engine
from app.cloud.sql import azure_sizes as sizes
from app.cloud.sql import box, valkey_snaps
from app.cloud.sql.tables_azure import AzureSqlInstance

FORMATS = frozenset({"RDB"})
PREFIX = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
# Exports kept for one cache. The oldest file is removed when a newer export passes this count.
KEEP = 10


def _exports(row: AzureSqlInstance) -> list[dict[str, Any]]:
    return [dict(item) for item in row.properties.get("exports", [])]


def _check_format(body: dict[str, Any]) -> None:
    sizes.check_choice(body.get("format", "RDB"), FORMATS, "format")


def _backup(row: AzureSqlInstance) -> str:
    return engine.backup_volume(row.volume)


def _image() -> str:
    return engine.enabled_settings().sql_azure_valkey_image


async def export(call: Call, driver: box.Box, row: AzureSqlInstance, body: dict[str, Any]) -> None:
    """Saves the cache and keeps a copy of its RDB file in the backup volume, under a new file
    name."""
    _check_format(body)
    prefix = body.get("prefix")
    if not isinstance(prefix, str) or not PREFIX.fullmatch(prefix):
        raise Refused(
            "InvalidParameter", "The prefix is 1 to 40 lower-case letters, digits or dashes."
        )
    container = body.get("container")
    if not isinstance(container, str) or not container:
        raise Refused("InvalidParameter", "The container is required.")
    if row.container_id is None:
        raise Refused("NotSupported", "The cache is not running, so it cannot be exported.")
    exports = _exports(row)
    counter = int(row.properties.get("export_count", 0)) + 1
    file = f"export-{counter}.rdb"
    await valkey_snaps.save(driver, row.container_id)
    cap = engine.enabled_settings().sql_azure_export_max_mb * 1024 * 1024
    used = sum(int(item["size"]) for item in exports)
    size = await valkey_snaps.copy_out(driver, _image(), row.volume, _backup(row), file, cap, used)
    exports.append(
        {
            "prefix": prefix,
            "container": container,
            "file": file,
            "size": size,
            "made": call.now.isoformat(),
        }
    )
    while len(exports) > KEEP:
        old = exports.pop(0)
        await valkey_snaps.remove_file(driver, _image(), _backup(row), old["file"])
    row.properties = row.properties | {"exports": exports, "export_count": counter}


async def import_(call: Call, driver: box.Box, row: AzureSqlInstance, body: dict[str, Any]) -> None:
    """Copies one of this cache's exports into its data volume. The caller restarts the cache after
    it,
    so the cache loads the file when it starts."""
    _check_format(body)
    files = body.get("files")
    if not isinstance(files, list) or len(files) != 1 or not isinstance(files[0], str):
        raise Refused("InvalidParameter", "Send the prefix of one export of this cache in files.")
    record = next((item for item in reversed(_exports(row)) if item["prefix"] == files[0]), None)
    if record is None:
        raise Refused("InvalidParameter", "No export of this cache has that prefix.")
    await valkey_snaps.copy_in(driver, _image(), row.volume, _backup(row), record["file"])
