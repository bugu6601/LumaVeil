"""Replay moving generated footage through the same live engine. No desktop capture."""
import os
import sys
import time
from pathlib import Path

if __name__ == "__main__":
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2
import numpy as np
from PySide6.QtWidgets import QApplication
from linguaglass.pipeline import Pipeline
from linguaglass.types import CaptureRegion
from linguaglass.video import VideoOptions
from linguaglass.ocr import OCRService
from linguaglass.video_ocr import proposals, read_caption


def scene(width=1280, height=720, text="Open the door.", t=0, y=.86, color=(255,255,255), size=34):
    from PIL import Image, ImageFont, ImageDraw
    rng = np.random.default_rng(t)
    arr = rng.integers(12, 167,(12, 23, 3), np.uint8)
    image = Image.fromarray(cv2.resize(arr,(width,height),interpolation=cv2.INTER_LINEAR))
    if text:
        font = ImageFont.truetype(str(Path(os.environ["WINDIR"])/"Fonts/arialbd.ttf"),size)
        ImageDraw.Draw(image).text((width/2,round(height*y)), text, font=font, fill=color,
                                   anchor="mm",stroke_width=max(1,size//14),stroke_fill=(10,10,10))
    return cv2.cvtColor(np.asarray(image),cv2.COLOR_RGB2BGR)


def offline():
    engine = OCRService()
    for w,h,size,word,color in ((1280,720,34,"Open the door.", (255,255,255)),
                                (1920,1080,24,"Turn on the light.", (255,230,36)),
                                (3072,1920,25,"Open the door.", (250,250,250))):
        crop = scene(w,h,word,2,size=size,color=color)[int(h*.65):]
        rows = read_caption(engine,crop,"en")
        print(w, len(proposals(crop)), [(r.text,round(r.confidence,2)) for r in rows], flush=True)
        assert any(word[:-1].lower() in r.text.lower() for r in rows),word


def replay(mode):
    app = QApplication.instance() or QApplication([])
    class Movie:
        label = 0
        tick = 0
        def grab(self,rect):
            self.tick += 1
            return samples[self.label][self.tick%8]
        def close(self):
            pass
    samples = [[scene(text=word,t=i) for i in range(8)] for word in ("Open the door.", "Close the door.", "")]
    movie = Movie()
    p = Pipeline(capture_factory=lambda:movie)
    changes, errors = [], []
    p.error.connect(errors.append)
    p.lines_ready.connect(lambda ls: changes.append([(l.source,l.text) for l in ls if l.text]))
    def pump(until,timeout):
        start = time.monotonic()
        while not until() and time.monotonic()-start < timeout and not errors:
            app.processEvents()
            time.sleep(.008)
        assert not errors,errors
        return until()
    try:
        p.start(CaptureRegion(0,0,1280,720),video=VideoOptions(scene=mode),threads=3)
        for i,word in enumerate(("open","close")):
            movie.label=i
            assert pump(lambda: changes and any(word in src.lower() and "门" in dst
                           for src,dst in changes[-1]) and p._video_gate.active, 24),changes[-6:]
            print(mode, movie.tick, changes[-1],flush=True)
            count=len(changes)
            pump(lambda:False,1.2)
            assert len(changes)==count,changes[-5:]
        movie.label=2
        assert pump(lambda:not changes[-1],1.3),changes[-3:]
        print("cleared",movie.tick,"frames",flush=True)
    finally:
        p.shutdown()


def packaged(report):
    """An opt-in replay with no access to a screen, audio stream or personal settings."""
    import contextlib
    import io
    import json
    log = io.StringIO()
    result = {"passed": False}
    try:
        with contextlib.redirect_stdout(log):
            offline()
            replay("video")
            replay("auto")
        result["passed"] = True
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    result["log"] = log.getvalue().splitlines()
    with Path(report).open("x", encoding="utf8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    return 0 if result["passed"] else 1


if __name__=="__main__":
    offline()
    replay("video")
    replay("auto")
