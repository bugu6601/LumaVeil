"""Performance settings and live device selection for the translator window."""
from time import monotonic

from PySide6.QtCore import QSignalBlocker, QTimer, Qt

from . import cpu_runtime
from .devices import CPU, Devices, Inventory
from .grouping import GroupPlan
from .languages import DEFAULT_PAIR
from .performance import Calibration, Measurements, Job
from .workload import choose_devices
from .routing import AdaptiveRoutes, candidates, PROFILE_NAMES, profile_for


class HardwareControls:
    def init_hardware(self, auto_tune):
        self.measurements = Measurements(self.settings)
        self.group_plan, self.group_warning = GroupPlan.load(self.settings)
        self.measurements.group_plan = self.group_plan
        self.group_editor = None
        self._active_group_plan = None
        self.calibration = Calibration(self, self.measurements)
        self.calibration.progress.connect(self._calibration_progress)
        self.calibration.finished.connect(self._calibration_finished)
        self._auto_tune = auto_tune
        self._retune_pending = False
        self._fixed_devices = {}
        self._needs_rebind = False
        self._tune_after_probe = False
        self._tune_delay = QTimer(self)
        self._tune_delay.setSingleShot(True)
        self._tune_delay.timeout.connect(self.start_calibration)
        self._active_plan = None
        self._active_parallel = False
        self._latest_profile = None
        self._temporary_devices = {}
        self._routing = AdaptiveRoutes()
        self._pair_scores = {}
        self._profile = "subtitle"

    def reset_routing(self):
        self._routing = AdaptiveRoutes()
        self._latest_profile = None
        self.populate_devices()

    def _mode(self):
        return self.mode_combo.currentData()

    def _manual_count(self):
        return self.group_plan.total or self.thread_combo.currentData()

    def _thread_count(self):
        return self.measurements.count(self.language_pair, self._manual_count())

    def edit_groups(self, *_):
        from .group_editor import GroupEditor
        if self.group_editor is not None:
            self.group_editor.raise_()
            return
        plan = self.group_plan
        dialog = GroupEditor(self, plan.mode, plan.groups, cpu_runtime.available_threads(),
                             self._thread_count())
        self.group_editor = dialog

        def finish(result):
            self.group_editor = None
            dialog.deleteLater()
            if not result or self._closing:
                return
            mode, values = dialog.values()
            try:
                self.apply_groups(GroupPlan(mode, tuple(values) if mode == "manual" else ()))
            except ValueError as exc:
                self.calibration_detail.setText(str(exc))

        dialog.finished.connect(finish)
        dialog.open()

    def apply_groups(self, plan):
        plan.check()
        if plan == self.group_plan and not self.group_warning:
            return
        self.cancel_calibration()
        plan.save(self.settings)
        self.group_plan = self.measurements.group_plan = plan
        self.group_warning = ""
        self._routing = AdaptiveRoutes()
        self.populate_devices()
        if (self.running and self.pipeline.running and self._mode() != "gpu"
                and self._update_live_route(self.selected_devices())):
            self._reset_times()
        else:
            self._apply_plan()
        self._retune_after_edit()

    def _refresh_group_controls(self, mode):
        plan = self.group_plan
        manual = bool(plan.groups)
        with QSignalBlocker(self.thread_combo):
            previous = self.settings.value("performance/threads", 0, type=int)
            self.thread_combo.setCurrentIndex(max(0, self.thread_combo.findData(plan.total or previous)))
        self.thread_combo.setEnabled(mode != "gpu" and not manual)
        self.group_button.setEnabled(mode != "gpu")
        if mode == "gpu":
            label = "仅 GPU · 显卡批处理"
        elif manual:
            allocation = " + ".join(str(n) for n in plan.groups)
            label = f"手动 · {len(plan.groups)} 组 · {allocation} 线程"
        elif plan.mode == "single":
            label = "单组"
        else:
            label = "自动择优 · 按画面与性能调整"
        if mode != "gpu":
            label += "…"
        self.group_button.setText(label)
        self.group_button.setToolTip(self.group_warning or
            "设置 CPU 识别分组和每组翻译线程。显卡按批处理。手动分组时总线程数由各组相加得出。")


    def _candidates(self):
        # Automatic translation respects an explicit CPU allocation. Keep all
        # GPU options in the controls for a user selecting a specific device.
        if (self.group_plan.groups and self._mode() in ("auto", "custom")
                and "translate" not in self._fixed_devices):
            return Inventory(self.available.ocr, (), self.available.warnings)
        return self.available

    def _pool(self, stage):
        if stage in self._fixed_devices:
            return (self._fixed_devices[stage],)
        choices = self._candidates().choices(stage)
        return choices if self._mode() == "gpu" else (CPU, *choices)

    def _eligible_scores(self, count):
        # Filter before the shortlist is capped. A fast, incompatible pair
        # from an earlier run must never displace a valid candidate.
        scores = self.measurements.scores(self.available, self.language_pair, count)
        return {stage: {d.key: values[d.key] for d in self._pool(stage) if d.key in values}
                for stage, values in scores.items()}

    def _auto_devices(self):
        return self._mode() in ("auto", "custom") and len(self._fixed_devices) < 2

    def _auto_work(self):
        if self._gpu_blocked:
            return False
        if self._auto_devices() or self._mode() == "gpu":
            return True
        # With both devices locked only CPU translation can still benefit
        # from thread or grouping probes.
        auto_groups = (self.group_plan.mode == "auto" and self.language_pair == DEFAULT_PAIR
                       and self._thread_count() >= 2)
        return CPU in self._pool("translate") and (not self._manual_count() or auto_groups)

    def _jobs(self):
        jobs = []
        if not self._inventory_ready or self._gpu_blocked:
            return jobs
        for stage in self.device_combos:
            devices = self._pool(stage)
            if stage == "translate" and CPU in devices and not self._manual_count():
                jobs.insert(0, Job("threads"))
            jobs.extend(Job(stage, d) for d in devices)
        return jobs

    def _pair_jobs(self):
        count = self._thread_count()
        scores = self._eligible_scores(count)
        jobs = []
        # A failed optional adapter must not suppress a fresh group test for
        # a viable CPU translation route. Failed stage scores are excluded.
        if (self.group_plan.mode == "auto" and self.language_pair == DEFAULT_PAIR and count >= 2
                and CPU.key in scores["translate"] and scores["ocr"]):
            jobs.append(Job("batches"))
        if self._auto_devices():
            shortlist = candidates(self._candidates(), scores)
            if len(shortlist) > 1:
                jobs.extend(Job("pair", r.ocr, r.translate) for r in shortlist)
        return jobs

    def _retune_after_edit(self):
        # Daily startup deliberately skips background probes. A deliberate
        # configuration edit is a separate, one-shot request, even then.
        self._tune_delay.stop()
        self._tune_after_probe = False
        self._retune_pending = self._auto_work()
        self.schedule_calibration()

    def schedule_calibration(self):
        if (self._inventory_ready and not self._closing and not self.calibration.busy
                and (self._retune_pending or (self._auto_tune and self._auto_work()
                     and (self.running or self.pages.currentIndex() == 2)))):
            self._tune_delay.start(2200)

    def toggle_calibration(self):
        if self.calibration.busy:
            self.cancel_calibration()
            self.calibration_detail.setText("测速已取消，继续使用原有设置。")
        else:
            self.start_calibration(force=True)

    def cancel_calibration(self):
        self._tune_delay.stop()
        if self.calibration.busy:
            self.calibration.cancel()
            self.quick_tune.hide()
            self.tune_button.setText("重新测速")

    def start_calibration(self, force=False):
        self._tune_delay.stop()
        if self._closing or self.calibration.busy:
            return
        if not force and not self._retune_pending and not (self.running or self.pages.currentIndex() == 2):
            return
        if not self._bindings_ready(tune=force):
            return
        jobs = self._jobs()
        if jobs:
            force = force or self._retune_pending
            self._retune_pending = False
            self.calibration.start(jobs, self.language_pair, self._manual_count(), force,
                                   combinations=self._pair_jobs if self._mode() != "gpu" else None)

    def _calibration_progress(self, message):
        self.tune_button.setText("停止测速")
        self.quick_tune.setVisible(self.pages.currentIndex() != 2)
        self.quick_tune.setToolTip(message + "。点击可停止测速。")
        self.calibration_detail.setText(message)

    def _calibration_finished(self, passed, errors):
        if self._closing:
            return
        self.tune_button.setText("重新测速")
        self.quick_tune.hide()
        if not (passed or errors):
            return
        self._routing = AdaptiveRoutes()
        if self.running and self._auto_devices():
            self._routing.profile = self._latest_profile
        self.populate_devices()
        if errors:
            self.calibration_detail.setText(f"{errors} 项测速未完成。可重新测速。"
                                            + self.calibration_detail.text())
        if self.running and self.pipeline.running and self._mode() != "gpu":
            if self._auto_devices() or self._active_plan == self._plan():
                if self._update_live_route(self.selected_devices()):
                    return
        self._apply_plan()

    def runtime_plan(self, devices):
        return self.measurements.runtime_plan(self.language_pair, self._thread_count(), devices.translate)

    def _update_live_route(self, devices):
        threads = self._thread_count()
        plan = self.runtime_plan(devices)
        parallel = devices.translate == CPU and self.measurements.parallel(self.language_pair, threads)
        if (self._active_plan == self._plan() and self._active_devices == devices
                and self._active_parallel == parallel and self._active_group_plan == plan):
            return True
        if not self.pipeline.reroute(devices, threads, parallel=parallel, group_plan=plan):
            return False
        self._active_group_plan = plan
        self._active_parallel = parallel
        self._active_devices = devices
        self._active_plan = devices, threads, False
        if not self._auto_devices():
            return True
        self._automatic = devices
        for stage, combo in self.device_combos.items():
            with QSignalBlocker(combo):
                combo.setItemText(0, "自动择优 · " + devices.for_stage(stage).short_label)
                combo.setToolTip(combo.currentText() + "\n同型号显卡的编号由各推理后端分配，可能与任务管理器不同。")
        self._reset_times()
        self.show_device_info()
        return True

    def adapt_hardware(self, stats):
        sample = stats.get("completed_scan")
        if not sample or not self._auto_devices():
            return
        if sample["rows"]:
            self._latest_profile = profile_for(self.region, sample["rows"])
        if self.calibration.busy or not self._active_devices or not self._pair_scores:
            return
        choice = self._routing.observe(stats, self.region, self._active_devices,
                                       self._pair_scores, monotonic())
        refresh = False
        if choice != self._active_devices:
            refresh = self._update_live_route(choice)
        if self._routing.profile and self._routing.profile != self._profile:
            self._profile = self._routing.profile
            refresh = True
        if refresh:
            self._show_results(self._eligible_scores(self._thread_count()))

    def _plan(self):
        return self.selected_devices(), self._thread_count(), self._mode() == "gpu"

    def _apply_plan(self, retry=False):
        if self.running and (self._gpu_blocked or retry or self._active_plan != self._plan()
                             or self._active_group_plan != self.runtime_plan(self.selected_devices())):
            self._start_session()
        elif not self.running:
            self._reset_times()

    def change_mode(self, *_):
        self._routing = AdaptiveRoutes()
        self.cancel_calibration()
        self.settings.setValue("performance/mode", self._mode())
        self.populate_devices()
        self._apply_plan()
        self._retune_after_edit()

    def change_threads(self, *_):
        self._routing = AdaptiveRoutes()
        self.cancel_calibration()
        self.settings.setValue("performance/threads", self.thread_combo.currentData())
        self.populate_devices()
        self._apply_plan()
        self._retune_after_edit()

    def scan_devices(self, *args):
        self.cancel_calibration()
        self.scan_button.setEnabled(False)
        self.tune_button.setEnabled(False)
        self.scan_button.setText("正在检测…")
        self.probe.start()

    def _bindings_ready(self, *, tune=False):
        """Refresh expired adapter ordinals only on demand, never on window open."""
        if not self._needs_rebind or self._mode() == "cpu":
            return True
        if (self._mode() == "custom" and not self._missing_adapters
                and all(combo.currentData() == "cpu" for combo in self.device_combos.values())):
            return True
        self._tune_after_probe |= tune
        if self.scan_button.isEnabled():
            self.scan_devices()
        return False

    def on_devices(self, inventory):
        self._routing = AdaptiveRoutes()
        if self._closing:
            return
        retry = bool(self._fallback_notice)
        self.cancel_calibration()
        self._temporary_devices.clear()
        self.measurements.reset_anonymous_devices()
        self.inventory = inventory
        self._needs_rebind = False
        self._inventory_ready = True
        self.scan_button.setEnabled(True)
        self.scan_button.setText("重新检测")
        self.populate_devices()
        self._apply_plan(retry)
        if self._tune_after_probe:
            self._tune_after_probe = False
            self.start_calibration(force=True)
        else:
            self.schedule_calibration()

    def populate_devices(self):
        if self.group_plan.total > cpu_runtime.available_threads():
            self.group_plan = self.measurements.group_plan = GroupPlan()
            self.group_warning = "可用处理器数量已减少，分组已切回自动。"
        legacy = self.settings.value("device", "", type=str)
        default = "cpu" if legacy == "cpu" else "auto"
        saved = {stage: self.settings.value(f"devices/{stage}", default, type=str)
                 for stage in self.device_combos}
        saved.update(self._temporary_devices)
        mode = self.settings.value("performance/mode", "", type=str)
        if self.mode_combo.findData(mode) < 0:
            mode = "auto" if all(key == "auto" for key in saved.values()) else "custom"
        self.available = self.inventory
        if self.language_pair != DEFAULT_PAIR:
            self.available = Inventory(self.inventory.ocr, tuple(
                d for d in self.inventory.translate if d.kind == "cuda"), self.inventory.warnings)
        capable = bool(self.available.ocr and self.available.translate)
        self._gpu_blocked = self._inventory_ready and mode == "gpu" and not capable
        with QSignalBlocker(self.mode_combo):
            item = self.mode_combo.model().item(self.mode_combo.findData("gpu"))
            item.setEnabled(capable)
            item.setText("仅 GPU" if capable else "仅 GPU · 当前设备或语言不支持")
            self.mode_combo.setCurrentIndex(self.mode_combo.findData(mode))
        self._refresh_group_controls(mode)
        self.tune_button.setEnabled(self._inventory_ready and not self._gpu_blocked)
        self._fixed_devices = {}
        if mode == "cpu":
            self._fixed_devices = dict.fromkeys(self.device_combos, CPU)
        elif mode == "custom":
            self._fixed_devices = {stage: self.available.resolve(stage, key)
                                   for stage, key in saved.items() if key != "auto"}
        self.measurements.fixed_ocr = self._fixed_devices.get("ocr")
        count = self._thread_count()
        scores = self._eligible_scores(count)
        self._automatic = choose_devices(self._candidates(), scores, gpu_only=mode == "gpu" and capable)
        self._profile = self._routing.profile or profile_for(self.region)
        self._pair_scores = {}
        if self._auto_devices():
            routes = candidates(self._candidates(), scores)
            self._pair_scores = self.measurements.pair_scores(routes, self.language_pair, count)
            if self._pair_scores:
                self._automatic = min(self._pair_scores, key=lambda r: self._pair_scores[r][self._profile])
        self._missing_adapters = []
        for stage, combo in self.device_combos.items():
            auto = self._automatic.for_stage(stage)
            key = dict(cpu="cpu", gpu=auto.key, custom=saved[stage], auto="auto")[mode]
            with QSignalBlocker(combo):
                combo.clear()
                suffix = auto.short_label if self._inventory_ready else "检测中…"
                combo.addItem("自动择优 · " + suffix, "auto")
                combo.addItem(CPU.label, "cpu")
                for device in self.available.choices(stage):
                    combo.addItem(device.label, device.key)
                    combo.setItemData(combo.count() - 1, device.label, Qt.ToolTipRole)
                idx = combo.findData(key)
                if stage == "translate" and self.language_pair != DEFAULT_PAIR and key.startswith("dml:"):
                    idx = combo.findData("cpu")
                if idx < 0 and self._inventory_ready:
                    self._missing_adapters.append("识别" if stage == "ocr" else "翻译")
                    idx = combo.findData("cpu")
                combo.setCurrentIndex(-1 if self._gpu_blocked else max(0, idx))
                combo.setPlaceholderText("无可用的 GPU 组合")
                combo.setEnabled(mode in ("custom", "auto"))
                combo.setToolTip(combo.currentText() + "\n同型号显卡的编号由各推理后端分配，可能与任务管理器不同。")
        self.show_device_info()
        self._show_results(scores)

    def _show_results(self, scores):
        tuned = self.measurements.read(Job("threads"), self.language_pair)
        title = f"自动择优 · 推荐 {tuned['threads']} 线程" if tuned else "自动择优"
        self.thread_combo.setItemText(0, title)
        if self._gpu_blocked:
            self.calibration_detail.setText("此语言组合没有可用的双阶段 GPU 加速。请切换分工或语言。")
            return
        lines = []
        if tuned and self._mode() != "gpu":
            lines.extend(f"CPU {n} 线程  {ms:.1f} ms" for n, ms in tuned["scores"].items()
                         if isinstance(ms, (int, float)))
        if self.group_plan.mode == "auto" and self._mode() != "gpu":
            self.group_button.setText("自动择优 · 按画面与性能调整…")
        batches = self.measurements.read(Job("batches"), self.language_pair, self._thread_count())
        if batches and self.group_plan.mode == "auto" and self._mode() != "gpu":
            count = self._thread_count()
            native = self.measurements.parallel(self.language_pair, count)
            groups = self.measurements.runtime_plan(self.language_pair, count, CPU).groups
            total = len(groups) or (2 if native else 1)
            lines.append(f"CPU 多行翻译 · 推荐 {total} 组    单组 {batches['single_ms']:.1f} ms")
            if batches.get("dual_ms"):
                lines.append(f"  双批 {batches['dual_ms']:.1f} ms")
            for sizes, duration in batches.get("group_scores", {}).items():
                if isinstance(duration, (float, int)):
                    lines.append(f"  {sizes} 线程  {duration:.1f} ms")
            if self.selected_devices().translate == CPU:
                self.group_button.setText(f"自动择优 · 多行推荐 {total} 组…")
        winners = []
        for stage, title in (("ocr", "识别"), ("translate", "翻译")):
            selected = self.selected_devices().for_stage(stage)
            for device in (CPU, *self.available.choices(stage)):
                ms = scores[stage].get(device.key)
                if ms and (self._mode() != "gpu" or device != CPU):
                    lines.append(f"{title}  {device.short_label}  {ms:.1f} ms")
                    if device == selected:
                        winners.append(f"{title} {ms:.1f} ms")
        for devices, timings in self._pair_scores.items():
            source = devices.ocr.short_label
            target = devices.translate.short_label
            lines.append(f"{source} → {target}")
            lines.append("    " + "    ".join(f"{label} {timings[key]:.0f} ms"
                                               for key, label in PROFILE_NAMES.items()))
        self.calibration_detail.setToolTip("\n".join(lines))
        if self._automatic in self._pair_scores:
            times = self._pair_scores[self._automatic]
            info = (f"当前场景 · {PROFILE_NAMES[self._profile]}    {len(self._pair_scores)} 组实测    "
                    + "    ".join(f"{label} {times[key]:.0f} ms" for key, label in PROFILE_NAMES.items())
                    + "    ·    悬停查看各组合")
        elif winners:
            info = "内置样本测速    " + "    ".join(winners) + "    ·    悬停查看详情"
        elif self._inventory_ready:
            info = ("自动测速使用内置字幕和网页样本，可随时停止。结果仅保存在本机。" if self._auto_tune
                    else "可点击「重新测速」在本机测试当前分工和语言。")
        else:
            info = "正在读取本机可用设备…"
        if self.group_warning:
            info = self.group_warning + "  " + info
        if self.group_plan.groups and self._mode() != "gpu":
            if self.selected_devices().translate != CPU:
                info = "已指定显卡翻译。切换到 CPU 翻译后启用分组线程。  " + info
            elif self.device_combos["translate"].currentData() == "auto":
                info = "已按手动分组使用 CPU 翻译。  " + info
        self.calibration_detail.setText(info)

    def selected_devices(self):
        if self._gpu_blocked:
            raise ValueError("当前语言组合无法仅用 GPU 完成识别和翻译。")
        return Devices(**{stage: self._automatic.for_stage(stage) if combo.currentData() == "auto"
                          else self.available.resolve(stage, combo.currentData())
                          for stage, combo in self.device_combos.items()})

    def change_device(self, stage):
        combo = self.device_combos[stage]
        key = combo.currentData()
        if not key:
            return
        retry = bool(self._fallback_notice)
        self.cancel_calibration()
        # Picking one stage directly from automatic mode opts into custom routing.
        self._routing = AdaptiveRoutes()
        if self._mode() == "auto":
            other = "ocr" if stage == "translate" else "translate"
            self._temporary_devices.pop(other, None)
            self.settings.setValue("devices/" + other, "auto")
        if ":session-" in key:
            self._temporary_devices[stage] = key
        else:
            self._temporary_devices.pop(stage, None)
        self.settings.setValue("performance/mode", "custom")
        self.settings.setValue(f"devices/{stage}", "auto" if ":session-" in key else key)
        self.populate_devices()
        self._apply_plan(retry)
        self._retune_after_edit()
