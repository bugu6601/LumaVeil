"""Validate a live CPU translation against an owned, animated Qt window only."""
from pathlib import Path
import ctypes as ct
from ctypes.wintypes import RECT, HWND
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtWidgets import QApplication, QWidget
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from linguaglass import native
from linguaglass.pipeline import Pipeline
from linguaglass.types import CaptureRegion
from linguaglass.video import VideoOptions
from scripts.verify_video import scene


def run():
    native.enable_dpi_awareness()
    app=QApplication.instance() or QApplication([])
    assert app.platformName()=="windows"
    frames=[]
    for line in ("Open the door.", "Close the door.", ""):
        options=[]
        for i in range(7):
            img=scene(960,540,line,i,size=29)
            options.append(QImage(img.data,960,540,img.strides[0],QImage.Format_BGR888).copy())
        frames.append(options)

    class Player(QWidget):
        label = tick = 0
        def paintEvent(self,event):
            p=QPainter(self)
            p.drawImage(self.rect(),frames[self.label][self.tick%7])
            p.end()

    player=Player(None,Qt.FramelessWindowHint|Qt.WindowStaysOnTopHint|Qt.Tool|Qt.WindowDoesNotAcceptFocus)
    player.setAttribute(Qt.WA_ShowWithoutActivating)
    player.setAttribute(Qt.WA_TransparentForMouseEvents)
    screen=app.primaryScreen().availableGeometry()
    player.setGeometry(screen.left()+32, screen.top()+44,min(675,screen.width()-70),min(380,screen.height()-85))
    player.show()
    app.processEvents()
    query=ct.WinDLL("user32").GetWindowRect
    query.argtypes=[HWND,ct.POINTER(RECT)]
    rect=RECT()
    if not query(int(player.winId()),ct.byref(rect)):
        raise OSError("无法取得窗口位置")
    region=CaptureRegion(rect.left+8,rect.top+8,rect.right-rect.left-16,rect.bottom-rect.top-16)
    pipe=Pipeline()
    changes,errors=[],[]
    def on_lines(lines):
        # Do not print unrelated screen text, even if the fixture is covered.
        changes.append(tuple((next((w for w in ("open","close") if w in row.source.lower()),"other"),
                             "门" in row.text) for row in lines if row.text))
    pipe.lines_ready.connect(on_lines)
    pipe.error.connect(errors.append)
    def pump(until, timeout):
        start=time.monotonic()
        next_update=start
        while not until() and time.monotonic()-start<timeout and not errors:
            if time.monotonic()>=next_update:
                player.tick+=1
                player.update()
                next_update=time.monotonic()+.04
            app.processEvents()
            time.sleep(.005)
        assert not errors, errors
        return until()
    try:
        for name in ("auto","wgc","dxgi","mss"):
            player.label=0
            player.repaint()
            app.processEvents()
            opts=VideoOptions("auto" if name=="auto" else "video",name)
            pipe.start(region,video=opts,threads=3)
            for i,word in enumerate(("open","close")):
                player.label=i
                assert pump(lambda:changes and (word,True) in changes[-1] and pipe._video_gate.active, 16),(
                    name,changes[-4:],pipe.video_notice,pipe._metrics)
                count=len(changes)
                pump(lambda:False,.58)
                assert count==len(changes), (name,"unstable",changes[-4:])
            player.label=2
            assert pump(lambda:not changes[-1],1.4),(name,"stale")
            observed=pipe._metrics.get("capture_backend")
            assert name=="auto" or observed==name
            print(name,observed,"both translations stable and cleared",flush=True)
            pipe.stop()
    finally:
        pipe.shutdown()
        player.close()
        app.processEvents()


if __name__=="__main__":
    run()
