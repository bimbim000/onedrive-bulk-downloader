#!/usr/bin/env python3
"""
OneDrive Bulk Downloader without a custom Azure app registration. Uses the public Graph Explorer application through a browser sign-in.

Usage:
    python3 main.py [--config config.json]

See README.md for setup, configuration, and shared folder details.
"""

from gevent import monkey
monkey.patch_all()

import argparse
import atexit
import json
import logging
import platform
import signal
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from auth import AuthManager, TokenRefresher
from downloader import STOPPED, ManifestStore, download_file
from graph_api import build_manifest
from logging_setup import setup_logging
from notifier import Notifier

logger = logging.getLogger(__name__)

STOP_EVENT = threading.Event()

stop_count = 0
def _handle_stop_signal(signum, frame):
    global stop_count
    stop_count += 1
    if stop_count == 3:
        logger.warning("Received Ctrl+C three times; forcing exit.")
        sys.exit(1)
    if not STOP_EVENT.is_set():
        logger.info("Stop signal received; finishing current chunks and saving progress...")
        STOP_EVENT.set()
    else:
        logger.info("Still shutting down cleanly; please wait...")


signal.signal(signal.SIGINT, _handle_stop_signal)   # Ctrl+C
signal.signal(signal.SIGTERM, _handle_stop_signal)  # Handle termination for graceful shutdown.


def start_keep_awake():
    """Prevent macOS from sleeping while script is running"""
    if platform.system() != "Darwin":
        return None
    try:
        proc = subprocess.Popen(["caffeinate", "-dims"])
        atexit.register(proc.terminate)
        logger.info("caffeinate is active. The Mac will stay awake until this script stops.")
        return proc
    except FileNotFoundError:
        logger.warning("'caffeinate' not found. The Mac may go to sleep.")
        return None


def human_gb(n_bytes: int) -> float:
    return round(n_bytes / (1024 ** 3), 2)


def run_once(config: dict, notifier: Notifier):
    """Run one complete download round. Returns True, False, or STOPPED."""
    download_dir = Path(config["download_dir"]).expanduser()
    download_dir.mkdir(parents=True, exist_ok=True)

    auth_kwargs = {}
    if config.get("graph_explorer_url"):
        auth_kwargs["graph_explorer_url"] = config["graph_explorer_url"]
    auth = AuthManager(**auth_kwargs)
    auth.start()
    refresher = TokenRefresher(auth)
    refresher.start()

    try:
        source_cfg = config.get("source", {"mode": "own_drive"})
        manifest = build_manifest(source_cfg, auth.get_token, config["manifest_path"])
        store = ManifestStore(manifest, config["manifest_path"])

        done_bytes, total_bytes = store.totals()
        notifier.info(
            f"Starting download: {len(manifest)} files, "
            f"{human_gb(total_bytes)} GB total, {human_gb(done_bytes)} GB already downloaded."
        )

        remaining = [i for i in manifest if not i["completed"]]
        if not remaining:
            notifier.success("All files have already been downloaded. Nothing to do.")
            return True

        last_notify_gb = human_gb(done_bytes)
        notify_step = config.get("progress_notify_every_gb", 5)
        failures = []

        pool = ThreadPoolExecutor(max_workers=config.get("max_parallel_downloads", 3))
        try:
            futures = {
                pool.submit(download_file, item, download_dir, auth.get_token, store,
                            stop_event=STOP_EVENT): item
                for item in remaining
            }
            for future in as_completed(futures):
                item = futures[future]
                try:
                    result = future.result()
                    if result is False:
                        failures.append(item["path"])
                except Exception as e:
                    logger.error("Unexpected error for %s: %s", item["path"], e)
                    failures.append(item["path"])

                if STOP_EVENT.is_set():
                    pool.shutdown(wait=True, cancel_futures=True)
                    break

                done_bytes, total_bytes = store.totals()
                done_gb = human_gb(done_bytes)
                logger.debug("Progress: %.2f / %.2f GB", done_gb, human_gb(total_bytes))
                if done_gb - last_notify_gb >= notify_step:
                    pct = round(100 * done_bytes / total_bytes, 1) if total_bytes else 100
                    logger.info("Progress: %.2f / %.2f GB (%.1f%%)", done_gb, human_gb(total_bytes), pct)
                    notifier.info(f"Progress: {done_gb} / {human_gb(total_bytes)} GB ({pct}%)")
                    last_notify_gb = done_gb
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

        store.force_save()

        if STOP_EVENT.is_set():
            done_bytes, total_bytes = store.totals()
            notifier.info(
                f"Stopped by user. {human_gb(done_bytes)} / {human_gb(total_bytes)} GB "
                f"downloaded; restart the script to resume."
            )
            return STOPPED

        if failures:
            logger.warning("%d file(s) failed; they will be retried in the next round.", len(failures))
            notifier.error(
                f"{len(failures)} file(s) failed after all retries; the script will try "
                f"again in the next round. Example: {failures[0]}"
            )
            return False

        done_bytes, total_bytes = store.totals()
        notifier.success(f"Done! Downloaded {human_gb(done_bytes)} GB to {download_dir}.")
        return True

    finally:
        refresher.stop()
        auth.stop()


def main():
    parser = argparse.ArgumentParser(description="Resumable OneDrive Bulk Downloader")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    args = parser.parse_args()

    with open(args.config, "r", encoding="utf-8") as f:
        config = json.load(f)

    setup_logging(
        config.get("log_file", "onedrive_bulk_downloader.log"),
        verbose_console=config.get("verbose_console", False),
    )

    notifier = Notifier(config["ntfy_server"], config["ntfy_topic"])
    start_keep_awake()

    retry_wait = 30
    while True:
        try:
            result = run_once(config, notifier)
            if result is STOPPED:
                logger.info("Stopped cleanly at your request. Progress has been saved.")
                break
            if result:
                logger.info("Download complete.")
                break
            logger.info("Some downloads failed; starting another round in %ss...", retry_wait)
        except Exception as e:
            logger.exception("Unexpected error during download round")
            notifier.error(f"Script crashed; retrying automatically: {e}")

        if STOP_EVENT.is_set():
            logger.info("Stopped at your request.")
            break

        STOP_EVENT.wait(timeout=retry_wait)
        retry_wait = min(retry_wait * 2, 30 * 60)


if __name__ == "__main__":
    sys.exit(main())
