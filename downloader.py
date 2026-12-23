"""
Download engine: gets a fresh, directly usable download URL for each file
(@microsoft.graph.downloadUrl, which requires no Authorization header and is
valid for about one hour) and uses HTTP Range requests to resume interrupted
downloads.
"""
import json
import logging
import threading
import time
from pathlib import Path

import requests

import graph_api

logger = logging.getLogger(__name__)

CHUNK_SIZE = 1024 * 1024  # 1 MB
MANIFEST_SAVE_INTERVAL_S = 15


class ManifestStore:
    """Thread-safe wrapper that periodically writes the manifest to disk."""

    def __init__(self, manifest: list[dict], manifest_path: str):
        self.manifest = manifest
        self.manifest_path = Path(manifest_path)
        self._by_id = {item["id"]: item for item in manifest}
        self._lock = threading.Lock()
        self._dirty = False
        self._last_save = 0.0

    def update(self, item_id: str, **kwargs):
        with self._lock:
            self._by_id[item_id].update(kwargs)
            self._dirty = True
            now = time.time()
            if now - self._last_save > MANIFEST_SAVE_INTERVAL_S:
                self._save_locked()
                self._last_save = now

    def force_save(self):
        with self._lock:
            self._save_locked()

    def _save_locked(self):
        if not self._dirty:
            return
        tmp = self.manifest_path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.manifest, f, indent=2, ensure_ascii=False)
        tmp.replace(self.manifest_path)
        self._dirty = False

    def totals(self):
        with self._lock:
            total = sum(i["size"] for i in self.manifest)
            done = sum(i["size"] for i in self.manifest if i["completed"])
            return done, total


STOPPED = "stopped"  # Sentinel indicating a user stop, not an error.


def download_file(item: dict, download_dir: Path, get_token_fn, store: ManifestStore,
                   max_retries: int = 8, stop_event: threading.Event | None = None):
    """
    Download one file with resume support.
    Returns True on success, False on a permanent failure, or STOPPED if the
    user stopped the script (not an error).
    """
    if item["completed"]:
        return True
    if stop_event is not None and stop_event.is_set():
        return STOPPED

    local_path = download_dir / item["path"]
    local_path.parent.mkdir(parents=True, exist_ok=True)
    partial_path = local_path.with_name(local_path.name + ".partial")

    existing_bytes = partial_path.stat().st_size if partial_path.exists() else 0
    expected_size = item["size"]

    if expected_size == 0:
        # Empty file.
        local_path.touch(exist_ok=True)
        store.update(item["id"], completed=True, downloaded_bytes=0)
        return True

    delay = 3
    for attempt in range(max_retries):
        if stop_event is not None and stop_event.is_set():
            return STOPPED
        try:
            url = graph_api.get_fresh_download_url(item["drive_resource"], item["id"], get_token_fn())
            headers = {}
            mode = "wb"
            if existing_bytes > 0:
                if existing_bytes >= expected_size:
                    # Already complete; just rename it.
                    partial_path.rename(local_path)
                    store.update(item["id"], completed=True, downloaded_bytes=expected_size)
                    return True
                headers["Range"] = f"bytes={existing_bytes}-"
                mode = "ab"

            with requests.get(url, headers=headers, stream=True, timeout=60) as resp:
                if resp.status_code == 416:
                    # The range is invalid, so the file is already complete.
                    partial_path.rename(local_path)
                    store.update(item["id"], completed=True, downloaded_bytes=expected_size)
                    return True
                if resp.status_code not in (200, 206):
                    raise RuntimeError(f"Unexpected status {resp.status_code}")

                written = existing_bytes
                with open(partial_path, mode) as f:
                    for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                        if not chunk:
                            continue
                        f.write(chunk)
                        written += len(chunk)
                        store.update(item["id"], downloaded_bytes=written)
                        if stop_event is not None and stop_event.is_set():
                            # Leave the partial file in place so it can be
                            # resumed later.
                            return STOPPED

            final_size = partial_path.stat().st_size
            if final_size != expected_size:
                raise RuntimeError(
                    f"Size mismatch ({final_size} != {expected_size}); retrying."
                )

            partial_path.rename(local_path)
            store.update(item["id"], completed=True, downloaded_bytes=expected_size)
            logger.debug("Complete: %s (%d bytes)", item["path"], expected_size)
            return True

        except Exception as e:
            logger.warning("Failed to download %s (attempt %d/%d): %s",
                           item["path"], attempt + 1, max_retries, e)
            existing_bytes = partial_path.stat().st_size if partial_path.exists() else 0
            time.sleep(delay)
            delay = min(delay * 2, 120)

    logger.error("Failed permanently after %d attempts: %s", max_retries, item["path"])
    return False
