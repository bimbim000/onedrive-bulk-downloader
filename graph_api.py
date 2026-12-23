"""
Build a recursive manifest of files through Microsoft Graph.

Supports two sources (configured in config.json -> "source"):
- "own_drive": your own OneDrive (default).
- "shared_drive": a folder shared with you on another account's OneDrive;
  specify "target_user" (the owner's UPN/email address) and "start_path"
  (the path to the shared folder).
"""
import json
import logging
import time
import urllib.parse
from pathlib import Path

import requests

logger = logging.getLogger(__name__)


def get_drive_resource(source_cfg: dict) -> str:
    mode = source_cfg.get("mode", "own_drive")
    if mode == "own_drive":
        return "https://graph.microsoft.com/v1.0/me/drive"
    if mode == "shared_drive":
        target_user = source_cfg["target_user"]
        return f"https://graph.microsoft.com/v1.0/users/{target_user}/drive"
    raise ValueError(f"Unknown source.mode in config.json: {mode!r}")


def _get_json(url: str, token: str, params: dict | None = None, max_retries: int = 5) -> dict:
    delay = 2
    logger.debug("GET %s params=%s", url, params)
    for attempt in range(max_retries):
        resp = requests.get(
            url, headers={"Authorization": f"Bearer {token}"}, params=params, timeout=30
        )
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code == 401:
            raise PermissionError("Token expired or insufficient permissions while listing files.")
        if resp.status_code == 403:
            raise PermissionError(
                f"Access denied (403) to {url}. Check that this path is actually shared "
                f"with your account and that the scopes in config.json are sufficient."
            )
        if resp.status_code == 429:
            wait = int(resp.headers.get("Retry-After", delay))
            logger.warning("Rate limited by Graph API; waiting %ss...", wait)
            time.sleep(wait)
        else:
            logger.warning("Graph error %s on %s; retrying in %ss: %s",
                            resp.status_code, url, delay, resp.text[:300])
            time.sleep(delay)
            delay = min(delay * 2, 60)
    raise RuntimeError(f"Could not retrieve {url} after {max_retries} attempts.")


def _resolve_start_item(drive_resource: str, start_path: str | None, token: str) -> str:
    if not start_path:
        data = _get_json(f"{drive_resource}/root", token, params={"$select": "id"})
    else:
        encoded_path = urllib.parse.quote(start_path.strip("/"))
        data = _get_json(f"{drive_resource}/root:/{encoded_path}", token, params={"$select": "id"})
    return data["id"]


def _list_children(drive_resource: str, item_id: str, token: str):
    url = f"{drive_resource}/items/{item_id}/children"
    params = {"$select": "id,name,size,file,folder", "$top": 200}
    while url:
        data = _get_json(url, token, params=params)
        params = None  # @odata.nextLink already contains all query parameters.
        for item in data.get("value", []):
            yield item
        url = data.get("@odata.nextLink")


def build_manifest(source_cfg: dict, get_token_fn, manifest_path: str) -> list[dict]:
    manifest_path = Path(manifest_path)
    if manifest_path.exists():
        logger.info("Existing manifest found (%s); reusing it.", manifest_path)
        with open(manifest_path, "r", encoding="utf-8") as f:
            return json.load(f)

    drive_resource = get_drive_resource(source_cfg)
    start_path = source_cfg.get("start_path")
    logger.info("No manifest found; building file listing (this may take a while)...")
    logger.debug("drive_resource=%s start_path=%r", drive_resource, start_path)

    root_id = _resolve_start_item(drive_resource, start_path, get_token_fn())

    manifest = []
    stack = [(root_id, "")]
    while stack:
        folder_id, rel_path = stack.pop()
        try:
            children = list(_list_children(drive_resource, folder_id, get_token_fn()))
        except PermissionError:
            logger.debug("Token expired while listing; retrying with a fresh token.")
            children = list(_list_children(drive_resource, folder_id, get_token_fn()))

        for item in children:
            name = item["name"]
            item_rel_path = f"{rel_path}/{name}".lstrip("/")
            if "folder" in item:
                stack.append((item["id"], item_rel_path))
            elif "file" in item:
                manifest.append({
                    "id": item["id"],
                    "drive_resource": drive_resource,
                    "path": item_rel_path,
                    "size": item.get("size", 0),
                    "completed": False,
                    "downloaded_bytes": 0,
                })
        logger.debug("%d files found so far (last processed folder: %r)", len(manifest), rel_path)
        if len(manifest) and len(manifest) % 100 < len(children):
            logger.info("%d files found so far...", len(manifest))

    total_gb = sum(f["size"] for f in manifest) / 1024 ** 3
    logger.info("Listing complete: %d files, %.2f GB total.", len(manifest), total_gb)

    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    with open(manifest_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    input("Manifest saved to %s; press Enter to continue..." % manifest_path)
    return manifest


def get_fresh_download_url(drive_resource: str, item_id: str, token: str) -> str:
    data = _get_json(
        f"{drive_resource}/items/{item_id}",
        token,
        params={"$select": "@microsoft.graph.downloadUrl"},
    )
    return data["@microsoft.graph.downloadUrl"]
