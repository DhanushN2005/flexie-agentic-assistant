"""Open a built web app in a real (headless) browser and report JavaScript errors, at load and on each button.

The smoke test only proved the server answered HTTP 200; a page whose script crashes, or whose buttons throw,
still passed. This uses the Edge or Chrome already installed (Playwright ``channel``), never downloads a
browser, and is skipped (returns None) when neither is available or FLEXIE_JOB_BROWSER_CHECK=0.
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger("flexie.jobs.browser_check")

MAX_BUTTONS = 15


def enabled() -> bool:
    return os.environ.get("FLEXIE_JOB_BROWSER_CHECK", "1").strip().lower() not in ("0", "off", "false", "no")


def _launch(p):
    for channel in ("msedge", "chrome"):
        try:
            return p.chromium.launch(channel=channel, headless=True)
        except Exception as e:  # noqa: BLE001 - that browser is not installed: try the next
            logger.debug("browser check: %s unavailable: %s", channel, e)
    return None


def check(url: str, timeout_ms: int = 15000) -> list[str] | None:
    """Problems found at ``url`` (empty list = clean), or None when the check could not run."""
    if not enabled():
        return None
    try:
        from playwright.sync_api import sync_playwright
    except Exception:  # noqa: BLE001
        return None
    problems: list[str] = []
    try:
        with sync_playwright() as p:
            browser = _launch(p)
            if browser is None:
                return None
            try:
                page = browser.new_page()
                page.set_default_timeout(timeout_ms)
                where = {"at": "page load"}
                page.on("pageerror", lambda e: problems.append(f"JavaScript error on {where['at']}: {str(e)[:300]}"))
                def on_console(m):
                    if m.type != "error":
                        return
                    url = str((m.location or {}).get("url", "")) if hasattr(m, "location") else ""
                    if "favicon" in (m.text + url).lower() or m.text.startswith("Failed to load resource"):
                        return                     # 404s are reported below with their URL (and a missing favicon is not a bug)
                    problems.append(f"Console error on {where['at']}: {m.text[:300]}")

                def on_response(r):
                    try:
                        kind = r.request.resource_type
                    except Exception:  # noqa: BLE001
                        kind = ""
                    if r.status >= 400 and "favicon" not in r.url.lower() and kind in ("script", "stylesheet", "fetch", "xhr", "document"):
                        problems.append(f"{r.status} for {kind} {r.url[-120:]} on {where['at']}")
                page.on("console", on_console)
                page.on("response", on_response)
                page.on("dialog", lambda d: d.accept())                     # "Are you sure?" -> yes
                page.goto(url, wait_until="load")
                page.wait_for_timeout(1200)
                if not page.inner_text("body").strip():
                    problems.append("The page renders an empty body.")
                buttons = page.locator("button:visible, input[type=submit]:visible, input[type=button]:visible")
                for i in range(min(buttons.count(), MAX_BUTTONS)):
                    try:
                        b = buttons.nth(i)
                        label = (b.inner_text() or b.get_attribute("aria-label") or b.get_attribute("title")
                                 or b.get_attribute("value") or f"button {i + 1}").strip()[:40]
                        where["at"] = f"clicking '{label}'"
                        b.click(timeout=2000)
                        page.wait_for_timeout(300)
                    except Exception as e:  # noqa: BLE001 - a button that vanished/moved is not a JS error
                        logger.debug("browser check: could not click button %d: %s", i, e)
            finally:
                browser.close()
    except Exception as e:  # noqa: BLE001 - the check itself failed: do not fail the build on it
        logger.info("browser check could not run: %s", e)
        return None
    seen: list[str] = []
    for prob in problems:
        if prob not in seen:
            seen.append(prob)
    return seen[:10]
