"""The narration: one clip per line of script.json, in the faceless channel's "Anchor" voice (a Qwen3-TTS 1.7B clone
of a reference recording, voiced on a free Colab T4 with that project's tools).

    python3 video/voice.py job        # writes work/anchor/sentences.json and the Colab job (job.tgz)
    # then, from ../faceless-channel (its tools, its signed-in colab CLI):
    #   UPLOAD="<repo>/video/work/anchor/job/job.tgz:/content/job.tgz" \\
    #     tts-lab/colab_run.sh tts-lab/voice_episode.ipynb /content/clips.zip <repo>/video/work/anchor/job/clips.zip
    python3 video/voice.py install    # unzips the clips into work/audio and writes work/durations.json
    python3 video/voice.py tighten    # only redoes the trimming of long pauses (install does it too)
    python3 video/voice.py job --only outbox --seed 3   # re-voice one line differently

The reference voice and the faceless-channel tools are not in this repo (FACELESS points at them). After voicing,
check every clip against its line: tts-lab/check_clips.py <clips dir> <sentences.json> transcribes and compares.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import wave
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
WORK = HERE / "work"
ANCHOR = WORK / "anchor"
PAUSE = 0.32  # the longest pause left inside a line, as in the Lead Router short
FACELESS = Path(os.environ.get("FACELESS", HERE.parent.parent / "faceless-channel"))
REF = FACELESS / "tts-lab" / "jobs" / "ep1"  # ref.wav + ref.txt: the Anchor voice


def job(args: list[str]) -> None:
    ANCHOR.mkdir(parents=True, exist_ok=True)
    scenes = json.loads((HERE / "script.json").read_text())["scenes"]
    (ANCHOR / "sentences.json").write_text(json.dumps([{"key": s["id"], "text": s["say"]} for s in scenes], indent=1))
    subprocess.run([str(FACELESS / ".venv" / "bin" / "python"), "-I", str(FACELESS / "tts-lab" / "make_voice_job.py"),
                    str(ANCHOR / "sentences.json"), str(REF / "ref.wav"), str(REF / "ref.txt"), str(ANCHOR / "job"), "--wpm", "170", *args], check=True)


def install() -> None:
    clips = ANCHOR / "clips"
    shutil.rmtree(clips, ignore_errors=True)
    with zipfile.ZipFile(ANCHOR / "job" / "clips.zip") as z:
        z.extractall(clips)
    tighten()


def tighten() -> None:
    """Copies the clips into work/audio with their edges and long pauses trimmed, and writes their lengths."""
    clips = ANCHOR / "clips"
    cut = {s["id"] for s in json.loads((HERE / "script.json").read_text())["scenes"] if s.get("cut")}
    audio = WORK / "audio"
    audio.mkdir(parents=True, exist_ok=True)
    durations = json.loads((WORK / "durations.json").read_text()) if (WORK / "durations.json").exists() else {}
    for f in sorted(clips.glob("*.wav")):
        out = audio / f.name
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(f), "-af",
                        "silenceremove=start_periods=1:start_threshold=-38dB:start_silence=0.03:"
                        f"stop_periods=-1:stop_threshold=-38dB:stop_duration={PAUSE}:stop_silence={PAUSE}", str(out)], check=True)
        with wave.open(str(out)) as w:
            durations[f.stem] = round(w.getnframes() / w.getframerate(), 2)
        print(f"{f.stem:<11} {durations[f.stem]:5.1f}s")
    (WORK / "durations.json").write_text(json.dumps(durations, indent=1))
    print(f"total narration {sum(d for k, d in durations.items() if k not in cut):.1f}s")


if __name__ == "__main__":
    {"job": lambda: job(sys.argv[2:]), "install": install, "tighten": tighten}[sys.argv[1]]()
