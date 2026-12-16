"""Probe a synthetic embedded video at native scale. No browser, desktop or audio input."""
import argparse
import os
from pathlib import Path
import sys
import time

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from linguaglass.ocr import OCRService
from linguaglass.scroll import thumbnail
from linguaglass.types import Box, OCRLine
from linguaglass.video import Ink, VideoOptions, VideoViewport
from linguaglass.video_ocr import read_caption


LINE = "Open the door and turn on the light."
DOUBLE = ("Please open the door.", "Turn on the light.")
CASES = {
    "inline": (1920, 1080, .55, 23, 90),
    "footer": (1920, 1080, .80, 23, 90),
    "busy": (1920, 1080, .80, 25, 235),
    "highres": (3072, 1920, .54, 27, 235),
    "full": (1920, 1080, .84, 42, 235),
    "double": (1920, 1080, .80, 27, 235),
}


def fixture(name, tick, text=LINE):
    """Pan over a repeatable textured background, with a motionless outlined caption."""
    w, h, y, size, brightness = CASES[name]
    y = round(h*y)
    inline = name != "full"
    pw = round(w*.57) if inline else w
    ph = round(pw*9/16) if inline else h
    px = round(w*.095) if inline else 0
    py = max(0, y-round(ph*.86)) if inline else 0
    rng = np.random.default_rng(1216)
    color = rng.integers(10, brightness, (55,90,3), np.uint8)
    tones = cv2.resize(color, (pw, ph), interpolation=cv2.INTER_CUBIC)
    details = rng.integers(0, 255, (ph//5,pw//5), np.uint8)
    shade = cv2.resize(details, (pw, ph), interpolation=cv2.INTER_LINEAR)
    movie = cv2.addWeighted(tones,.67,cv2.cvtColor(shade,cv2.COLOR_GRAY2RGB), .33,0.)
    movie = np.roll(movie, tick*26, axis=1)
    page = Image.new("RGB", (w,h), (38,40,42))
    page.paste(Image.fromarray(movie), (px,py))
    draw = ImageDraw.Draw(page)
    fonts = Path(os.environ["WINDIR"])/"Fonts"
    if inline:
        ui = ImageFont.truetype(str(fonts/"arial.ttf"),size)
        draw.text((px,py+ph+7),"Current video",font=ui,fill="white")
        draw.text((w*.80,h*.94),"Popular videos",font=ui,fill="white")
        draw.text((w*.5,h*.96),"Watch later",font=ui,fill="white")
    font = ImageFont.truetype(str(fonts/"arialbd.ttf"),size)
    if name == "double" and text == LINE:
        draw.text((px+pw//2,y-round(size*1.46)), DOUBLE[0], font=font, anchor="mm",
                  fill="white",stroke_width=2,stroke_fill="black")
        text = DOUBLE[1]
    center = (px+pw//2,y)
    style = dict(font=font,anchor="mm",stroke_width=max(2,size//14))
    left, top, right, bottom = draw.textbbox(center,text,**style)
    draw.text(center,text,fill="white",stroke_fill="black",**style)
    row = OCRLine(text,Box(left,top,right-left,bottom-top))
    return cv2.cvtColor(np.asarray(page),cv2.COLOR_RGB2BGR),row


def has_caption(rows,name):
    expected = DOUBLE if name == "double" else (LINE,)
    normalize = lambda s: "".join(c for c in s.casefold() if c.isalpha())
    return all(any(normalize(text) in normalize(row.text) for row in rows) for text in expected)


def probe(engine,name,native_above):
    frame,target = fixture(name,0)
    frames = [frame]+[fixture(name,t)[0] for t in range(1,7)]
    h,w = frame.shape[:2]
    view = VideoViewport(VideoOptions("video"),w,h)
    anchor = Ink(frame,target)
    print(f"{name} {w}x{h} target={target.box} band={view.band} "
          f"ink={[bool(anchor.matches(img)) for img in frames]}",flush=True)
    view.watch(thumbnail(frame),frame,0.)
    for step in range(2):
        job = view.plan(.12*step)
        if not job:
            break
        crop = frame[job.top:job.bottom]
        start = time.perf_counter()
        rows = read_caption(engine,crop,"en",fast=job.fast) if job.caption or native_above else engine(crop)
        elapsed = (time.perf_counter()-start)*1000
        view.accept_video(job,rows,frame,frames[1])
        print(f"  [{job.top},{job.bottom}) priority={job.caption} "
              f"{elapsed:.1f}ms raw={has_caption(rows,name)} kept={has_caption(view.lines,name)} "
              f"sample={[r.text for r in rows[:7]]}",flush=True)
    for i,img in enumerate(frames[1:],1):
        view.watch(thumbnail(img),img,.20+i*.05)
    valid = has_caption(view.lines,name)
    print(f"  stable={valid}",flush=True)
    return valid


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case",choices=list(CASES))
    parser.add_argument("--legacy-above",action="store_true",
                        help="Reproduce the former plain OCR fallback in the upper screen scan.")
    args = parser.parse_args()
    reader = OCRService()
    names = [args.case] if args.case else list(CASES)
    missed = [name for name in names if not probe(reader,name,not args.legacy_above)]
    if missed:
        raise SystemExit("Missed: " + ", ".join(missed))
