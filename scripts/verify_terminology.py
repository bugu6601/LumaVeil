"""Replay fixed application, rate and hardware labels with the installed CPU model."""
import argparse
import json
from pathlib import Path
import sys
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SAMPLES = """TRAE CN|TRAECN|TRAE  CN|TRAE CN (4)|TRAE CN.exe|TRAE|NVIDIA (5)|NVIDIA GeForce RTX 3060|Google|0.2 MB/秒
0.2MB/秒|0.2 MB/s|84 Mbps|1.0 KB/秒|4.8 MB/s|18.0 MB|20.6 GB ( 4.0 GB )|3.6 GHz|52%|Read speed 0.2 MB/秒
Download speed 0.2 MB/s|0.2 MB/秒 已用|The rate is 0.2 MB/s.|NVIDIA|Nvidia|NVIDIA Corporation|NVIDIA App
NVIDIA Control Panel|NVIDIA GeForce RTX 4060 Laptop GPU|NVIDIA GeForce RTX 4070 Ti SUPER
NVIDIA Container|NVIDIA Display Container LS|NVIDIA Graphics Driver|NVIDIA GeForce Experience
NVIDIA® GeForce RTX™ 5080|NVIDIA GPU|NVIDIA driver|Update your NVIDIA graphics driver.|GeForce RTX 4090
NVIDIA Broadcast|NVIDIA DLSS|NVlDlA|Intel|Intel Corporation|Intel(R) Core(TM) i7-14700HX
Intel(R) UHD Graphics|Intel Arc Graphics|AMD|AMD Ryzen 7 8845HS|AMD Radeon Graphics|AMD Software
Qualcomm|MediaTek|Realtek|Dell|ASUS|Lenovo|Huawei|Samsung|Sony|Kingston|Seagate|Logitech|Microsoft
Microsoft Corporation|Google Chrome|Microsoft Edge|Mozilla Firefox|Task Manager|File Explorer
Windows Explorer|Windows Security|Windows Update|BitLocker|Notepad|Calculator|Paint|Settings
Control Panel|Device Manager|Network|Disk|Computer|This PC|Recycle Bin|Open file location|End task
Efficiency mode|Processes|Performance|Startup apps|App history|Users|Details|Services|Memory|CPU speed
CPU usage|GPU usage|Active time|Read speed|Write speed|Average response time|Ethernet|Send|Receive
Shared GPU memory|Dedicated GPU memory|GPU Memory|GPU engine|Name|Status|Publisher|Power usage
Power usage trend|Architecture|Command line|Run new task|Resource Monitor|Background processes
Windows processes|Apps|Search|Downloads|Download|Install|Update|Uninstall|Browse|Support|Options
Language|English|Chinese|United States|English (United States)|English (US)|Chinese (Simplified)|Unknown
OK|Cancel|Retry|Continue|Yes|No|Exit|Save|Back|Refresh|Home|Today|Yesterday|Documents|Pictures|Music
Videos|Desktop|Folder|File|Size|Type|Date modified|Properties|View|Copy|Paste|Cut|Delete|Edit|Share|Open
Close|Help|Tools|About|Account|My account|Profile|Downloads folder|Recycle bin|Run as administrator
General|Security|Privacy|Windows Tools|Compatibility|Notifications|Appearance|Display|Accessibility
Gaming|System|Personalization|Battery|Storage|Bluetooth|Wi-Fi|Audio|Sound|Volume|Time|Region|Internet
Keyboard|Mouse|Touchpad|Pictures library|Game settings|Graphics settings|Graphics|Frame rate
Texture quality|Ray tracing|Motion blur|Resolution|Vertical sync|Fullscreen|Windowed|Borderless
Start game|New game|Continue game|Resume game|Load game|Save game|Quit game|Main menu|Multiplayer
Single player|Achievements|Inventory|Skills|Map|Game over|Skip|Exit to desktop|More|Show more options
Open with|Sort by|Group by|New folder|Quick access|Local Disk|Rename|Extract all|Sign in|Sign out
Subscribe|Related|Home page|History|Bookmarks|Extensions|Find|Favorites|Translate|English language
Software|Hardware|Version|Manufacturer|Driver version|Driver date|Loading|Running|Suspended|Enabled
Disabled|Connected|Disconnected|Not responding|Online|Offline|Battery saver|Install now|Open settings
Download now|Real-time protection|Microsoft Windows|Visual Studio Code|Steam|YouTube|GitHub|OneDrive
Zoom|Firefox|WeChat|Discord|Password|Username|Apps and features|Clear cache|Feedback|Next|Previous|Play
Pause|Stop|Start|Proxy|Server|Location|Link|Sign up|Connection|Bandwidth|Network speed|Utilization|Cores
Threads|Speed|Base speed|Logical processors|Virtualization|Sockets|Uptime|Maximum speed|Cache
Temperature|GPU temperature|Power|Bandwidth usage|High|Low|Normal|Very high|Very low|Medium|Priority
User name|0.2 MB/ 秒|0.2ＭＢ／秒|NVIDIA® GeForce RTX™ 4090|NVIDIA GeForce RTX 5080 Laptop GPU|NVIDlA
TRAE   CN|TRAE CN (5)|The download speed is 3.4 MB/s.|English (United Kingdom)""".replace("\n", "|").split("|")


def check():
    import linguaglass
    from linguaglass.quick_text import _Request, _translate
    from linguaglass.glossary import BUILTINS
    from linguaglass.languages import DEFAULT_PAIR
    from linguaglass.translation import LocalTranslator

    original = LocalTranslator.translate
    calls = []

    def capture(engine, batch):
        calls.extend(batch)
        return original(engine, batch)

    results = {}
    with patch.object(LocalTranslator, "translate", capture):
        for i in range(0, len(SAMPLES), 60):
            group = SAMPLES[i:i+60]
            job = _Request("\n".join(group), DEFAULT_PAIR, None, frozenset(), tuple(BUILTINS.values()), (), False)
            target, error = _translate(job, lambda: False)
            assert len(group) == len(target.splitlines()) and not error
            results.update(zip(group, target.splitlines()))

    expected = {
        "TRAE CN": "TRAE CN", "TRAECN": "TRAE CN", "TRAE CN (5)": "TRAE CN (5)",
        "NVIDIA": "英伟达", "Nvidia": "英伟达", "NVIDlA": "英伟达", "NVlDlA": "英伟达",
        "NVIDIA Control Panel": "英伟达控制面板", "NVIDIA GPU": "英伟达显卡",
        "NVIDIA GeForce RTX 4060 Laptop GPU": "英伟达 GeForce RTX 4060 笔记本电脑显卡",
        "0.2 MB/秒": "0.2 兆字节/秒", "0.2MB/秒": "0.2 兆字节/秒", "0.2 MB/s": "0.2 兆字节/秒",
        "84 Mbps": "84 兆比特/秒", "18.0 MB": "18.0 MB", "20.6 GB ( 4.0 GB )": "20.6 GB ( 4.0 GB )",
        "The rate is 0.2 MB/s.": "速率为 0.2 兆字节/秒。", "Google": "谷歌", "Home": "主页",
        "OK": "确定", "Threads": "线程", "Google Chrome": "谷歌浏览器", "Microsoft Edge": "微软 Edge 浏览器",
        "English (United States)": "英语（美国）", "Chinese (Simplified)": "简体中文",
        "This PC": "此电脑", "Resolution": "分辨率", "Mouse": "鼠标", "Gaming": "游戏",
    }
    failures = {s: [t, results.get(s)] for s, t in expected.items() if results.get(s) != t}
    suspicious = {s: t for s, t in results.items() if "甲基溴" in t or "那瓦加" in t or
                  ("(" not in s and any(u in t for u in ("（中文）", "(中文)", "（美国）", "(美国)", "（英语）")))}
    return dict(version=linguaglass.__version__, samples=len(results), model_rows=len(calls),
                assertions=len(expected), failures=failures, suspicious=suspicious, results=results, calls=calls)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    sys.dont_write_bytecode = True
    sys.path.insert(0, str((args.baseline or ROOT).resolve()))
    report = check()
    print({k: v for k, v in report.items() if k not in {"results", "calls", "failures", "suspicious"}})
    print("mismatches", len(report["failures"]), "suspect", len(report["suspicious"]))
    if args.report:
        dest = args.report.resolve()
        if dest.suffix != ".json" or "backups" in (k.casefold() for k in dest.parts):
            parser.error("Choose a JSON report outside backups")
        dest.parent.mkdir(exist_ok=True, parents=True)
        dest.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    if not args.baseline and (report["failures"] or report["suspicious"]):
        raise SystemExit(1)
