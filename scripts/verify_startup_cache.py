"""Run two isolated, hidden launches. Optional argument is the AB launcher or inner EXE."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def verify(exe=None):
    root = Path(__file__).resolve().parents[1]
    command = ([str(exe.resolve())] if exe else
               [sys.executable, "-B", "-X", "utf8", str(root / "main.py")])
    reports = []
    with tempfile.TemporaryDirectory(prefix="yimu-startup-") as folder:
        env = dict(os.environ, LOCALAPPDATA=folder)
        env.pop("YIMU_READY_EVENT", None)
        # The real display check needs the native Windows backend. The
        # --check-launch path hides all windows and never starts a capture.
        env.pop("QT_QPA_PLATFORM", None)
        for index in (1, 2):
            output = Path(folder) / f"launch-{index}.json"
            completed = subprocess.run([*command, "--check-launch", str(output)],
                                       cwd=folder, env=env, timeout=300,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            report = json.loads(output.read_text("utf-8")) if output.is_file() else {}
            if (completed.returncode or report.get("passed") is not True
                    or report.get("reused") is not (index == 2)
                    or report.get("health_ran") is not (index == 1)
                    or report.get("gpu_probe") is not False
                    or report.get("tune_scheduled") is not (index == 1)):
                raise RuntimeError(f"第 {index} 次启动失败，进程退出码 {completed.returncode}，报告 {report}")
            reports.append(report)
    assert reports[0]["gpu_counts"] == reports[1]["gpu_counts"]
    return dict(passed=True, first=reports[0], second=reports[1])


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("exe", nargs="?", type=Path)
    cli.add_argument("--report", type=Path)
    args = cli.parse_args()
    payload = json.dumps(verify(args.exe), indent=2, ensure_ascii=False)
    print(payload)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(payload, encoding="utf8")
