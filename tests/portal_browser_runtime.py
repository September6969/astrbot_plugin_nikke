# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional offline UI tests; one runner override across all portal surfaces."""
import os
import shutil
import subprocess
import unittest
from pathlib import Path


def unavailable(reason):
    """A strict CI gate must fail, never silently count a missing browser as success."""
    message = f"{reason}; install Playwright Chromium or set PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH"
    if os.environ.get("NIKKE_REQUIRE_BROWSER") == "1":
        raise RuntimeError(message)
    raise unittest.SkipTest(message)


def configured_binary():
    return next((os.environ[key] for key in ("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH", "NIKKE_TEST_CHROMIUM", "HALL_CHROMIUM")
                 if os.environ.get(key)), None)


def fallback_browser(driver, exc, override):
    # Keep launch errors from an explicit path (or other runtime faults) visible.
    if override or "Executable doesn't exist" not in str(exc):
        raise exc
    for path in (driver.chromium.executable_path, shutil.which("chromium"), shutil.which("google-chrome")):
        if path and Path(path).is_file():
            try:
                result = subprocess.run([path, "--version"], capture_output=True, timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if result.returncode == 0:
                return path
    unavailable("No runnable Chromium found")


def launch(driver):
    from playwright.sync_api import Error
    binary = configured_binary()
    try:
        return driver.chromium.launch(executable_path=binary, headless=True)
    except Error as exc:
        return driver.chromium.launch(executable_path=fallback_browser(driver, exc, binary), headless=True)


async def async_launch(driver):
    from playwright.async_api import Error
    binary = configured_binary()
    try:
        return await driver.chromium.launch(executable_path=binary, headless=True)
    except Error as exc:
        return await driver.chromium.launch(executable_path=fallback_browser(driver, exc, binary), headless=True)
