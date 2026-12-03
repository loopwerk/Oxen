# /// script
# requires-python = ">=3.12"
# dependencies = ["playwright"]
# ///

"""
Take README screenshots of a running Oxen dev server, using Helium.

Usage: uv run screenshots/make.py
First run: log in in the window that opens, then press Enter in the terminal.
The session is kept in .screenshots-profile/, so later runs skip the login.
"""

from pathlib import Path

from playwright.sync_api import sync_playwright

HELIUM = "/Applications/Helium.app/Contents/MacOS/Helium"
BASE = "http://localhost:8000"
HERE = Path(__file__).resolve().parent
PROFILE = HERE.parent / ".screenshots-profile"

PAGES = [
    "/",
    "/invoices/",
    "/invoices/2/",
    "/clients/",
    "/clients/projects/4/",
    "/settings/company/",
    "/settings/users/",
    "/settings/api-keys/create/",
    "/settings/api-keys/",
]

with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(
        PROFILE,
        executable_path=HELIUM,
        headless=False,
        viewport={"width": 1200, "height": 800},
        device_scale_factor=2,
    )
    page = ctx.pages[0] if ctx.pages else ctx.new_page()

    page.goto(BASE + PAGES[0])
    if page.url.rstrip("/") != (BASE + PAGES[0]).rstrip("/"):
        input("Not logged in. Log in in the browser window, then press Enter... ")

    for i, path in enumerate(PAGES, start=1):
        page.goto(BASE + path)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(HERE / f"oxen-{i:02d}.png"))
        print(f"oxen-{i:02d}.png  {path}")

    ctx.close()
