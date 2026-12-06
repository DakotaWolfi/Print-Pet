"""Run with python3 print_station/tests/browser_creative.py (Playwright + Chromium)."""
import io
import os
from pathlib import Path
import queue
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit
from unittest.mock import patch

from PIL import Image
from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import challenge
import receipt_store


def serve(conf, admin=False, tls=None):
    handler = type("BrowserHandler", (app.Handler,), {"admin_listener": admin, "conf": conf})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    if tls:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def mobile_guest(browser, url, root, code):
    context = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    external = []

    def approved_routes(route):
        if urlsplit(route.request.url).hostname == "127.0.0.1":
            route.continue_()
        else:
            external.append(route.request.url)
            route.abort()

    context.route("**/*", approved_routes)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url + "#code=" + code)
    expect(page.locator("#challenge-code")).to_have_value(code)
    assert urlsplit(page.url).fragment == "fines"
    expect(page.get_by_role("link", name="Settings")).to_be_hidden()
    expect(page.get_by_role("button", name="Print QR calibration")).to_be_hidden()
    page.get_by_role("link", name="Receipt Designer", exact=True).click()
    expect(page.locator("#challenge-code")).to_have_value(code)
    page.get_by_role("button", name="Add receipt element").click()
    row = page.locator(".line-editor").last
    row.get_by_label("Element").select_option("image")
    png = io.BytesIO()
    Image.linear_gradient("L").resize((576, 320)).save(png, format="PNG")
    row.get_by_label("Image file").set_input_files({"name": "sample.png", "mimeType": "image/png", "buffer": png.getvalue()})
    expect(page.get_by_role("dialog")).to_be_visible()
    expect(page.get_by_role("button", name="Apply image")).to_be_enabled(timeout=10000)
    page.get_by_role("button", name="Rotate right").click()
    expect(page.locator("#rotation-value")).to_have_text("90°")
    page.get_by_role("button", name="Undo").click()
    expect(page.locator("#rotation-value")).to_have_text("0°")
    page.get_by_role("button", name="Redo").click()
    expect(page.locator("#rotation-value")).to_have_text("90°")
    page.get_by_label("Width and crop").select_option("maximum")
    expect(page.locator("#image-preview-status")).to_contain_text("512 × 922 dots", timeout=10000)
    page.get_by_role("button", name="Apply image").click()
    expect(row.get_by_alt_text("Thermal image preview")).to_be_visible()
    row.get_by_role("button", name="Edit image").click()
    expect(page.locator("#rotation-value")).to_have_text("90°")
    page.get_by_role("button", name="Cancel", exact=True).click()

    page.get_by_role("button", name="Add receipt element").click()
    row = page.locator(".line-editor").last
    row.get_by_label("Element").select_option("datamatrix")
    row.get_by_label("Content").fill("FMI PRINT PET")
    expect(page.locator("#custom-preview img").last).to_have_attribute("alt", "DataMatrix: FMI PRINT PET")
    page.locator("#receipt-templates summary").click()
    with page.expect_download() as download:
        page.get_by_role("button", name="Export JSON").click()
    exported = root / "mobile-receipt.json"
    download.value.save_as(exported)
    page.get_by_role("button", name="Reset", exact=True).click()
    page.locator("#import-template").set_input_files(exported)
    expect(page.locator(".line-editor").nth(4).get_by_alt_text("Thermal image preview")).to_be_visible()
    expect(page.locator(".line-editor").last.get_by_label("Content")).to_have_value("FMI PRINT PET")

    route = "**/api/custom"
    page.route(route, lambda r: r.fulfill(status=502, content_type="text/html", body="<p>Proxy offline</p>"))
    page.get_by_role("button", name="Print custom receipt").click()
    expect(page.locator("#flash")).to_contain_text("temporarily unavailable")
    expect(page.locator(".line-editor").last.get_by_label("Content")).to_have_value("FMI PRINT PET")
    page.unroute(route)
    page.get_by_role("button", name="Print custom receipt").click()
    expect(page.locator("#flash")).to_contain_text("queued")
    expect(page.locator("#challenge-code")).to_have_value("")
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    assert not external, external
    assert not errors, errors
    context.close()


def desktop_admin(browser, url):
    context = browser.new_context(ignore_https_errors=True, viewport={"width": 1280, "height": 900},
                                  extra_http_headers={"X-Forwarded-Proto": "https"})
    external = []

    def approved_routes(route):
        if urlsplit(route.request.url).hostname == "127.0.0.1":
            route.continue_()
        else:
            external.append(route.request.url)
            route.abort()

    context.route("**/*", approved_routes)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(url + "#settings")
    page.locator("#token").fill("browser-test-password")
    page.get_by_role("button", name="Unlock / remember this browser").click()
    expect(page.get_by_role("heading", name="Printer diagnostics")).to_be_visible()
    expect(page.locator("#diagnostics-list")).to_contain_text("Dry run")
    page.get_by_role("button", name="Issue pass", exact=True).click()
    expect(page.locator("#owner-pass")).to_have_text(re.compile(r"^[A-Za-z0-9_-]{32}$"))
    expect(page.locator("#owner-pass-qr")).to_be_visible()
    page.get_by_role("button", name="Revoke pass").click()
    expect(page.locator("#pass-list")).to_contain_text("revoked")
    page.get_by_role("link", name="Print History").click()
    page.locator("#history-token").fill("browser-test-password")
    page.get_by_role("button", name="Unlock history").click()
    page.get_by_role("button", name="Edit / Reprint").first.click()
    expect(page.locator(".line-editor").nth(4).get_by_alt_text("Thermal image preview")).to_be_visible()
    expect(page.locator(".line-editor").last.get_by_label("Content")).to_have_value("FMI PRINT PET")
    page.get_by_role("link", name="Settings").click()
    page.locator("#calibration-centre summary").click()
    page.get_by_role("button", name="Print QR calibration").click()
    expect(page.locator("#flash")).to_contain_text("Dry run queued as job")
    page.get_by_role("link", name="Print History").click()
    page.get_by_role("button", name="Refresh history").click()
    expect(page.locator("#history-list")).to_contain_text("QR CALIBRATION")
    page.get_by_role("button", name="View print").first.click()
    for module in range(2, 7):
        expect(page.locator("#history-text")).to_contain_text(f"{module} dots/module · EC M")
    page.get_by_role("link", name="Settings").click()
    calibration = page.locator("#calibration-centre")
    calibration.evaluate("(details) => details.open = true")
    page.get_by_label("Calibration chart").select_option("barcode")
    page.locator("#cal-format").select_option("datamatrix")
    expect(page.locator("#cal-barcode-note")).to_contain_text("Consider using a QR code")
    page.get_by_label("Module sizes (dots)").fill("4, 5")
    page.locator("#qr-calibration").click()
    expect(page.locator("#flash")).to_contain_text("Dry run queued as job")
    assert not external, external
    assert not errors, errors
    context.close()


def main():
    executable = os.environ.get("FMI_CHROMIUM") or shutil.which("chromium")
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as playwright:
        root = Path(tmp)
        cert = root / "local.pem"
        key = root / "local.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        challenge.init_print_code(root / "code.json")
        secret = b"browser-test-only-key"
        code = challenge.display_code(secret, path=root / "code.json")
        original_check, original_rotate = challenge.check_display_code, challenge.rotate_display_code
        with patch.object(receipt_store, "DB", root / "history.sqlite3"), \
             patch.object(app, "jobs", queue.Queue(maxsize=8)), \
             patch.object(app, "PRINTER_RECOVERY_PATH", root / "recovery"), \
             patch.object(challenge, "get_key", return_value=secret), \
             patch.object(challenge, "check_display_code", side_effect=lambda secret, code: original_check(secret, code, root / "code.json")), \
             patch.object(challenge, "rotate_display_code", side_effect=lambda secret: original_rotate(secret, root / "code.json")):
            # The existing function takes a path for reads and writes. Supply
            # the same temporary path through the test-only challenge state.
            conf = dict(app.DEFAULT, dry_run=True, challenge_enabled=True, global_min_interval_seconds=0,
                        admin_token="browser-test-password")
            guest = serve(conf)
            conf["nfc_url"] = f"http://127.0.0.1:{guest.server_port}/"
            admin = serve(conf, admin=True, tls=tls)
            browser = playwright.chromium.launch(executable_path=executable, args=["--no-sandbox"])
            try:
                mobile_guest(browser, conf["nfc_url"], root, code)
                desktop_admin(browser, f"https://127.0.0.1:{admin.server_port}/")
            finally:
                browser.close()
                for server in (admin, guest):
                    server.shutdown()
                    server.server_close()
    print("Chromium checks passed at 390 px and 1280 px")


if __name__ == "__main__":
    main()
