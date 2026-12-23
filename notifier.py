"""
Send notifications through ntfy.sh or a self-hosted ntfy server.
No account is required: choose a unique topic in config.json and subscribe to
it in the ntfy app (iOS/Android) or at https://ntfy.sh/<topic>.
"""
import logging

import requests

logger = logging.getLogger(__name__)


class Notifier:
    def __init__(self, server: str, topic: str):
        self.url = f"{server.rstrip('/')}/{topic}"

    def send(self, message: str, title: str = "OneDrive Bulk Downloader", priority: str = "default"):
        logger.debug("ntfy -> [%s] %s", title, message)
        try:
            requests.post(
                self.url,
                data=message.encode("utf-8"),
                headers={
                    "Title": title,
                    "Priority": priority,  # min, low, default, high, urgent
                },
                timeout=10,
            )
        except requests.RequestException as e:
            # A notification failure must never stop the download.
            logger.warning("Could not send ntfy notification: %s", e)

    def info(self, message: str):
        self.send(message, priority="default")

    def success(self, message: str):
        self.send(message, title="OneDrive Bulk Downloader complete", priority="default")

    def error(self, message: str):
        self.send(message, title="OneDrive Bulk Downloader error", priority="high")
