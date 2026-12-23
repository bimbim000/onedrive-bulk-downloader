#!/usr/bin/env python3
"""
Restore the original OneDrive modification and, when possible, creation
dates of downloaded files.

Uses the existing manifest.json (configured by manifest_path), so no new
file listing is required. Signs in through the same Graph Explorer browser
flow as main.py.

Usage:
    python3 fix_dates.py [--config config.json] [--dry-run]
"""
import argparse
import json
import logging
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

import requests

from auth import AuthManager
from logging_setup import setup_logging

logger = logging.getLogger(__name__)

BATCH_SIZE = 20  # Maximum number of sub-requests per Graph $batch request.
GRAPH_BATCH_URL = "https://graph.microsoft.com/v1.0/$batch"

_SETFILE_AVAILABLE = shutil.which("SetFile") is not None
_SETFILE_WARNED = False


def _parse_iso(dt_str: str) -> float:
    """Convert a Graph date ('...Z') to a Unix timestamp."""
    return datetime.fromisoformat(dt_str.replace("Z", "+00:00")).timestamp()


def _relative_url(drive_resource: str, item_id: str) -> str:
    # For example, drive_resource is "https://graph.microsoft.com/v1.0/me/drive".
    # Batch subrequests expect the path after "/v1.0".
    prefix = "https://graph.microsoft.com/v1.0"
    base = drive_resource[len(prefix):] if drive_resource.startswith(prefix) else drive_resource
    return f"{base}/items/{item_id}?$select=fileSystemInfo,lastModifiedDateTime,createdDateTime"


def _fetch_dates_batch(items: list[dict], get_token_fn) -> dict[str, dict]:
    """Fetch dates for up to BATCH_SIZE manifest entries; return item_id -> dates."""
    token = get_token_fn()
    sub_requests = [
        {"id": str(i), "method": "GET", "url": _relative_url(item["drive_resource"], item["id"])}
        for i, item in enumerate(items)
    ]
    resp = requests.post(
        GRAPH_BATCH_URL,
        json={"requests": sub_requests},
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        timeout=60,
    )
    resp.raise_for_status()
    responses = resp.json().get("responses", [])
    by_id = {r["id"]: r for r in responses}

    result = {}
    for i, item in enumerate(items):
        r = by_id.get(str(i))
        if not r or r.get("status") != 200:
            logger.warning("Could not retrieve dates for %s (status %s)",
                            item["path"], r.get("status") if r else "no response")
            continue
        body = r["body"]
        fsi = body.get("fileSystemInfo", {})
        modified = fsi.get("lastModifiedDateTime") or body.get("lastModifiedDateTime")
        created = fsi.get("createdDateTime") or body.get("createdDateTime")
        result[item["id"]] = {"modified": modified, "created": created}
    return result


def _apply_dates(local_path: Path, modified_iso: str | None, created_iso: str | None, dry_run: bool) -> bool:
    global _SETFILE_WARNED
    if not local_path.exists():
        logger.warning("Local file not found; skipping: %s", local_path)
        return False

    if modified_iso:
        mtime = _parse_iso(modified_iso)
        if not dry_run:
            import os
            os.utime(local_path, (mtime, mtime))
        logger.debug("Set modification time: %s -> %s", local_path.name, modified_iso)

    if created_iso:
        if _SETFILE_AVAILABLE:
            dt = datetime.fromisoformat(created_iso.replace("Z", "+00:00"))
            stamp = dt.strftime("%m/%d/%Y %H:%M:%S")
            if not dry_run:
                subprocess.run(["SetFile", "-d", stamp, str(local_path)],
                                capture_output=True, check=False)
            logger.debug("Set creation time: %s -> %s", local_path.name, created_iso)
        elif not _SETFILE_WARNED:
            _SETFILE_WARNED = True
            logger.warning(
                "'SetFile' is unavailable; skipping creation time and setting only "
                "the modification time. On macOS, install the full Xcode tools to "
                "enable creation-date updates."
            )
    return True


def main():
    parser = argparse.ArgumentParser(description="Restore local file dates from OneDrive")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    parser.add_argument("--dry-run", action="store_true", help="Show changes without applying them")
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        config = json.load(f)

    setup_logging(config.get("log_file", "onedrive_bulk_downloader.log"),
                   verbose_console=config.get("verbose_console", False))

    download_dir = Path(config["download_dir"]).expanduser()
    manifest_path = Path(config["manifest_path"]).expanduser()

    if not manifest_path.exists():
        logger.error("Manifest not found: %s (run main.py to download files first)", manifest_path)
        return 1

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    items = [i for i in manifest if i.get("completed")]
    logger.info("Syncing dates for %d completed files in manifest...", len(items))
    if args.dry_run:
        logger.info("(--dry-run: no changes will be made)")

    auth = AuthManager()
    auth.start()

    updated, failed = 0, 0
    try:
        batches = [items[i:i + BATCH_SIZE] for i in range(0, len(items), BATCH_SIZE)]
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {pool.submit(_fetch_dates_batch, batch, auth.get_token): batch for batch in batches}
            for future in as_completed(futures):
                batch = futures[future]
                try:
                    dates_by_id = future.result()
                except Exception as e:
                    logger.error("Batch request failed (%d files skipped): %s", len(batch), e)
                    failed += len(batch)
                    continue

                for item in batch:
                    dates = dates_by_id.get(item["id"])
                    if not dates:
                        failed += 1
                        continue
                    local_path = download_dir / item["path"]
                    ok = _apply_dates(local_path, dates["modified"], dates["created"], args.dry_run)
                    if ok:
                        updated += 1
                    else:
                        failed += 1

                logger.info("Progress: %d/%d files processed", updated + failed, len(items))
    finally:
        auth.stop()

    logger.info("Done. Updated %d file(s); skipped or failed %d.", updated, failed)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
