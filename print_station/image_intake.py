"""Isolated, bounded intake for original photographs (no print rendering)."""
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

MAX_SOURCE_PIXELS = 512_000_000
MAX_SOURCE_BYTES = 256 * 1024 * 1024
MAX_SIDE = 4096
MAX_DIRECT_PIXELS = 32_000_000

def normalize(source, output, budget):
    # The increased Pillow header limit is confined to this short-lived worker.
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = MAX_SOURCE_PIXELS
    try:
        import pillow_heif
    except ImportError:
        pass
    else:
        pillow_heif.register_heif_opener(thumbnails=False)
    with Image.open(source) as image:
        w, h = image.size
        fmt = image.format
        if fmt not in {"JPEG", "PNG", "WEBP", "BMP", "GIF", "TIFF", "HEIF"}:
            raise ValueError("Unsupported image type")
        if not 0 < w*h <= MAX_SOURCE_PIXELS or max(w,h)>65536:
            raise ValueError("Photo exceeds the 512 MP or 65536-pixel dimension safety limit")
        if max(w,h)<=MAX_SIDE and source.stat().st_size<=budget:
            image.verify()
            shutil.copyfile(source, output)
            return {"source_pixels":w*h, "scaled":False}
        if fmt=="JPEG" and w*h>MAX_DIRECT_PIXELS:
            scale=min(1,MAX_SIDE/max(w,h))
            image.draft("RGB",(max(1,int(w*scale)),max(1,int(h*scale))))
        if image.width*image.height<=MAX_DIRECT_PIXELS:
            photo=ImageOps.exif_transpose(image)
            photo=photo.convert("RGBA" if "A" in photo.getbands() or "transparency" in photo.info else "RGB")
        else:
            photo=None
    if photo is None:
        tool=shutil.which("vipsthumbnail")
        if not tool:
            raise ValueError("Large non-JPEG photo requires libvips-tools on the station")
        reduced=source.parent/"reduced.png"
        env={**os.environ,"VIPS_CONCURRENCY":"4","TMPDIR":str(source.parent)}
        subprocess.run([tool,str(source),"--size","4096x4096>","-o",str(reduced)],
                       env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=65)
        with Image.open(reduced) as image:
            if max(image.size)>MAX_SIDE:
                raise ValueError("Invalid normalized image dimensions")
            photo=image.convert("RGBA" if "A" in image.getbands() else "RGB")
    photo.thumbnail((MAX_SIDE,MAX_SIDE),Image.Resampling.LANCZOS)
    # Prefer an exact encoding for artwork. High-quality WebP handles photos
    # which otherwise exceed the existing preview upload budget, retaining alpha.
    for _ in range(12):
        buf=io.BytesIO()
        if photo.width*photo.height<=4_000_000:
            photo.save(buf,"PNG")
            if buf.tell()<=budget:
                output.write_bytes(buf.getvalue())
                return {"source_pixels":w*h,"scaled":max(photo.size)<max(w,h)}
        buf=io.BytesIO()
        photo.save(buf,"WEBP",quality=92,method=3)
        if buf.tell()<=budget:
            output.write_bytes(buf.getvalue())
            return {"source_pixels":w*h,"scaled":max(photo.size)<max(w,h)}
        photo.thumbnail((max(1,int(photo.width*.7)),max(1,int(photo.height*.7))),Image.Resampling.LANCZOS)
    raise ValueError("Cannot fit the photo in the station's editing budget")

def main():
    # Apply before importing codecs. Child libvips inherits these limits.
    if sys.platform.startswith("linux"):
        import resource
        resource.setrlimit(resource.RLIMIT_AS,(3*1024**3,3*1024**3))
        resource.setrlimit(resource.RLIMIT_FSIZE,(512*1024**2,512*1024**2))
    heif=Path(__file__).resolve().parent/".venv"/"heif"
    if heif.is_dir():
        sys.path.insert(0,str(heif))
    try:
        src,out,budget=Path(sys.argv[1]),Path(sys.argv[2]),int(sys.argv[3])
        print(json.dumps(normalize(src,out,budget)))
    except ValueError as exc:
        print(json.dumps({"error":str(exc)}))
    except Exception:
        print(json.dumps({"error":"Cannot decode this image. Select a complete JPEG, PNG, WebP or supported HEIC file."}))

if __name__=="__main__":
    main()
