"""Exercise decoding, automatic entry, a still pause, resume, replacement and clearing."""
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import time
os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cv2
from scripts.verify_video import scene, Pipeline, CaptureRegion, QApplication, VideoOptions


def run():
    app = QApplication.instance() or QApplication([])
    width, height = 1920, 1080
    with TemporaryDirectory() as tmp:
        path = str(Path(tmp,"example.avi"))
        out = cv2.VideoWriter(path,cv2.VideoWriter_fourcc(*"MJPG"),24,(width,height))
        assert out.isOpened()
        try:
            for line, color in (("Open the door.",(255,230,36)),
                                ("Close the door.",(255,255,255)),("",(255,255,255))):
                for t in range(12):
                    out.write(scene(width,height,line,t+10,size=26,color=color))
        finally:
            out.release()
        movie = cv2.VideoCapture(path)
        frames = []
        try:
            for _ in range(36):
                ok,frame = movie.read()
                assert ok
                frames.append(frame)
        finally:
            movie.release()
        class Player:
            label = tick = 0
            paused = False
            def grab(self,region):
                if not self.paused:
                    self.tick += 1
                return frames[self.label*12+self.tick%12]
            def close(self):
                pass
        player = Player()
        p = Pipeline(capture_factory=lambda:player)
        changes,errors = [],[]
        p.error.connect(errors.append)
        p.lines_ready.connect(lambda rows:changes.append([(r.source,r.text) for r in rows if r.text]))
        def check(until,timeout):
            start = time.monotonic()
            while time.monotonic()-start < timeout and not until() and not errors:
                app.processEvents()
                time.sleep(.005)
            if errors:
                raise RuntimeError(errors)
            return until()
        try:
            p.start(CaptureRegion(0,0,width,height),video=VideoOptions(),threads=3)
            for i,word in enumerate(("open","close")):
                player.label=i
                assert check(lambda:changes and p._video_gate.active and any(
                    word in s.lower() and "门" in t for s,t in changes[-1]),22), changes[-5:]
                n = len(changes)
                check(lambda:False,.8)
                print("Playing",changes[-1],flush=True)
                if not i:
                    player.paused=True
                    assert check(lambda:not p._video_gate.active,3)
                    check(lambda:False,1.2)
                    player.paused=False
                    assert check(lambda:p._video_gate.active,3)
                    check(lambda:False,.6)
                    print("Paused and resumed",changes[-1],flush=True)
                assert len(changes)==n,changes[-6:]
            player.label=2
            assert check(lambda:not changes[-1],1.6), changes[-5:]
            print("Cleared. No duplicate translations across pause and resume.")
        finally:
            p.shutdown()


if __name__=="__main__":
    run()
