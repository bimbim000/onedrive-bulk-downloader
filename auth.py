"""
Authenticate through the Graph Explorer webpage in a real browser, using
permissions already consented to for your account. No app registration is
required.

Playwright reads the token from the "Access token" tab in the Graph Explorer
UI. The token is displayed there as plain text when the tab is open.

Note: this relies on specific CSS selectors and class names in the Graph
Explorer UI (Fluent UI). Microsoft may change them in a future update, which
could break this script.
"""
import logging
import re
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

logger = logging.getLogger(__name__)

GRAPH_EXPLORER_URL = "https://developer.microsoft.com/en-us/graph/graph-explorer"
PROFILE_DIR = Path.home() / ".onedrive_downloader" / "browser_profile"

SIGN_IN_SELECTOR = "[aria-label='Sign in']"
POPUP_SIGN_IN_SELECTOR = "[data-test-hometenant]"
LOGIN_STATE_SELECTOR = ".fui-CompoundButton__secondaryContent"
ACCESS_TOKEN_TAB_SELECTOR = "button[value='access-token']"
TOKEN_TEXT_SELECTOR = ".fui-Text.f1fedwem"


def _is_logged_in(page) -> bool:
    try:
        label = page.query_selector(LOGIN_STATE_SELECTOR)
        text = label.inner_text() if label else ""
    except Exception:
        text = ""
    # The "Sample" label indicates that the user is not signed in yet.
    return "sample" not in text.lower()


def _extract_token(page) -> str | None:
    try:
        el = page.query_selector(TOKEN_TEXT_SELECTOR)
        if not el:
            return None
        html = el.inner_html()
    except Exception:
        return None
    if not html:
        return None
    text = re.sub(r"<[^>]+>", "", html).strip()  # Strip any HTML tags or entities.
    return text or None


class AuthManager:
    def __init__(self, graph_explorer_url: str = GRAPH_EXPLORER_URL):
        self.graph_explorer_url = graph_explorer_url
        self._token = None
        self._lock = threading.Lock()
        self._playwright = None
        self._context = None
        self._page = None

    def start(self):
        PROFILE_DIR.mkdir(parents=True, exist_ok=True)
        self._playwright = sync_playwright().start()
        self._context = self._playwright.chromium.launch_persistent_context(
            str(PROFILE_DIR), headless=False
        )
        self._page = self._context.new_page()
        self._page.goto(self.graph_explorer_url, wait_until="domcontentloaded")

        print("=" * 70)
        print("Sign in to Graph Explorer in the popup window.")
        print("Make sure you have already consented to Files.Read.All and")
        print("Sites.Read.All via 'Select permissions' in Graph Explorer.")
        print("This script will continue when the token is visible.")
        print("=" * 70)

        self._login_and_extract(timeout_s=900)

        # Future browser sessions can run headlessly because the sign-in
        # session is cached in PROFILE_DIR.
        self._context.close()
        self._context = self._playwright.chromium.launch_persistent_context(
            str(PROFILE_DIR), headless=True
        )
        self._page = self._context.new_page()
        self._page.goto(self.graph_explorer_url, wait_until="domcontentloaded")
        self._login_and_extract(timeout_s=60, allow_fail=True)
        logger.info("Signed in to Graph Explorer and retrieved an access token.")

    def _login_and_extract(self, timeout_s: int, allow_fail: bool = False):
        page = self._page

        # Step 1: sign in only if needed.
        if not _is_logged_in(page):
            try:
                with self._context.expect_page(timeout=5000) as popup_info:
                    page.click(SIGN_IN_SELECTOR, timeout=5000)
                popup = popup_info.value
                popup.wait_for_load_state("domcontentloaded")
                # The user completes account selection and any MFA prompts
                # the first time. With a cached session, sign-in is silent.
                popup.click(POPUP_SIGN_IN_SELECTOR, timeout=5000)
                popup.wait_for_event("close", timeout=timeout_s * 1000)
            except Exception as e:
                logger.debug("Sign-in popup handling: %s", e)

        waited = 0
        while not _is_logged_in(page) and waited < timeout_s:
            page.wait_for_timeout(1000)
            waited += 1

        if not _is_logged_in(page):
            if allow_fail:
                logger.warning("Still signed out after reload; try refresh() again later.")
                return
            raise RuntimeError("Could not sign in to Graph Explorer in time.")

        # Step 2: run a query to request a fresh token, then read the
        # "Access token" tab.
        try:
            page.get_by_role("button", name="Run query").click(timeout=3000)
            page.wait_for_timeout(1500)
        except Exception:
            pass  # Non-critical; continue and try to read the token anyway.

        try:
            page.click(ACCESS_TOKEN_TAB_SELECTOR, timeout=10000)
        except Exception as e:
            logger.debug("Could not click the 'Access token' tab: %s", e)

        token = None
        remaining = max(timeout_s - waited, 30)
        waited2 = 0
        while token is None and waited2 < remaining:
            token = _extract_token(page)
            if token is None:
                page.wait_for_timeout(1000)
                waited2 += 1

        if token is None:
            if allow_fail:
                logger.warning("No token found after reload; try refresh() again later.")
                return
            raise RuntimeError(
                "Could not read a token from Graph Explorer. Check that you are "
                "signed in, have consented to the required permissions, and have "
                "run a query (Run query)."
            )

        with self._lock:
            self._token = token
        logger.debug("Access token retrieved from Graph Explorer.")

    def refresh(self):
        """Reload the Graph Explorer page to retrieve a refreshed token."""
        self._page.reload(wait_until="domcontentloaded")
        self._login_and_extract(timeout_s=60, allow_fail=True)

    def get_token(self) -> str:
        with self._lock:
            if self._token:
                return self._token
        raise RuntimeError("No token is available yet; call start() first.")

    def stop(self):
        try:
            if self._context:
                self._context.close()
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass


class TokenRefresher:
    """Refresh the token in the background, well before it expires (after ~1 hour)."""

    def __init__(self, auth: AuthManager, interval_s: int = 45 * 60):
        self.auth = auth
        self.interval_s = interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def _run(self):
        while not self._stop.wait(self.interval_s):
            try:
                self.auth.refresh()
                logger.info("Access token refreshed.")
            except Exception as e:
                logger.warning("Could not refresh access token (will retry next time): %s", e)

    def stop(self):
        self._stop.set()
        
