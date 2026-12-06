"""Actual desktop and touchscreen workflows, with external traffic blocked."""
import base64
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
    if kind=="resize":
        page.locator("#studio-scroll").scroll_into_view_if_needed()
        # Konva repaints its hit canvas on the next animation frame.
        page.wait_for_function("""() => {
          const handle=studioTransformer.findOne('.bottom-right');
          if(!handle)return false;
          const point=handle.getAbsolutePosition(),stage=$('#studio-stage');
          const box=stage.getBoundingClientRect();
          return stage.contains(document.elementFromPoint(box.left+point.x,box.top+point.y)) &&
            studioStage.getIntersection(point)===handle;
        }""")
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
    page.wait_for_function("() => previewAt===studioEpoch && !studioRequest")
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
    expect(page.get_by_label("Module size", exact=True)).to_have_value("4")
    expect(page.locator("#studio-qr-size")).to_contain_text("11.9 mm symbol, 16.4 mm including quiet zone")
    data=page.get_by_label("Code content")
    data.fill("A"*350)
    page.wait_for_function("() => activeObject().w>116")
    data.fill("LAB ACCESS")
    data.press("Tab")
    page.wait_for_function("() => activeObject().w===116")
    move_object(page,136,360)
    module=page.get_by_label("Module size", exact=True)
    module.fill("2")
    module.press("Tab")
    page.wait_for_function("() => activeObject().w===58")
    expect(page.locator("#studio-object-warning")).to_contain_text("Below 3 dots per module")
    expect(page.locator("#studio-qr-check")).to_contain_text("Digital raster decoded. Confirm by scanning the printed QR.")
    module.fill("4")
    module.press("Tab")
    page.wait_for_function("() => activeObject().w===116")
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
    expect(page.locator("#studio-size")).to_contain_text("Max 1693 mm")

    field=page.get_by_label("Paper length (mm)")
    expect(field).to_have_attribute("step", "1")
    expect(field).to_have_attribute("inputmode", "numeric")
    field.fill("1580.25")
    field.press("Tab")
    assert page.evaluate("artwork.length")==0
    field.fill("1580")
    field.press("Tab")
    assert page.evaluate("studioLength()")==11197
    page.get_by_role("button",name="Extend paper").click()
    expect(field).to_have_value("1680")
    expect(page.locator("#studio-length-warning")).to_contain_text("Approaching")
    page.get_by_role("button",name="Extend paper").click()
    expect(field).to_have_value("1693")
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
    assert page.evaluate("() => boxFor(activeObject()).bottom>artwork.length+8")
    page.get_by_role("button", name="Thermal preview").click()
    page.wait_for_function("length => previewAt===studioEpoch && $('#studio-thermal').naturalHeight===length",arg=content)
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
    page.get_by_label("Automatic paper length").uncheck()
    page.locator("#studio-layers button").tap()
    page.locator("#studio-scroll").scroll_into_view_if_needed()
    x,y=mouse_position(page)
    left=page.evaluate("() => $('#studio-scroll').getBoundingClientRect().left+6")
    client.send("Input.dispatchTouchEvent",{"type":"touchStart","touchPoints":[{"x":x,"y":y}]})
    for fraction in (.25,.5,.75,1):
        client.send("Input.dispatchTouchEvent",{"type":"touchMove","touchPoints":[{"x":x+(left-x)*fraction,"y":y}]})
    page.wait_for_function("() => studioDrag?.node.x()<0")
    client.send("Input.dispatchTouchEvent",{"type":"touchEnd","touchPoints":[]})
    assert page.evaluate("activeObject().x")<0
    page.locator("#studio-rotate").tap()
    assert page.evaluate("activeObject().rotation")==90
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def image_pixels(encoded):
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as source:
        return source.convert("RGBA")


def cutout(browser, url):
    context,page,blocked,errors=local_browser(browser,viewport={"width":1280,"height":960})
    page.goto(url+"#studio")
    page.locator("#studio-add-shape").select_option("rectangle")
    page.get_by_label("Filled").check()
    picture=Image.new("RGBA",(96,64),"white")
    picture.paste((250,249,251,255),(32,0,64,64))
    picture.paste((255,255,255,0),(64,0,80,64))
    picture.paste((0,0,0,93),(80,0,96,64))
    upload=io.BytesIO();picture.save(upload,"PNG")
    page.locator("#studio-upload").set_input_files({"name":"cutout.png","mimeType":"image/png","buffer":upload.getvalue()})
    remove=page.get_by_label("Remove white background")
    expect(remove).not_to_be_checked()
    visual=page.locator("#thermal-preview")
    expect(visual).to_be_visible()
    original=visual.get_attribute("src")
    remove.check()
    expect(visual).to_have_attribute("src",original)
    page.wait_for_function("() => editing.finished?.remove_white")
    page.get_by_role("slider",name="White-removal tolerance").fill("10")
    page.wait_for_function("() => editing.finished?.white_tolerance===10")
    assert [image_pixels(visual.get_attribute("src").split(",")[1]).getpixel((x,12))[3] for x in (12,40,70,90)]==[0,0,0,93]
    page.get_by_role("button",name="Apply image",exact=True).click()
    page.wait_for_function("() => previewAt===studioEpoch")
    photo=page.evaluate("activeObject()")
    assert photo["transparent"] and photo["white_tolerance"]==10
    thermal=lambda: image_pixels(page.locator("#studio-thermal").get_attribute("src").split(",")[1])
    point=(round(photo["x"]-photo["w"]/2+10),round(photo["y"]))
    assert thermal().getpixel(point)[0]==0  # filled rectangle behind the removed white

    page.get_by_label("Automatic paper length").uncheck()
    page.get_by_label("Paper length (mm)").fill("28")
    page.get_by_label("Paper length (mm)").press("Tab")
    page.get_by_text("Exact position, size and rotation").click()
    for label,value in (("Width in dots","720"),("Height in dots","260"),("Horizontal center (dots)","-460"),
                        ("Vertical center (dots)","-45"),("Rotation in degrees","35")):
        control=page.get_by_label(label,exact=True)
        control.fill(value);control.press("Tab")
    page.locator("#studio-layers button[data-off-paper]").click()
    assert page.evaluate("activeObject().x")==-460
    assert page.evaluate("activeObject().w")==720
    assert page.evaluate("activeObject().y")==-45
    viewport=page.locator("#studio-scroll")
    page.get_by_role("button",name="Show layer on canvas").click()
    viewport.scroll_into_view_if_needed()
    # The layer list pans the workspace so a completely off-paper item is draggable.
    drag(page,32,8)
    assert page.evaluate("activeObject().x")>-460 and page.evaluate("activeObject().x")<0

    page.locator("#studio-templates summary").click()
    page.locator("#studio-save").click()
    saved=page.evaluate("JSON.stringify(artwork)")
    page.locator("#studio-load").click()
    assert page.evaluate("artwork.objects")==json.loads(saved)["objects"]
    with page.expect_download() as exported:
        page.locator("#studio-export").click()
    with tempfile.TemporaryDirectory() as tmp:
        path=Path(tmp)/"cutout.json"
        exported.value.save_as(path)
        page.reload()
        page.locator("#studio-templates summary").click()
        page.locator("#studio-import").set_input_files(path)
    expect(page.locator("#flash")).to_contain_text("template imported")
    layer=page.locator("#studio-layers button[data-off-paper]")
    layer.click()
    assert page.evaluate("activeObject().mask")==photo["mask"]
    assert page.evaluate("activeObject().w")==720
    assert page.evaluate("activeObject().y")<0
    page.get_by_label("Automatic paper length").check()
    page.get_by_text("Exact position, size and rotation").click()
    page.get_by_label("Horizontal center (dots)").fill("300")
    page.get_by_label("Horizontal center (dots)").press("Tab")
    page.get_by_label("Vertical center (dots)").fill("130")
    page.get_by_label("Vertical center (dots)").press("Tab")
    assert page.evaluate("studioLength()")>198

    page.get_by_role("button",name="Edit image",exact=True).click()
    expect(remove).to_be_checked()
    page.wait_for_function("() => editing.finished?.mask")
    remove.uncheck()
    page.wait_for_function("() => editing.finished?.remove_white===false")
    restored=image_pixels(visual.get_attribute("src").split(",")[1])
    assert [restored.getpixel((x,12))[3] for x in (12,40,70,90)]==[255,255,0,93]
    page.locator("#image-undo").click()
    expect(remove).to_be_checked()
    page.wait_for_function("() => editing.finished?.remove_white")
    page.get_by_role("button",name="Apply image",exact=True).click()
    page.locator("#studio-print").click()
    expect(page.locator("#flash")).to_contain_text("Artwork queued")
    assert not blocked,blocked
    assert not errors,errors
    context.close()
    return photo["mask"]


def precision(browser,url,touch=False):
    context,page,blocked,errors=local_browser(browser,viewport={"width":390,"height":844} if touch else {"width":1280,"height":1000},
                                              is_mobile=touch,has_touch=touch)
    page.goto(url+"#studio")
    page.locator("#studio-add-shape").select_option("rectangle")
    viewport=page.locator("#studio-scroll")
    snap=page.get_by_label("Snap to edges and centres")
    snap.uncheck()
    initial=page.evaluate("({x:artwork.width/2,y:150,w:80,h:60})")
    client=context.new_cdp_session(page) if touch else None

    def origin():
        return page.evaluate("""() => {
          const v=$('#studio-scroll'),p=$('#studio-paper').getBoundingClientRect(),r=v.getBoundingClientRect();
          return [p.x-r.x,p.y-r.y,v.scrollLeft,v.scrollTop];
        }""")

    for zoom in ("0.4","0.6","1","1.6"):
        page.get_by_label("Paper zoom").select_option(zoom)
        page.evaluate("item => studioChange(activeObject(),item)",initial)
        page.get_by_role("button",name="Centre paper").click()
        viewport.scroll_into_view_if_needed()
        baseline=origin()
        x,y=mouse_position(page)
        if touch:
            client.send("Input.dispatchTouchEvent",{"type":"touchStart","touchPoints":[{"x":x,"y":y}]})
            for dx,dy in [(8,10),(18,17),(26,22)]:
                client.send("Input.dispatchTouchEvent",{"type":"touchMove","touchPoints":[{"x":x+dx,"y":y+dy}]})
            assert origin()==baseline
            client.send("Input.dispatchTouchEvent",{"type":"touchEnd","touchPoints":[]})
        else:
            page.mouse.move(x,y);page.mouse.down();page.mouse.move(x+26,y+22,steps=6)
            assert origin()==baseline
            page.mouse.up()
        page.wait_for_function("x => activeObject().x>x+5",arg=initial["x"])
        assert origin()==baseline
        page.locator("#studio-rotate").click()
        page.locator("#studio-layers button").click()
        assert origin()==baseline

    if not touch:
        page.get_by_label("Automatic paper length").uncheck()
        length=page.get_by_label("Paper length (mm)")
        length.fill("90");length.press("Tab")
        snap.check()
        assert page.evaluate("""() => {
            const item=activeObject(), h=studioLength(), width=artwork.width;
            const distance=3/studioStage.scaleX();
            return [[0,0],[width,0],[0,h],[width,h]].every(([x,y])=>{
                const result=snapMove({...item,rotation:0,x:x+(x?-1:1)*(item.w/2+distance),
                    y:y+(y?-1:1)*(item.h/2+distance)},h,false);
                return result.guides.x===x&&result.guides.y===y;
            });
        }""")
        for zoom in ("0.4","0.6","1"):
            page.get_by_label("Paper zoom").select_option(zoom)
            page.get_by_role("button",name="Centre paper").click()
            viewport.scroll_into_view_if_needed()
            page.evaluate("item => studioChange(activeObject(),{...item,rotation:0,x:200})",initial)
            scale=page.evaluate("studioStage.scaleX()")
            move_object(page,40+4/scale,150)
            assert page.evaluate("activeObject().x")==40
            move_object(page,initial["x"]+4/scale,150)
            assert page.evaluate("activeObject().x")==initial["x"]
            page.keyboard.down("Alt")
            move_object(page,initial["x"]+4/scale,150)
            page.keyboard.up("Alt")
            assert page.evaluate("activeObject().x")>initial["x"]+1
        page.evaluate("item => studioChange(activeObject(),{...item,rotation:0,x:120})",initial)
        scale=page.evaluate("studioStage.scaleX()")
        # Resize the lower-right anchor near the paper's horizontal centre.
        drag(page,(initial["x"]-160)*scale-4,12,kind="resize")
        assert abs(page.evaluate("boxFor(activeObject()).right")-initial["x"])<=1

        x,y=mouse_position(page)
        edge=page.evaluate("() => Math.min(innerHeight,$('#studio-scroll').getBoundingClientRect().bottom)-8")
        page.mouse.move(x,y);page.mouse.down();page.mouse.move(x,edge,steps=6)
        before=origin()[3]
        page.wait_for_function("before => $('#studio-scroll').scrollTop>before+40",arg=before)
        page.mouse.move(x,y)
        stopped=origin()[3]
        page.wait_for_timeout(160)
        assert origin()[3]==stopped
        page.mouse.up()
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def tall_photo_and_replacement(browser,url):
    context,page,blocked,errors=local_browser(browser,viewport={"width":1280,"height":1000})
    page.goto(url+"#studio")
    tall=Image.linear_gradient("L").resize((104,1921))
    tall.paste(0,(0,1918,104,1921))
    buffer=io.BytesIO();tall.save(buffer,"PNG")
    page.locator("#studio-upload").set_input_files({"name":"tall.png","mimeType":"image/png","buffer":buffer.getvalue()})
    expect(page.locator("#thermal-preview")).to_be_visible()
    photo_zoom=page.get_by_label("Image preview zoom")
    photo_zoom.select_option("dots")
    page.wait_for_function("() => $('#thermal-preview').getBoundingClientRect().height===1921")
    page.evaluate("() => {const p=$('#image-preview-paper');p.scrollTop=p.scrollHeight;}")
    assert page.evaluate("() => $('#image-preview-paper').scrollTop>1000")
    photo_zoom.select_option("view")
    page.wait_for_function("() => $('#thermal-preview').getBoundingClientRect().height <= $('#image-preview-paper').clientHeight+.05")
    preview=page.locator("#thermal-preview").get_attribute("src").split(",")[1]
    page.get_by_role("button",name="Apply image",exact=True).click()
    page.wait_for_function("() => previewAt===studioEpoch")
    assert page.evaluate("activeObject().image")==preview
    assert page.evaluate("[activeObject().w,activeObject().h,activeObject().dither]")==[104,1921,"diffusion"]
    page.get_by_role("button",name="Thermal preview").click()
    preview_zoom=page.get_by_label("Preview zoom",exact=True)
    preview_zoom.select_option("dots")
    thermal=page.locator("#studio-thermal")
    expect(thermal).to_be_visible()
    page.wait_for_function("() => $('#studio-thermal').getBoundingClientRect().height===$('#studio-thermal').naturalHeight")
    page.evaluate("() => {const p=$('#studio-scroll');p.scrollTop=p.scrollHeight;}")
    assert page.evaluate("() => $('#studio-scroll').scrollTop>1000")
    preview_zoom.select_option("view")
    page.wait_for_function("() => $('#studio-thermal').getBoundingClientRect().height < $('#studio-scroll').clientHeight")
    page.get_by_role("button",name="Edit artwork").click()

    page.locator("#studio-duplicate").click()
    page.locator("#studio-rotate").click()
    before=page.evaluate("() => {const {id,x,y,w,h,rotation}=activeObject();return {id,x,y,w,h,rotation};}")
    data=io.BytesIO();Image.new("RGB",(400,100),(109,109,109)).save(data,"JPEG")
    with page.expect_file_chooser() as chooser:
        page.get_by_role("button",name="Replace image").click()
    chooser.value.set_files({"name":"wide.jpg","mimeType":"image/jpeg","buffer":data.getvalue()})
    expect(page.get_by_label("Placement in existing bounds")).to_have_value("contain")
    page.wait_for_function("() => editing.finished && editing.finished.width===104")
    assert page.evaluate("editing.finished.height")==26
    page.get_by_label("Dithering",exact=True).select_option("sierra_lite")
    page.wait_for_function("() => editing.finished?.dither==='sierra_lite'")
    page.get_by_role("button",name="Apply image",exact=True).click()
    page.wait_for_function("() => previewAt===studioEpoch")
    after=page.evaluate("activeObject()")
    assert {key:after[key] for key in before}==before
    assert page.evaluate("artwork.objects.at(-1).id")==before["id"]
    assert (after["image_fit"],after["dither"])==("contain","sierra_lite")
    assert image_pixels(after["image"]).size==(104,26)
    page.get_by_role("button",name="Edit image",exact=True).click()
    expect(page.get_by_label("Dithering",exact=True)).to_have_value("sierra_lite")
    page.get_by_label("Placement in existing bounds").select_option("fill")
    page.wait_for_function("() => editing.finished && editing.finished.height===1921")
    assert page.evaluate("editing.finished.width")==104
    page.get_by_role("button",name="Cancel",exact=True).click()
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def creative_playground(browser, url):
    context,page,blocked,errors=local_browser(browser,viewport={"width":1280,"height":980})
    page.goto(url+"#studio")
    page.locator("#studio-templates summary").click()
    page.get_by_role("button",name="Unauthorized AWOO warning").click()
    page.locator("#studio-templates summary").click()
    layers=page.locator("#studio-layers button")
    expect(layers).to_have_count(2)
    layers.first.click()
    layers.last.click(modifiers=["Shift"])
    assert page.evaluate("studioSelection.size")==2
    page.locator("#studio-selection-tools summary").click()
    page.get_by_role("button",name="Group",exact=True).click()
    assert page.evaluate("artwork.objects[0].group===artwork.objects[1].group")
    page.locator("#studio-scroll").scroll_into_view_if_needed()
    before=page.evaluate("artwork.objects.map(({x,y,w})=>[x,y,w])")
    drag(page,35,15)
    moved=page.evaluate("artwork.objects.map(({x,y,w})=>[x,y,w])")
    assert moved[0][0]!=before[0][0] and round(moved[0][0]-before[0][0],2)==round(moved[1][0]-before[1][0],2)
    drag(page,-40,-20,kind="resize")
    page.wait_for_function("before=>artwork.objects[0].w!==before[0][2]",arg=before)
    page.locator("#studio-rotate").click()
    assert page.evaluate("artwork.objects.every(item=>item.rotation===90)")
    page.locator("#studio-lock").click()
    assert page.evaluate("studioTransformer.nodes().length===0")
    page.locator("#studio-hide").click()
    page.wait_for_function("() => previewAt===studioEpoch && studioTiles.size===0")
    assert page.evaluate("artwork.objects.every(item=>item.hidden&&item.locked)")
    page.locator("#studio-hide").click()
    page.locator("#studio-lock").click()
    page.locator("#studio-member").click()
    assert page.evaluate("studioSelection.size")==1
    page.get_by_label("Layer name",exact=True).fill("Renamed layer")
    page.get_by_label("Layer name",exact=True).press("Tab")
    expect(layers.filter(has_text="Renamed layer")).to_be_visible()
    page.locator("#studio-ungroup").click()
    assert page.evaluate("artwork.objects.every(item=>!item.group)")
    page.locator("#studio-undo").click()
    assert page.evaluate("artwork.objects.every(item=>Boolean(item.group))")

    page.locator("#studio-deselect").click()
    page.get_by_role("button",name="Stickers",exact=True).click()
    page.get_by_role("button",name="Wolf paw").click()
    assert page.evaluate("activeObject().type")== "sticker"
    page.get_by_label("Tool",exact=True).select_option("black")
    page.evaluate("() => {centerStudioPaper(); window.scrollTo(0,0)}")
    page.locator("#studio-scroll").scroll_into_view_if_needed()
    x,y=page.evaluate("() => {const r=$('#studio-paper').getBoundingClientRect();return [r.x+35,r.y+140]}")
    page.mouse.move(x,y);page.mouse.down();page.mouse.move(x+85,y+33,steps=12);page.mouse.up()
    assert page.evaluate("activeObject().strokes[0].mode")== "black"
    page.get_by_label("Tool",exact=True).select_option("erase")
    page.locator("#studio-scroll").scroll_into_view_if_needed()
    x,y=mouse_position(page)
    page.mouse.click(x,y)
    assert page.evaluate("activeObject().strokes.at(-1).mode")== "erase"
    page.get_by_label("Tool",exact=True).select_option("select")
    page.locator("#studio-duplicate").click()
    page.locator("#studio-rotate").click()
    assert page.evaluate("activeObject().rotation")==90

    page.get_by_role("button",name="Fullscreen",exact=True).click()
    expect(page.get_by_role("button",name="Exit fullscreen")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_role("button",name="Fullscreen",exact=True)).to_be_visible()
    page.locator("#studio-templates summary").click()
    page.wait_for_function("() => previewAt===studioEpoch")
    with page.expect_download() as png:
        page.get_by_role("button",name="Export thermal PNG").click()
    with Image.open(png.value.path()) as exported:
        image=page.locator("#studio-thermal").get_attribute("src").split(",",1)[1]
        assert exported.convert("1").tobytes()==image_pixels(image).convert("1").tobytes()
    with page.expect_download() as shared:
        page.get_by_role("button",name="Share editable file").click()
    shared_design=json.loads(Path(shared.value.path()).read_text())["design"]
    assert any(item.get("group") for item in shared_design["objects"])
    assert any(item["type"]=="drawing" for item in shared_design["objects"])
    expect(page.locator('[data-draft-tools="studio"] p')).to_contain_text("Draft saved")
    page.reload()
    page.locator("#studio-templates").evaluate("details=>details.open=true")
    expect(page.get_by_role("button",name="Restore draft",exact=True)).to_be_visible()
    expect(layers).to_have_count(0)
    page.get_by_role("button",name="Restore draft",exact=True).click()
    expect(layers).to_have_count(len(shared_design["objects"]))
    page.locator("#studio-import").set_input_files(shared.value.path())
    expect(page.locator("#flash")).to_contain_text("template imported")
    assert page.evaluate("artwork.objects.some(item=>item.group&&item.name==='Renamed layer')")
    page.locator("#studio-templates summary").click()
    page.evaluate("""() => {
      const positions={stamp:[256,60,340,68],text:[256,123,440,65],sticker:[390,209,84,84]};
      let index=0;
      const objects=artwork.objects.map(item=>{
       const [x,y,w,h]=positions[item.type]||[134+index++*98,213,90,52];
       return {...item,x,y,w,h,rotation:0};
      });
      commitStudio({...artwork,objects});
      centerStudioPaper();
    }""")
    page.wait_for_function("() => previewAt===studioEpoch")
    page.evaluate("window.scrollTo(0,0)")
    capture(page,"creative-playground-desktop.png")
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def creative_touch(browser,url):
    context,page,blocked,errors=local_browser(browser,viewport={"width":390,"height":844},is_mobile=True,has_touch=True)
    page.goto(url+"#studio")
    page.locator("#studio-add-text").tap()
    page.locator("#studio-add-stamp").tap()
    page.get_by_label("Multi-select").check()
    page.locator("#studio-layers button").last.tap()
    assert page.evaluate("studioSelection.size")==2
    page.locator("#studio-selection-tools summary").tap()
    page.locator("#studio-group").tap()
    assert page.evaluate("artwork.objects[0].group===artwork.objects[1].group")
    page.locator("#studio-deselect").tap()
    page.get_by_label("Tool",exact=True).select_option("line")
    page.locator("#studio-scroll").scroll_into_view_if_needed()
    x,y=page.evaluate("() => {const r=$('#studio-paper').getBoundingClientRect(),s=$('#studio-scroll').getBoundingClientRect();return [r.x+32,Math.max(s.y,10)+80]}")
    client=context.new_cdp_session(page)
    client.send("Input.dispatchTouchEvent",{"type":"touchStart","touchPoints":[{"x":x,"y":y}]})
    for dx in (12,24,36,48):
        client.send("Input.dispatchTouchEvent",{"type":"touchMove","touchPoints":[{"x":x+dx,"y":y+dx/3}]})
    client.send("Input.dispatchTouchEvent",{"type":"touchEnd","touchPoints":[]})
    page.wait_for_function("() => activeObject()?.type==='drawing'")
    assert page.evaluate("activeObject().strokes[0].points.length")==4
    page.get_by_label("Tool",exact=True).select_option("select")
    page.evaluate("window.scrollTo(0,0)")
    page.get_by_role("button",name="Fullscreen",exact=True).tap()
    expect(page.get_by_role("button",name="Exit fullscreen")).to_be_visible()
    capture(page,"creative-playground-touch.png")
    assert not blocked,blocked
    assert not errors,errors
    context.close()


def history(browser,url,mask=None):
    context,page,blocked,errors=local_browser(browser,ignore_https_errors=True,
                                              extra_http_headers={"X-Forwarded-Proto":"https"})
    page.goto(url+"#history")
    page.locator("#history-token").fill("studio-test-password")
    page.get_by_role("button",name="Unlock history").click()
    expect(page.locator("#history-list")).to_contain_text("MEME STUDIO")
    page.get_by_role("button",name="Edit / Reprint").first.click()
    expect(page.locator("#studio-layers button")).to_have_count(2 if mask else 5)
    photo=page.evaluate("artwork.objects.find(o=>o.type==='image')")
    assert len(photo["image"])>50
    if mask:
        assert photo["mask"]==mask and photo["remove_white"] and photo["white_tolerance"]==10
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
                mask=cutout(browser,conf["nfc_url"])
                history(browser,f"https://127.0.0.1:{admin.server_port}/",mask)
                precision(browser,conf["nfc_url"])
                precision(browser,conf["nfc_url"],touch=True)
                tall_photo_and_replacement(browser,conf["nfc_url"])
                creative_playground(browser,conf["nfc_url"])
                creative_touch(browser,conf["nfc_url"])
            finally:
                browser.close()
                for server in (guest,admin):server.shutdown();server.server_close()
    print("Meme Studio desktop, touchscreen, long-paper, transparency round-trip and history checks passed")


if __name__=="__main__":
    main()
