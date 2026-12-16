"""Check an optional speech ZIP and source or packaged worker with synthetic audio only."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from linguaglass.video_audio_pack import install, root_directory, remove


SYNTHESIS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  $voice = $s.GetInstalledVoices() | Where-Object {$_.Enabled -and $_.VoiceInfo.Culture.Name -eq 'en-US'} | Select-Object -First 1
  if (-not $voice) {throw 'An English SAPI voice or --wav is required'}
  $s.SelectVoice($voice.VoiceInfo.Name)
  $s.SetOutputToWaveFile((Join-Path $PWD 'test.wav'), (New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000,16,1)))
  $s.Speak('Please open the door and turn on the light. Thank you very much.')
} finally { $s.Dispose() }
"""


def exercise(args):
    cmd = [str(args.exe.resolve())] if args.exe else [sys.executable, "-B", str(ROOT / "main.py")]
    cmd.append("--video-audio-worker")
    with TemporaryDirectory(prefix="yimu-audio-") as temp:
        local = Path(temp, "英语临时测试")
        os.environ["LOCALAPPDATA"] = str(local)
        root = root_directory()
        if not root.resolve().is_relative_to(Path(temp).resolve()):
            raise RuntimeError("Expected a new temporary profile")
        install(root, args.package)
        try:
            opts = dict(cwd=temp, timeout=60, creationflags=subprocess.CREATE_NO_WINDOW)
            if not args.wav:
                shell = Path(os.environ["SystemRoot"], "System32/WindowsPowerShell/v1.0/powershell.exe")
                subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", SYNTHESIS],
                               check=True, **opts)
            with wave.open(str(args.wav or Path(temp, "test.wav")), "rb") as wav:
                if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (16000, 1, 2):
                    raise ValueError("Expected a 16 kHz mono 16-bit PCM fixture")
                pcm = wav.readframes(16000 * 30)
            result = subprocess.run(cmd, input=pcm + bytes(64000), capture_output=True, **opts)
            rows = [json.loads(line) for line in result.stdout.splitlines()]
            if result.returncode or not rows or rows[0][0] != "ready":
                raise RuntimeError("Speech worker startup failed")
            transcripts = [text for kind, text in rows if kind == "text"]
            if not any("open the door" in line for line in transcripts):
                raise RuntimeError("Missing keyword in synthetic fixture")
            print(f"Speech worker verified using synthetic PCM, {len(transcripts)} updates.")
        finally:
            remove(root)
        if root.exists():
            raise RuntimeError("Speech component was not removed")
        print("Speech package installation and removal verified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=ROOT / "artifacts/AB-audio/译幕-AB-英语语音包.zip")
    parser.add_argument("--exe", type=Path, help="Folder build's inner application executable")
    parser.add_argument("--wav", type=Path, help="16 kHz mono PCM synthetic clip saying 'open the door'")
    exercise(parser.parse_args())
