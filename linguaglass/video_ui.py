"""Video controls. File selections and voice permission live only in this window."""
from dataclasses import replace

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QVBoxLayout, QHBoxLayout,
                              QLabel, QPushButton, QStackedWidget, QScrollArea, QWidget)

from .displays import dialog_screen, fit_window
from .glass_controls import GlassCombo, GlassDialog
from .native import exclude_from_capture, set_titlebar_dark
from .video import SCENES, BACKENDS, VideoOptions


def read_options(settings):
    try:
        return VideoOptions(settings.value("video/scene", "auto", type=str),
                            settings.value("video/backend", "auto", type=str),
                            settings.value("video/top",65,type=int),
                            settings.value("video/bottom",100,type=int),
                            settings.value("video/enhance",True,type=bool))
    except (ValueError, TypeError, OverflowError):
        return VideoOptions()


def _label(title, style="muted"):
    item = QLabel(title)
    item.setObjectName(style)
    item.setTextFormat(Qt.PlainText)
    item.setWordWrap(True)
    return item


def _button(title, action, role=""):
    b = QPushButton(title)
    b.setObjectName(role)
    b.setAutoDefault(False)
    b.clicked.connect(action)
    return b


class VideoDialog(GlassDialog):
    def __init__(self, owner):
        super().__init__(owner)
        from .video_track import TrackPanel
        from .video_audio import AudioPanel
        self.owner = owner
        self._internal = False
        self._last = ("", ())
        self.setObjectName("sceneDialog")
        self.setWindowTitle("视频字幕")
        self.setMinimumSize(340, 275)
        area = dialog_screen(self).availableGeometry()
        self.resize(min(660,area.width()-24),min(580,area.height()-40))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20,18,20,18)
        layout.setSpacing(14)
        head = QHBoxLayout()
        head.addWidget(_label("视频字幕","pageTitle"),1)
        self.source_label = _label("")
        head.addWidget(self.source_label)
        layout.addLayout(head)
        row = QHBoxLayout()
        self.tabs = QButtonGroup(self)
        self.stack = QStackedWidget()
        self.screen = QWidget()
        self.track = TrackPanel(self)
        self.audio = AudioPanel(self)
        for index,(title,panel) in enumerate((("画面文字",self.screen),("字幕文件",self.track),("系统声音",self.audio))):
            b = _button(title,lambda checked=False,i=index:self._show_tab(i),"chip")
            self.tabs.addButton(b,index)
            b.setCheckable(True)
            row.addWidget(b)
            scroller = QScrollArea()
            scroller.setWidgetResizable(True)
            scroller.setWidget(panel)
            panel.setAutoFillBackground(False)
            scroller.viewport().setAutoFillBackground(False)
            self.stack.addWidget(scroller)
        layout.addLayout(row)
        layout.addWidget(self.stack,1)
        settings = QVBoxLayout(self.screen)
        settings.setContentsMargins(2,10,12,6)
        settings.setSpacing(10)
        opt = owner.video_options
        def combo(title,items,index):
            choice = GlassCombo()
            choice.setAccessibleName(title)
            for caption,key in items:
                choice.addItem(caption, key)
            choice.setCurrentIndex(choice.findData(index))
            return choice
        self.scene = combo("识别场景", zip(("自动识别","普通网页","视频字幕","游戏画面","自定义字幕区域"),SCENES), opt.scene)
        self.backend = combo("画面采集方式", zip(("自动选择","Windows 图形捕获","DXGI 桌面复制","兼容采集（MSS）"),BACKENDS),opt.backend)
        settings.addWidget(_label("识别场景","section"))
        settings.addWidget(self.scene)
        self.hint = _label("")
        settings.addWidget(self.hint)
        self.range_widget = QWidget()
        fields = QHBoxLayout(self.range_widget)
        fields.setContentsMargins(0,0,0,0)
        self.top = combo("起始位置", ((f"{i}%",i) for i in range(0,96)),opt.top)
        self.bottom = combo("结束位置", ((f"{i}%",i) for i in range(5,101)),opt.bottom)
        fields.addWidget(QLabel("从顶部"))
        fields.addWidget(self.top,1)
        fields.addWidget(QLabel("到"))
        fields.addWidget(self.bottom,1)
        settings.addWidget(self.range_widget)
        settings.addWidget(_label("画面采集方式","section"))
        settings.addWidget(self.backend)
        settings.addWidget(_label("自动选择会在采集出错时尝试其他可用方式。受保护画面可能无法读取。"))
        self.enhance = QCheckBox("字幕不清晰时增强局部对比度（可能增加识别耗时）")
        self.enhance.setChecked(opt.enhance)
        settings.addWidget(self.enhance)
        settings.addStretch(1)
        self.scene.currentIndexChanged.connect(self._scene_changed)
        self._scene_changed()
        self.note = _label("")
        layout.addWidget(self.note)
        bottom = QHBoxLayout()
        bottom.addStretch()
        bottom.addWidget(_button("关闭", self.close))
        self.apply_button = _button("应用到画面", self.apply_screen, "primary")
        bottom.addWidget(self.apply_button)
        layout.addLayout(bottom)
        self.track.loadedChanged.connect(self._loaded)
        self.track.start_requested.connect(self._play)
        self.track.changed.connect(self._timed)
        self.audio.running_changed.connect(self._speech)
        self.audio.text_ready.connect(self._spoken)
        self.clear_voice = QTimer(self)
        self.clear_voice.setSingleShot(True)
        self.clear_voice.timeout.connect(lambda: self._spoken(""))
        self._show_tab(0)
        self.update_source()

    def _show_tab(self, index):
        self.stack.setCurrentIndex(index)
        for i,b in enumerate(self.tabs.buttons()):
            b.setChecked(i==index)
            b.setStyleSheet("font-weight: 600; border-bottom: 2px solid #8095d6;" if i==index else "")
        self.note.setText(("点击应用后，主界面的「开始翻译」会使用所选场景。", 
                           "载入字幕将暂停画面识别。卸载后恢复画面翻译。",
                           "仅支持英语。开启后会识别默认播放设备的声音，暂停翻译即停止收听。")[index])
        self.apply_button.setVisible(index==0)

    def update_source(self):
        name = {"track":"字幕文件","audio":"系统声音","":"画面文字"}[self.owner.video_options.external]
        self.source_label.setText("当前来源 · "+name)
        self.owner.video_button.setToolTip(f"视频字幕 · {name}，可切换场景、字幕文件和系统声音")

    def _scene_changed(self):
        mode=self.scene.currentData()
        self.range_widget.setVisible(mode=="custom")
        self.enhance.setEnabled(mode!="page")
        self.hint.setText({
            "auto":"检测持续变化的画面并优先检查字幕。滚动网页时继续跟随文字。",
            "page":"使用普通屏幕识别与滚动跟随，关闭视频场景判断。",
            "video":"自动跟踪播放器和小窗里的字幕。若有多个视频，请在主界面框选要翻译的播放器。",
            "game":"更快响应连续镜头变化，同时兼顾对话框、菜单与其他画面文字。",
            "custom":"按当前识别区域的高度设置字幕优先范围，至少占 5%。其他区域仍会定期识别。"
        }[mode])

    def apply_screen(self):
        top,bottom = self.top.currentData(), self.bottom.currentData()
        if bottom-top < 5:
            if self.scene.currentData()=="custom":
                self.note.setText("请将结束位置设在起始位置下方至少 5%。")
                return
            top,bottom = 65,100
        opt=VideoOptions(self.scene.currentData(), self.backend.currentData(), top, bottom, self.enhance.isChecked())
        for key in ("scene","backend","top","bottom","enhance"):
            self.owner.settings.setValue("video/"+key, getattr(opt,key))
        self._select(opt)
        self.owner.notice.setText("已应用「"+self.scene.currentText()+"」"+("，正在识别画面。" if self.owner.running else "，点击「开始翻译」即可使用。"))
        self.close()

    def _select(self, opt):
        w = self.owner
        if opt == w.video_options:
            return
        self._internal = True
        try:
            if opt.external!="audio":
                self.clear_voice.stop()
                if self.audio.is_running():
                    self.audio.stop()
            if opt.external!="track":
                self.track.set_active(False)
            self._last=("",())
            w.video_options = opt
            self.update_source()
            if w.running:
                w._start_session()
        finally:
            self._internal=False

    def _loaded(self, loaded):
        if loaded or self.owner.video_options.external=="track":
            self._select(replace(self.owner.video_options,external="track" if loaded else ""))

    def _play(self):
        self._loaded(True)
        if not self.owner.running:
            self.owner.toggle()

    def _timed(self, text, upcoming):
        if self.owner.video_options.external=="track":
            self._last = (text,upcoming)
            if self.owner.running:
                self.owner.pipeline.submit_caption(text,upcoming)

    def _spoken(self, text):
        if self.owner.video_options.external=="audio" and self.owner.running:
            self.owner.pipeline.submit_caption(text)
            if text:
                self.clear_voice.start(min(10500, max(3700,len(text)*65)))

    def _speech(self, enabled):
        if self._internal or self.owner._closing:
            return
        if enabled:
            if self.owner.language_pair[0]!="en" or self.owner.managing_packs:
                self.audio.stop()
                self.note.setText("请先返回主界面选择英语作为原文，并结束语言资源管理。")
                return
            self._select(replace(self.owner.video_options,external="audio"))
            if not self.owner.running:
                self.owner.toggle()
                if not self.owner.running:
                    self.pause()
        elif self.owner.video_options.external=="audio":
            self.owner.stop()

    def resume(self):
        w=self.owner
        if w.video_options.external=="track":
            self.track.set_active(True)
            w.pipeline.submit_caption(*self._last)
        elif w.video_options.external=="audio":
            w.pipeline.submit_caption("")

    def pause(self):
        self.track.set_active(False)
        self.clear_voice.stop()
        if self.owner.video_options.external=="audio":
            self.owner.video_options=replace(self.owner.video_options,external="")
            self.update_source()
        self.audio.stop()

    def shutdown(self):
        self.track.shutdown()
        self.audio.shutdown()
        self.close()

    def showEvent(self,event):
        super().showEvent(event)
        if QApplication.platformName()=="windows":
            set_titlebar_dark(self,self.owner.dark_theme)
            exclude_from_capture(self)
        fit_window(self,[dialog_screen(self)])
