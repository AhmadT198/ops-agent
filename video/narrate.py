"""Synthesise one narration clip per scene with Piper (offline TTS); write durations.

    uv run --with piper-tts python video/narrate.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import wave
from pathlib import Path

HERE = Path(__file__).parent
WORK = HERE / "work"
VOICE = WORK / "voices" / "en_US-ryan-high.onnx"


def main() -> None:
    script = json.loads((HERE / "script.json").read_text())
    (WORK / "audio").mkdir(parents=True, exist_ok=True)
    durations = {}
    for s in script["scenes"]:
        out = WORK / "audio" / f"{s['id']}.wav"
        subprocess.run(
            [sys.executable, "-m", "piper", "-m", str(VOICE), "-f", str(out), "--length-scale", "1.02",
             "--sentence-silence", "0.25"],
            input=s["say"].encode(), check=True, capture_output=True,
        )
        with wave.open(str(out)) as w:
            durations[s["id"]] = round(w.getnframes() / w.getframerate(), 2)
        print(f"{s['id']:<8} {durations[s['id']]:5.1f}s")
    (WORK / "durations.json").write_text(json.dumps(durations, indent=1))
    print(f"total narration {sum(durations.values()):.1f}s")


if __name__ == "__main__":
    main()
