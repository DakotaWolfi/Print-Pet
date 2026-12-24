"""File chooser, artwork recovery, mobile editing and admin recovery integration."""
import json
import os
from pathlib import Path
import queue
import ssl
import subprocess
import tempfile
import threading
from http.server import ThreadingHTTPServer
from urllib.parse import urlsplit
from unittest.mock import patch

from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

from browser_studio import app, receipt_store, capture, local_browser
import image_prepare


def server_at(conf, port=0, tls=None):
    handler = type("TestStation", (app.Handler,), {"admin_listener": bool(tls), "conf": conf})
    server = ThreadingHTTPServer(("127.0.0.1", port), handler)
    if tls:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def close(server):
    server.shutdown()
    server.server_close()


def fixtures(directory):
    with (directory/"Oversized.jpg").open("wb") as too_large:
        too_large.truncate(13*1024*1024)
    photo = Image.new("RGB", (6000, 4000), "#ecdac1")
    ink = ImageDraw.Draw(photo)
    ink.ellipse((420, 350, 2950, 2400), fill="#141a27")
    ink.rectangle((2500, 420, 2880, 1900), fill="white")
    exif = Image.Exif()
    exif[274] = 6
    photo.save(directory/"Camera.JPG", exif=exif, quality=92)
    photo.thumbnail((320, 240))
    photo.save(directory/"Gallery.webp", lossless=True)
    alpha = Image.new("RGBA", (192, 120), (255, 255, 255, 0))
    ImageDraw.Draw(alpha).polygon([(0, 0), (180, 55), (30, 112)], fill=(0, 0, 0, 255))
    alpha.save(directory/"Transparent.png")
    (directory/"Broken.jpg").write_bytes(b"not an image")
    if image_prepare.pillow_heif:
        image_prepare.pillow_heif.from_pillow(photo).save(directory/"Camera.HEIC", quality=75)


def select_photo(page, selector, path, error=None):
    # Click the real input, observe its filechooser event and provide a real file
    # from disk through Chromium. Never synthesize a change event.
    with page.expect_file_chooser() as picker:
        page.locator(selector).click()
    picker.value.set_files(path)
    if error:
        expect(page.locator("#image-preview-status")).to_contain_text(error)
        expect(page.get_by_role("button", name="Apply image")).to_be_disabled()
        page.get_by_role("button", name="Cancel", exact=True).click()
        return
    expect(page.locator("#thermal-preview")).to_be_visible(timeout=14000)
    result = page.evaluate("editing.finished")
    assert page.evaluate("Boolean(cropEditor.source)")
    page.get_by_role("button", name="Apply image", exact=True).click()
    expect(page.locator("#image-editor")).to_be_hidden()
    return result


def persistent_mobile(playwright, profile, executable):
    context = playwright.chromium.launch_persistent_context(
        profile, executable_path=executable, headless=True, args=["--no-sandbox"],
        viewport={"width":390,"height":844}, is_mobile=True, has_touch=True,
        user_agent="Mozilla/5.0 (Linux; Android 13; SM-N986B) AppleWebKit/537.36 Chrome/145.0.0.0 Mobile Safari/537.36",
    )
    context.route("**/*", lambda route: route.continue_()
                  if urlsplit(route.request.url).hostname=="127.0.0.1" else route.abort())
    page = context.pages[0]
    page.set_default_timeout(9000)
    return context,page


def snapshot(page):
    page.wait_for_function("() => previewAt === studioEpoch && !studioRequest")
    payload = page.evaluate("""() => ({
      image: $('#studio-thermal').src,
      assets: artwork.objects.filter(o=>o.type==='image').map(o=>[o.image, o.mask||null]),
      types: artwork.objects.map(o=>o.type)
    })""")
    assert payload["image"].startswith("data:image/png;base64,")
    return payload


def mobile_artwork(playwright, executable, http, profile, directory):
    context,page=persistent_mobile(playwright,profile,executable)
    page.goto(http+"#studio")
    select_photo(page,"#studio-upload",directory/"Broken.jpg",error="Cannot decode this image")
    select_photo(page,"#studio-upload",directory/"Oversized.jpg",error="Cannot decode this image")
    photo=select_photo(page,"#studio-camera",directory/"Camera.JPG")
    assert photo["height"]>photo["width"], "EXIF rotation did not reach the authoritative raster"
    assert max(photo["source_width"],photo["source_height"])<=4096, "Editor received the oversized original"
    select_photo(page,"#studio-upload",directory/"Gallery.webp")
    select_photo(page,"#studio-upload",directory/"Transparent.png")
    if (directory/"Camera.HEIC").exists():
        select_photo(page,"#studio-upload",directory/"Camera.HEIC")
    page.locator("#studio-add-code").select_option("qr")
    page.get_by_label("Code content").fill("FMI EVENT CHECK")
    page.get_by_label("Code content").press("Tab")
    page.get_by_role("button",name="Stickers",exact=True).tap()
    expect(page.get_by_role("button",name="Hacker wolf",exact=True)).to_be_visible()
    capture(page,"physical-sticker-gallery.png")
    page.get_by_role("button",name="Hacker wolf",exact=True).tap()
    page.get_by_role("button", name="Deselect all").tap()
    page.get_by_role("button", name="Centre paper").tap()
    page.get_by_label("Tool",exact=True).select_option("line")
    page.locator("#studio-scroll").scroll_into_view_if_needed()
    point=page.locator("#studio-scroll").bounding_box()
    x,y=point["x"]+75,point["y"]+120
    touch=context.new_cdp_session(page)
    touch.send("Input.dispatchTouchEvent",{"type":"touchStart","touchPoints":[{"x":x,"y":y}]})
    for dx in (12,24,36,48):
        touch.send("Input.dispatchTouchEvent",{"type":"touchMove","touchPoints":[{"x":x+dx,"y":y+dx/3}]})
    touch.send("Input.dispatchTouchEvent",{"type":"touchEnd","touchPoints":[]})
    page.wait_for_function("() => activeObject()?.type==='drawing'")
    page.get_by_label("Tool",exact=True).select_option("select")
    page.get_by_label("Multi-select").check()
    page.locator("#studio-layers button").nth(1).tap()
    expect(page.locator("#studio-selected-count")).to_have_text("2 selected")
    page.get_by_role("button",name="Group",exact=True).tap()
    assert page.evaluate("Boolean(artwork.objects.at(-1).group)")
    page.get_by_role("button",name="Rotate 90°").tap()
    assert page.evaluate("artwork.objects.at(-1).rotation===90")
    before=page.evaluate("studioStage.scaleX()")
    page.get_by_role("button",name="Fullscreen",exact=True).tap()
    expect(page.get_by_role("button",name="Exit fullscreen")).to_be_visible()
    page.get_by_role("button",name="Layers & properties").tap()
    expect(page.locator("#studio-side-panel")).to_be_visible()
    page.get_by_role("button",name="Layers & properties").tap()
    expect(page.locator("#studio-side-panel")).to_be_hidden()
    assert abs(page.evaluate("studioStage.scaleX()")-before)<0.01
    capture(page,"physical-mobile-fullscreen.png")
    box=page.locator("#studio-scroll").bounding_box()
    assert box["height"]>430,box
    page.get_by_role("button",name="Exit fullscreen").tap()
    page.get_by_role("button",name="Ungroup",exact=True).tap()
    assert page.evaluate("!artwork.objects.at(-1).group")
    page.get_by_role("button",name="Group",exact=True).tap()
    page.get_by_role("button",name="Done",exact=True).tap()
    expect(page.get_by_label("Multi-select")).not_to_be_checked()
    initial=snapshot(page)
    assert len(initial["assets"])>=3 and any(mask for _,mask in initial["assets"])
    assert {"qr","sticker","drawing"}.issubset(initial["types"])
    page.locator("#studio-templates").evaluate("item=>item.open=true")
    expect(page.locator('[data-draft-tools="studio"] p')).to_contain_text("Draft saved")
    page.get_by_role("link",name="Receipt Designer").tap()
    page.get_by_role("link",name="Meme Studio").tap()
    assert snapshot(page)==initial
    page.reload()
    page.locator("#studio-templates").evaluate("item=>item.open=true")
    page.get_by_role("button",name="Restore draft").tap()
    expect(page.locator('[data-draft-tools="studio"] p')).to_contain_text("Draft restored")
    assert snapshot(page)==initial
    context.close()
    return initial


def reopened(playwright, executable, profile, http, initial):
    context,page=persistent_mobile(playwright,profile,executable)
    page.goto(http+"#studio")
    page.locator("#studio-templates").evaluate("item=>item.open=true")
    page.get_by_role("button",name="Restore draft").tap()
    expect(page.locator('[data-draft-tools="studio"] p')).to_contain_text("Draft restored")
    assert snapshot(page)==initial
    assert page.evaluate("artwork.objects.some(item=>item.group)")
    # A damaged/partial record must remain available and must not replace the design.
    page.evaluate("""async () => {
        await draftTransaction('studio', record=>{
         const photo=record.data.objects.find(item=>item.type==='image');
         photo.image=photo.image.slice(0,80)+photo.image.slice(-4);
         return {...record};
        });
    }""")
    page.reload()
    page.locator("#studio-templates").evaluate("item=>item.open=true")
    page.get_by_role("button",name="Restore draft").tap()
    expect(page.locator('[data-draft-tools="studio"] p')).to_contain_text("Saved draft kept")
    expect(page.get_by_role("button",name="Restore draft")).to_be_visible()
    assert page.evaluate("artwork.objects.length===0")
    context.close()


def administrator(browser, https, directory):
    context,page,blocked,errors=local_browser(browser, ignore_https_errors=True,
       viewport={"width":1280,"height":980},extra_http_headers={"X-Forwarded-Proto":"https"})
    page.goto(https+"#studio")
    select_photo(page,"#studio-upload",directory/"Gallery.webp")
    page.get_by_role("link",name="Settings").click()
    page.locator("#token").fill("print-pet-test")
    page.get_by_role("button",name="Unlock / remember this browser").click()
    expect(page.get_by_role("heading",name="Printer diagnostics")).to_be_visible()
    leds=page.locator("#led-card")
    expect(leds).to_be_visible()
    expect(leds.locator(".led-row")).to_have_count(len(app.led_strip.MODES))
    leds.get_by_label("Ready effect").select_option("aurora")
    expect(leds.get_by_label("Ready colour")).to_be_disabled()
    leds.get_by_label("Printing colour").fill("#ff8800")
    leds.get_by_label("LED brightness").fill("40")
    expect(page.locator("#led-brightness")).to_have_text("40%")
    leds.get_by_role("button",name="Try Printing",exact=True).click()
    expect(page.locator("#flash")).to_contain_text("Showing for")
    assert app.led_strip.read_preview()["colour"]=="#ff8800"
    leds.get_by_role("button",name="Save LED settings").click()
    expect(page.locator("#flash")).to_contain_text("LED settings saved")
    saved=json.loads((directory/"config.json").read_text())["leds"]
    assert saved["brightness"]==.4 and saved["states"]["idle"]["effect"]=="aurora",saved
    leds.scroll_into_view_if_needed()
    capture(page,"physical-leds.png")
    page.locator("#queue-panel summary").click()
    page.get_by_role("button",name="Pause dispatch").click()
    expect(page.get_by_role("button",name="Resume dispatch")).to_be_visible()
    page.locator("#calibration-centre summary").click()
    page.get_by_role("button",name="Print QR calibration").click()
    expect(page.locator("#flash")).to_contain_text("queued")
    page.get_by_role("button",name="Refresh queue").click()
    expect(page.locator("#queue-jobs")).to_contain_text("Waiting 1")
    page.locator("#queue-panel").scroll_into_view_if_needed()
    capture(page,"physical-queue.png")
    page.get_by_role("button",name="Cancel job", exact=False).click()
    expect(page.locator("#queue-jobs")).to_contain_text("Cancelled")
    page.get_by_role("button",name="Clear completed entries").click()
    expect(page.locator("#queue-jobs")).not_to_contain_text("Cancelled")
    page.get_by_role("button",name="Resume dispatch").click()
    page.locator("#service-panel summary").click()
    expect(page.get_by_role("button",name="Restart Print Station",exact=True)).to_be_disabled()
    health={"restart_configured":True,"services":{
        name:{"LoadState":"loaded","ActiveState":"active","SubState":"running","InvocationID":"old"}
        for name in app.station_services.SERVICES}}
    def restart(target):
        health["services"][target]["InvocationID"]="new"
    with patch.object(app.station_services,"health",return_value=health),patch.object(app.station_services,"restart",side_effect=restart):
        page.get_by_role("button",name="Refresh service health").click()
        page.once("dialog",lambda dialog:dialog.accept())
        page.get_by_role("button",name="Restart Print Pet display").click()
        expect(page.locator("#service-state")).to_contain_text("Restart verified",timeout=10000)
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def main():
    executable=os.environ.get("FMI_CHROMIUM")
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as playwright:
        directory=Path(temp)
        fixtures(directory)
        cert,key=directory/"cert",directory/"key"
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=127.0.0.1",
                        "-keyout",str(key),"-out",str(cert)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert,key)
        conf=dict(app.DEFAULT,dry_run=True,admin_token="print-pet-test",global_min_interval_seconds=0,max_images_per_receipt=8)
        with patch.object(receipt_store,"DB", directory/"receipts.sqlite3"),patch.object(app,"jobs",queue.Queue(8)), \
             patch.object(app,"PRINTER_RECOVERY_PATH",directory/"recover"), \
             patch.object(app.Handler,"config_path",directory/"config.json"), \
             patch.object(app.led_strip,"PREVIEW",directory/"led_preview.json"), \
             patch.object(app.station_services,"POLICY",directory/"no-restart-rule"):
            guest=server_at(conf)
            admin=server_at(conf,tls=tls)
            try:
                port=guest.server_port
                http=f"http://127.0.0.1:{port}/"
                profile=directory/"chromium-profile"
                design=mobile_artwork(playwright,executable,http,profile,directory)
                close(guest)
                receipt_store.abandon_interrupted_jobs()
                guest=server_at(conf,port=port)
                reopened(playwright,executable,profile,http,design)
                browser=playwright.chromium.launch(executable_path=executable,args=["--no-sandbox"])
                administrator(browser,f"https://127.0.0.1:{admin.server_port}/",directory)
                browser.close()
            finally:
                close(guest)
                close(admin)
    print("Physical follow-up browser checks passed (file chooser, persistent artwork, fullscreen and admin queue)")


if __name__=="__main__":
    main()
