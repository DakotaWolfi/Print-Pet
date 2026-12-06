"""Actual desktop and touchscreen workflows, with external traffic blocked."""
import io
import json
import os
from pathlib import Path
import queue
import shutil
import ssl
import subprocess
import tempfile
from urllib.parse import urlsplit
from unittest.mock import patch

from PIL import Image, ImageDraw
from playwright.sync_api import expect, sync_playwright

from browser_creative import serve
import app
import receipt_store


def local_browser(browser, **settings):
    context = browser.new_context(**settings)
    blocked = []

    def route(request_route):
        if urlsplit(request_route.request.url).hostname in ("127.0.0.1", "localhost"):
            request_route.continue_()
        else:
            blocked.append(request_route.request.url)
            request_route.abort()

    context.route("**/*", route)
    page = context.new_page()
    page.set_default_timeout(7000)
    errors = []
    page.on("pageerror", lambda err: errors.append(str(err)))
    return context, page, blocked, errors


def mascot():
    # Simple synthetic photo used for offline editing and the release screenshots.
    im = Image.new("RGB", (560, 440), "#d6c1a3")
    pen = ImageDraw.Draw(im)
    for y in range(im.height):
        shade = int(188 + 34*y/im.height)
        pen.line((0,y,im.width,y), fill=(shade,min(255,shade+9),min(255,shade+15)))
    pen.ellipse((39, 12, 494, 420), fill="#eef1ed")
    pen.polygon([(136,115),(143,28),(215,88),(343,88),(430,30),(423,154),(459,215),
                 (360,283),(285,365),(205,292),(100,221)], fill="#3a3d43")
    pen.polygon([(117,176),(218,173),(280,254),(340,170),(441,176),(393,251),(285,338),(171,247)],fill="#fbf7ee")
    pen.ellipse((181,156,222,184),fill="#000000")
    pen.ellipse((334,156,375,184),fill="#000000")
    pen.polygon([(252,253),(308,253),(280,278)],fill="#000000")
    pen.arc((239,266,321,316),0,180,fill="#121212",width=5)
    data=io.BytesIO();im.save(data,format="PNG")
    return {"name":"lab-wolf.png","mimeType":"image/png","buffer":data.getvalue()}


def capture(page, name):
    target = os.environ.get("FMI_SCREENSHOTS")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / name), animations="disabled")


def crop_photo(page, file_input):
    file_input.set_input_files(mascot())
    expect(page.locator("#thermal-preview")).to_be_visible()
    original = page.locator("#thermal-preview").get_attribute("src")
    canvas = page.locator("#crop-canvas")
    canvas.scroll_into_view_if_needed()
    handle = page.evaluate("""() => {
      const b=cropEditor.canvas.getBoundingClientRect(),l=cropEditor.layout;
      return [b.x+l.left*b.width/cropEditor.canvas.width,
              b.y+l.top*b.height/cropEditor.canvas.height];
    }""")
    page.mouse.move(*handle)
    page.mouse.down()
    page.mouse.move(handle[0]+36,handle[1]+28,steps=8)
    page.mouse.up()
    page.wait_for_function("() => editing.options.left > 0.05 && editing.options.top > 0.05")
    expect(page.locator("#thermal-preview")).to_have_attribute("src", original)
    page.wait_for_function("(previous) => $('#thermal-preview').src !== previous", arg=original)
    cropped = page.locator("#thermal-preview").get_attribute("src")

    delayed = []
    def intercept(route):
        if not delayed:
            delayed.append(route)
        else:
            route.continue_()

    page.route("**/api/image/prepare", intercept)
    slider = page.get_by_label("Brightness", exact=True)
    slider.focus()
    for _ in range(8):
        slider.press("ArrowRight")
    page.wait_for_timeout(250)
    assert delayed
    for _ in range(5):
        slider.press("ArrowLeft")
    expect(page.locator("#thermal-preview")).to_have_attribute("src", cropped)
    delayed[0].continue_()
    page.unroute("**/api/image/prepare", intercept)
    page.wait_for_function("() => editing.finished !== null")
    expect(page.locator("#thermal-preview")).to_be_visible()

    page.route("**/api/image/prepare",lambda route:route.fulfill(status=503,json={"error":"Preview test failure"}))
    current = page.locator("#thermal-preview").get_attribute("src")
    slider.press("ArrowRight")
    expect(page.locator("#image-preview-status")).to_have_text("Preview test failure")
    expect(page.locator("#thermal-preview")).to_have_attribute("src", current)
    page.unroute("**/api/image/prepare")
    page.get_by_role("button", name="Retry preview").click()
    page.wait_for_function("() => editing.finished !== null")
    page.get_by_label("Flip horizontally").check()
    page.get_by_role("button", name="Rotate right").click()
    page.locator("#image-undo").click()
    expect(page.locator("#rotation-value")).to_have_text("0°")
    page.locator("#image-redo").click()
    expect(page.locator("#rotation-value")).to_have_text("90°")
    page.get_by_role("button", name="Reset edits", exact=True).click()
    page.get_by_label("Crop shape").select_option("1.5")
    page.wait_for_function("() => editing.finished!==null")
    capture(page,"creative-freedom-crop.png")
    page.get_by_role("button",name="Apply image",exact=True).click()
    expect(page.get_by_role("dialog")).to_be_hidden()


def mouse_position(page, kind="position"):
    return page.evaluate("""kind => {
       const bounds=$('#studio-stage').getBoundingClientRect();
       const node=studioNodes.get(selected);
       const point=kind==='resize'?studioTransformer.findOne('.bottom-right').getAbsolutePosition():node.getAbsolutePosition();
       return [point.x+bounds.x,point.y+bounds.y];
    }""",kind)


def drag(page, x, y, *, kind="position"):
    start=mouse_position(page,kind)
    page.mouse.move(*start);page.mouse.down();page.mouse.move(start[0]+x,start[1]+y,steps=10);page.mouse.up()


def move_object(page, x, y):
    current = page.evaluate("() => [activeObject().x,activeObject().y,studioStage.scaleX()]")
    drag(page,(x-current[0])*current[2],(y-current[1])*current[2])


def desktop(browser,url):
    context,page,blocked,errors=local_browser(browser,viewport={"width":1280,"height":1050})
    page.goto(url+"#studio")
    expect(page.get_by_role("heading",name="Meme Studio")).to_be_visible()
    crop_photo(page,page.locator("#studio-upload"))
    expect(page.locator("#studio-layers button")).to_have_count(1)
    origin=page.evaluate("activeObject().x")
    drag(page,-90,47)
    assert page.evaluate("activeObject().x")<origin-25, page.evaluate(
        "() => ({origin: $('#studio-render').textContent, item: {x:activeObject().x,y:activeObject().y,w:activeObject().w,h:activeObject().h,rotation:activeObject().rotation}})")
    old=page.evaluate("activeObject().w")
    drag(page,80,55,kind="resize")
    assert page.evaluate("activeObject().w")>old
    page.locator("#studio-rotate").click()
    assert page.evaluate("activeObject().rotation")==90
    page.locator("#studio-undo").click()
    assert page.evaluate("activeObject().rotation")==0

    page.locator("#studio-add-text").click()
    page.locator("#studio-properties textarea").fill("WOLF LAB • LEVEL 4")
    page.locator("#studio-properties textarea").press("Tab")
    page.get_by_label("Opaque background").check()
    page.locator("#studio-add-stamp").click()
    page.get_by_role("button",name="To back").click()
    assert page.evaluate("artwork.objects[0].type")=="stamp"
    page.get_by_role("button",name="To front").click()
    assert page.evaluate("artwork.objects.at(-1).type")=="stamp"
    drag(page,15,67)
    page.locator("#studio-add-code").select_option("qr")
    data=page.get_by_label("Code content")
    data.fill("A"*350)
    expect(page.locator("#studio-object-warning")).to_contain_text("over capacity")
    data.fill("LAB ACCESS")
    data.press("Tab")
    move_object(page,136,360)
    page.locator("#studio-add-code").select_option("qr")
    page.get_by_label("Code content").fill("RECIPE")
    page.get_by_label("Code content").press("Tab")
    move_object(page,374,360)
    page.wait_for_function("() => previewAt === studioEpoch")
    assert not page.evaluate("Object.values(studioWarnings)"), page.evaluate("Object.values(studioWarnings)")
    assert page.evaluate("studioLength()")>245
    assert page.evaluate("() => artwork.objects.some(o => o.type==='stamp' && collisions(o)>0)")
    before_toggle=page.evaluate("JSON.stringify(artwork)")
    page.get_by_text("Paper and positioning",exact=True).click()
    page.get_by_label("Prevent overlap").check()
    assert page.evaluate("JSON.stringify(artwork)")==before_toggle
    page.get_by_label("Prevent overlap").uncheck()
    page.get_by_text("Paper and positioning",exact=True).click()
    page.locator("#studio-layer-actions [data-layer=back]").click()
    page.locator("#studio-undo").click()
    expect(page.locator("#studio-layers button")).to_have_count(5)

    page.locator("#studio-templates summary").click()
    page.get_by_label("Artwork name").fill("Wolf Lab")
    page.get_by_label("Artwork name").press("Tab")
    page.locator("#studio-save").click()
    draft=page.evaluate("JSON.stringify(artwork)")
    page.locator("#studio-remove").click()
    expect(page.locator("#studio-layers button")).to_have_count(4)
    page.locator("#studio-load").click()
    assert json.loads(page.evaluate("JSON.stringify(artwork)"))["title"]==json.loads(draft)["title"]
    expect(page.locator("#studio-layers button")).to_have_count(5)
    with page.expect_download() as exported:
        page.locator("#studio-export").click()
    with tempfile.TemporaryDirectory() as tmp:
        file=Path(tmp)/"studio-round-trip.json"
        exported.value.save_as(file)
        page.locator("#studio-import").set_input_files(file)
    expect(page.locator("#flash")).to_contain_text("template imported")
    expect(page.locator("#studio-layers button")).to_have_count(5)
    page.locator("#studio-templates summary").click()
    page.locator("#studio-layers button").filter(has_text="Warning stamp").click()
    page.wait_for_function("() => previewAt === studioEpoch")
    page.evaluate("window.scrollTo(0,0)")
    capture(page,"creative-freedom-meme-studio.png")
    page.locator("#studio-clean").click()
    expect(page.locator("#studio-thermal")).to_be_visible()
    expect(page.locator("#studio-render")).to_have_text("Thermal preview ready")
    page.locator("#studio-print").click()
    expect(page.locator("#flash")).to_contain_text("Artwork queued")
    page.locator("#studio-clean").click()

    page.get_by_role("link",name="Receipt Designer").click()
    page.locator("#add-line").click()
    row=page.locator("#lines .line-editor").last
    row.get_by_label("Element").select_option("columns")
    row.get_by_label("First column").fill("1")
    row.get_by_label("Second column").fill("Lab test")
    row.get_by_label("Third column (optional)").fill("Passed")
    first=page.locator("#lines .line-editor").first.get_by_role("button",name="Drag to reorder block")
    last=row.get_by_role("button",name="Drag to reorder block")
    first.scroll_into_view_if_needed();a=first.bounding_box();b=last.bounding_box()
    page.mouse.move(a["x"]+a["width"]/2,a["y"]+a["height"]/2)
    page.mouse.down();page.mouse.move(b["x"]+15,b["y"]+7,steps=18);page.mouse.up()
    expect(page.locator("#lines .line-editor").first.get_by_label("Element")).not_to_have_value("heading")
    page.evaluate("window.scrollTo(0,0)")
    capture(page,"creative-freedom-receipt-designer.png")
    page.once("dialog",lambda dialog:dialog.accept())
    page.locator("#open-studio").click()
    expect(page.locator("#flash")).to_contain_text("editable layers")
    assert page.evaluate("artwork.objects.some(o=>o.text==='Lab test')")
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def mobile(browser,url):
    context,page,blocked,errors=local_browser(browser,viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
    page.goto(url+"#studio")
    page.locator("#studio-add-text").tap()
    page.locator("#studio-stage").scroll_into_view_if_needed()
    x,y=mouse_position(page)
    client=context.new_cdp_session(page)
    def touch(phase, points):
        client.send("Input.dispatchTouchEvent",{"type":phase,"touchPoints":points})
    old=page.evaluate("activeObject().x")
    touch("touchStart",[{"x":x,"y":y}])
    for delta in range(8,57,8):touch("touchMove",[{"x":x-delta,"y":y+delta/3}])
    touch("touchEnd",[])
    page.wait_for_function("(old)=>activeObject().x<old-15",arg=old)
    page.locator("#studio-clean").tap()
    expect(page.locator("#studio-thermal")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth===innerWidth")
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def long_paper(browser, url):
    context,page,blocked,errors=local_browser(browser,viewport={"width":1280,"height":960})
    page.goto(url+"#studio")
    expect(page.get_by_label("Automatic paper length")).to_be_checked()
    page.locator("#studio-add-text").click()
    viewport=page.locator("#studio-scroll")
    viewport.scroll_into_view_if_needed()
    x,y=mouse_position(page)
    top,bottom=page.evaluate("""() => {
        const rect=$('#studio-scroll').getBoundingClientRect();
        return [Math.max(rect.top,0)+8, Math.min(rect.bottom,innerHeight)-8];
    }""")
    original=page.evaluate("() => [activeObject().w,activeObject().h,studioStage.scaleY()]")
    page.mouse.move(x,y)
    page.mouse.down()
    page.mouse.move(x,bottom,steps=8)
    page.wait_for_function("() => studioDrag?.node.y()>5000",timeout=15000)
    downward=viewport.evaluate("(el) => el.scrollTop")
    assert downward>3500
    # The same gesture must scroll upward and then return to the long end.
    page.mouse.move(x,top,steps=8)
    page.wait_for_function("(previous) => $('#studio-scroll').scrollTop<previous-350",arg=downward)
    page.mouse.move(x,bottom,steps=8)
    page.wait_for_function("() => studioDrag?.node.y()>5200",timeout=15000)
    page.mouse.up()
    assert page.evaluate("activeObject().y")>5200
    assert page.evaluate("() => [activeObject().w,activeObject().h,studioStage.scaleY()]")==original
    assert page.evaluate("() => studioStage.height()<=$('#studio-scroll').clientHeight")
    assert page.evaluate("artwork.length")==0
    dropped=page.evaluate("JSON.stringify(activeObject())")
    content=page.evaluate("studioLength()")
    expect(page.locator("#studio-size")).to_contain_text("Max 1693.33 mm")

    field=page.get_by_label("Paper length (mm)")
    field.fill("1580")
    field.press("Tab")
    assert page.evaluate("studioLength()")==11197
    page.get_by_role("button",name="Extend paper").click()
    expect(field).to_have_value("1680.07")
    expect(page.locator("#studio-length-warning")).to_contain_text("Approaching")
    page.get_by_role("button",name="Extend paper").click()
    expect(field).to_have_value("1693.33")
    expect(page.get_by_role("button",name="Extend paper")).to_be_disabled()
    expect(page.locator("#studio-length-warning")).to_contain_text("Maximum print length reached")
    assert page.evaluate("JSON.stringify(activeObject())")==dropped

    page.get_by_label("Paper zoom").select_option("1.6")
    assert page.evaluate("studioLength()")==12000
    assert page.evaluate("JSON.stringify(activeObject())")==dropped
    page.get_by_role("button",name="Thermal preview").click()
    page.wait_for_function("() => previewAt===studioEpoch && $('#studio-thermal').naturalHeight===12000")
    page.get_by_role("button",name="Fit to content").click()
    assert page.evaluate("studioLength()")==content
    assert page.evaluate("JSON.stringify(activeObject())")==dropped
    page.get_by_role("button",name="Edit artwork").click()
    page.get_by_label("Automatic paper length").uncheck()
    assert page.evaluate("artwork.length")==content
    page.get_by_label("Paper zoom").select_option("1")
    viewport.scroll_into_view_if_needed()
    page.locator("#studio-layers button").click()
    x,y=mouse_position(page)
    page.mouse.move(x,y);page.mouse.down();page.mouse.move(x,y+80,steps=8);page.mouse.up()
    assert page.evaluate("studioLength()")==content
    assert page.evaluate("() => boxFor(activeObject()).bottom<=artwork.length+.501")
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def long_paper_touch(browser, url):
    context,page,blocked,errors=local_browser(browser,viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
    page.goto(url+"#studio")
    page.locator("#studio-add-text").tap()
    page.locator("#studio-scroll").scroll_into_view_if_needed()
    x,y=mouse_position(page)
    bottom=page.evaluate("() => Math.min(innerHeight,$('#studio-scroll').getBoundingClientRect().bottom)-8")
    client=context.new_cdp_session(page)
    client.send("Input.dispatchTouchEvent",{"type":"touchStart","touchPoints":[{"x":x,"y":y}]})
    for fraction in (.25,.5,.75,1):
        client.send("Input.dispatchTouchEvent",{"type":"touchMove","touchPoints":[{"x":x,"y":y+(bottom-y)*fraction}]})
    page.wait_for_function("() => studioDrag?.node.y()>1700",timeout=12000)
    client.send("Input.dispatchTouchEvent",{"type":"touchEnd","touchPoints":[]})
    assert page.evaluate("activeObject().y")>1700
    assert page.evaluate("artwork.length")==0
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def history(browser,url):
    context,page,blocked,errors=local_browser(browser,ignore_https_errors=True,
                                              extra_http_headers={"X-Forwarded-Proto":"https"})
    page.goto(url+"#history")
    page.locator("#history-token").fill("studio-test-password")
    page.get_by_role("button",name="Unlock history").click()
    expect(page.locator("#history-list")).to_contain_text("MEME STUDIO")
    page.get_by_role("button",name="Edit / Reprint").first.click()
    expect(page.locator("#studio-layers button")).to_have_count(5)
    assert page.evaluate("artwork.objects.some(o=>o.type==='image'&&o.image.length>50)")
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def main():
    executable=os.environ.get("FMI_CHROMIUM") or shutil.which("chromium")
    with tempfile.TemporaryDirectory() as temp,sync_playwright() as playwright:
        folder=Path(temp)
        crt,key=folder/"cert.pem",folder/"key.pem"
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=localhost",
                        "-keyout",str(key),"-out",str(crt)],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True)
        tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);tls.load_cert_chain(crt,key)
        with patch.object(receipt_store,"DB",folder/"history.sqlite3"),patch.object(app,"jobs",queue.Queue(8)), \
             patch.object(app,"PRINTER_RECOVERY_PATH",folder/"recovery"):
            conf=dict(app.DEFAULT,dry_run=True,global_min_interval_seconds=0,admin_token="studio-test-password")
            guest,admin=serve(conf),serve(conf,admin=True,tls=tls)
            conf["nfc_url"]=f"http://127.0.0.1:{guest.server_port}/"
            browser=playwright.chromium.launch(executable_path=executable,args=["--no-sandbox"])
            try:
                desktop(browser,conf["nfc_url"])
                mobile(browser,conf["nfc_url"])
                history(browser,f"https://127.0.0.1:{admin.server_port}/")
                long_paper(browser,conf["nfc_url"])
                long_paper_touch(browser,conf["nfc_url"])
            finally:
                browser.close()
                for server in (guest,admin):server.shutdown();server.server_close()
    print("Meme Studio desktop, touchscreen, long-paper, offline and history checks passed")


if __name__=="__main__":
    main()
