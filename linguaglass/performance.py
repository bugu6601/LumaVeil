"""Local, cancellable calibration. Each native driver runs in its own child."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
import sys
from uuid import uuid4

from PySide6.QtCore import QObject, QProcess, QTemporaryDir, QTimer, Signal

from .cpu_runtime import available_threads, cpu_threads
from .devices import CPU, Device, Devices
from .languages import DEFAULT_PAIR, validate_pair
from .grouping import GroupPlan, DEFAULT_GROUPS


def _cpu_name():
    if sys.platform == "win32":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as key:
                return winreg.QueryValueEx(key, "ProcessorNameString")[0]
        except OSError:
            pass
    return os.environ.get("PROCESSOR_IDENTIFIER", "")


@dataclass(frozen=True)
class Job:
    stage: str
    device: Device = CPU
    translator: Device | None = None

    @property
    def label(self):
        if self.stage == "threads":
            return "CPU 翻译线程"
        if self.stage == "batches":
            return "CPU 单组与多组翻译"
        if self.stage == "pair":
            return f"组合 · {self.device.short_label} → {self.translator.short_label}"
        stage = "文字识别" if self.stage == "ocr" else "文本翻译"
        return f"{stage} · {self.device.short_label}"


def run_job(request, output):
    """The helper only processes built-in samples, never the screen or clipboard."""
    try:
        data = json.loads(request)
        pair = validate_pair(*data["pair"])
        plan = GroupPlan.parse(data["group_plan"]) if "group_plan" in data else DEFAULT_GROUPS
        if plan.groups and plan.total != data["threads"]:
            raise ValueError("分组线程总数不匹配。")
        if data["stage"] == "threads":
            from .thread_tuning import tune_threads
            result = tune_threads(*pair)
        elif data["stage"] == "batches":
            from .batch_tuning import tune_groups
            result = tune_groups(cpu_threads(data["threads"]))
        elif data["stage"] == "pair":
            from .pair_benchmark import measure_pair
            devices = Devices(Device(**data["device"]), Device(**data["translator"]))
            result = measure_pair(devices, *pair, cpu_threads(data["threads"]),
                                  parallel=data.get("parallel", False), group_plan=plan)
        else:
            from .workload import measure_stage
            device = Device(**data["device"])
            result = measure_stage(data["stage"], device, *pair, cpu_threads(data["threads"]), group_plan=plan)
        Path(output).write_text(json.dumps(result, ensure_ascii=False), "utf-8")
        return 0
    except Exception:
        return 1


def valid_ms(value):
    return type(value) in (int, float) and isfinite(value) and value > 0


class Measurements:
    """Key results by model family, CPU budget and stable adapter identifier."""
    def __init__(self, settings):
        self.settings = settings
        self.group_plan = DEFAULT_GROUPS
        self.fixed_ocr = None
        self.hardware = (_cpu_name(), available_threads())
        self.session = uuid4().hex
        try:
            saved = json.loads(settings.value("performance/results", "{}", type=str))
        except (ValueError, TypeError):
            saved = {}
        self.saved = saved if isinstance(saved, dict) else {}
        self.failed = set()

    def reset_anonymous_devices(self):
        self.session = uuid4().hex

    def key(self, job, pair, count):
        model = "argos" if pair == DEFAULT_PAIR else "m2m"
        if job.stage == "ocr":
            model = {"ru": "eslav", "uk": "eslav", "ko": "ko"}.get(pair[0], "base")
        device = job.device
        token = self.session if ":session-" in device.key else ""
        n = count if job.stage in ("translate", "batches") and device == CPU else 0
        fingerprint = (1, self.hardware, model, job.stage, device.key, device.name, n, token)
        if job.stage in ("threads", "batches") and self.fixed_ocr is not None:
            ocr = self.fixed_ocr
            fingerprint += ("fixed-ocr", ocr.key, ocr.name,
                            self.session if ":session-" in ocr.key else "")
        if job.stage == "batches":
            fingerprint += ("groups-v2",)
        if device == CPU and self.group_plan != DEFAULT_GROUPS:
            if job.stage == "ocr":
                fingerprint += ("workers", self.group_plan.workers)
            if job.stage == "translate" and self.group_plan.groups:
                fingerprint += ("split", self.group_plan.groups)
        if job.stage == "pair":
            ocr_key = self.key(Job("ocr", device), pair, count)
            tr_key = self.key(Job("translate", job.translator), pair, count)
            fingerprint = ("pair-v1", ocr_key, tr_key,
                           job.translator == CPU and self.parallel(pair, count))
            if job.translator == CPU and self.group_plan == DEFAULT_GROUPS:
                groups = self.runtime_plan(pair, count, CPU).groups
                if groups:
                    fingerprint += ("grouped", groups)

        return sha256(repr(fingerprint).encode()).hexdigest()[:24]

    def read(self, job, pair, count=0):
        key = self.key(job, pair, count)
        if key in self.failed:
            return None
        value = self.saved.get(key)
        if job.stage == "pair":
            from .routing import PROFILES
            if isinstance(value, dict) and all(valid_ms(value.get(p)) for p in PROFILES):
                return value
            return None
        if job.stage == "batches":
            if (isinstance(value, dict) and type(value.get("parallel")) is bool
                    and valid_ms(value.get("single_ms"))
                    and (valid_ms(value.get("dual_ms")) or
                         (not value["parallel"] and value.get("dual_ms") is None))
                    and isinstance(value.get("group_scores", {}), dict)):
                return value
            return None
        if job.stage == "threads":
            if isinstance(value, dict) and type(value.get("threads")) is int:
                n = value["threads"]
                scores = value.get("scores")
                if (1 <= n <= self.hardware[1] and isinstance(scores, dict)
                        and valid_ms(scores.get(str(n)))):
                    return value
            return None
        return value if valid_ms(value) else None

    def _group_winner(self, pair, count):
        """Only use measured, in-budget splits with a meaningful warm gain."""
        if self.group_plan != DEFAULT_GROUPS or pair != DEFAULT_PAIR or count < 2:
            return False, ()
        result = self.read(Job("batches"), pair, count)
        if not result:
            return False, ()
        candidates = []
        if count % 2 == 0 and result["parallel"] and valid_ms(result.get("dual_ms")):
            candidates.append((result["dual_ms"], 2, True, ()))
        for number in range(2, min(count, 4) + 1):
            base, extra = divmod(count, number)
            groups = tuple(base + int(i < extra) for i in range(number))
            key = "+".join(map(str, groups))
            ms = result.get("group_scores", {}).get(key)
            if valid_ms(ms):
                candidates.append((ms, number, False, groups))
        if candidates:
            best, _, parallel, groups = min(candidates)
            if best <= .9 * result["single_ms"]:
                return parallel, groups
        return False, ()

    def parallel(self, pair, count):
        return self._group_winner(pair, count)[0]

    def runtime_plan(self, pair, count, translator):
        if self.group_plan == DEFAULT_GROUPS and translator == CPU:
            groups = self._group_winner(pair, count)[1]
            if groups:
                return GroupPlan("manual", groups)
        return self.group_plan

    def count(self, pair, manual):
        tuned = self.read(Job("threads"), pair)
        return cpu_threads(manual or (tuned and tuned["threads"]) or None)

    def scores(self, inventory, pair, count):
        scores = {}
        for stage in ("ocr", "translate"):
            scores[stage] = {device.key: ms for device in (CPU, *inventory.choices(stage))
                             if (ms := self.read(Job(stage, device), pair, count))}
        return scores

    def pair_scores(self, routes, pair, count):
        return {r: ms for r in routes
                if (ms := self.read(Job("pair", r.ocr, r.translate), pair, count))}

    def save(self):
        self.saved = dict(list(self.saved.items())[-128:])
        self.settings.setValue("performance/results", json.dumps(self.saved, ensure_ascii=False))


class Calibration(QObject):
    progress = Signal(str)
    finished = Signal(int, int)

    def __init__(self, parent, measurements):
        super().__init__(parent)
        self.data = measurements
        self.folder = None
        self.process = None
        self.errors = 0
        self.timeout = QTimer(self)
        self.timeout.setSingleShot(True)
        self.timeout.timeout.connect(self._timeout)

    @property
    def busy(self):
        return self.folder is not None

    def start(self, jobs, pair, manual, force=False, *, combinations=None):
        if self.busy or not jobs:
            return
        self.jobs = list(jobs)
        self.combinations = combinations
        self.original = (dict(self.data.saved), set(self.data.failed))
        self.pair, self.manual, self.force = pair, manual, force
        self.total = len(self.jobs)
        self.passed = self.errors = 0
        self.folder = QTemporaryDir()
        if not self.folder.isValid():
            self.folder = None
            self.finished.emit(0, 1)
            return
        self._next()

    def _next(self):
        if not self.busy:
            return
        while self.jobs:
            job = self.jobs.pop(0)
            count = self.data.count(self.pair, self.manual)
            key = self.data.key(job, self.pair, count)
            if (not self.force and (key in self.data.failed or
                                    self.data.read(job, self.pair, count) is not None)):
                continue
            self.current = job, count, key
            step = self.total - len(self.jobs)
            self.output = Path(self.folder.filePath(f"{job.stage}-{step}.json"))
            run = self.folder
            self.progress.emit(f"正在测速  {step} / {self.total}    {job.label}")
            if self.folder is not run:  # A synchronous slot cancelled or replaced this run.
                return
            plan = self.data.runtime_plan(self.pair, count, job.translator)
            args = ["--measure-stage", json.dumps(dict(pair=self.pair, threads=count,
                                                       group_plan=asdict(plan),
                                                       parallel=job.translator == CPU and self.data.parallel(self.pair, count),
                                                       **asdict(job))), str(self.output)]
            if not getattr(sys, "frozen", False):
                args.insert(0, str(Path(__file__).resolve().parents[1] / "main.py"))
            process = QProcess(self)
            self.process = process
            process.finished.connect(lambda code, status: self._done(
                process, code == 0 and status == QProcess.NormalExit))
            process.errorOccurred.connect(lambda err: self._done(process, False)
                                          if err == QProcess.FailedToStart else None)
            self.timeout.start({"threads": 150000, "pair": 150000}.get(job.stage, 75000))
            process.start(sys.executable, args)
            return
        # Only rank combinations after thread and single-stage probes. Reuse
        # the same cancellation snapshot throughout both phases.
        if self.combinations is not None:
            build, self.combinations = self.combinations, None
            self.jobs = build()
            self.total = len(self.jobs)
            if self.jobs:
                self._next()
                return
        self.folder = None
        if self.passed or self.errors:
            self.data.save()
        self.finished.emit(self.passed, self.errors)

    def _done(self, process, ok):
        if process is not self.process or not self.busy:
            return
        self.timeout.stop()
        self.process = None
        process.deleteLater()
        job, count, key = self.current
        try:
            value = json.loads(self.output.read_text("utf-8")) if ok else None
        except (OSError, ValueError):
            value = None
        self.data.failed.discard(key)
        # Refresh insertion order so trimming the oldest entries keeps this run.
        self.data.saved.pop(key, None)
        self.data.saved[key] = value
        if self.data.read(job, self.pair, count) is None:
            self.data.saved.pop(key, None)
            self.data.failed.add(key)
            self.errors += 1
        else:
            self.passed += 1
        self._next()

    def _timeout(self):
        if self.process is not None:
            self.process.kill()

    def cancel(self):
        self.timeout.stop()
        if self.busy:
            self.data.saved, self.data.failed = self.original
        process, self.process = self.process, None
        if process:
            process.kill()
            process.waitForFinished(1500)
            process.deleteLater()
        self.folder = None
