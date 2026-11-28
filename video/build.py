"""Assemble the final video: raw take + narration at scene offsets + burned-in captions.

    python video/build.py      ->  video/out/ops-agent-demo.mp4  (1920x1080, H.264 + AAC)
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

HERE = Path(__file__).parent
WORK = HERE / "work"
OUT = HERE / "out"
LEAD = 0.35  # narration starts shortly after each scene begins


def chunks(text: str, max_chars: int = 78) -> list[str]:
    """Caption-sized pieces, split at sentence then clause boundaries."""
    parts = re.split(r"(?<=[.!?:])\s+", text.replace("A.I.", "AI"))
    out: list[str] = []
    for p in parts:
        while len(p) > max_chars:
            cut = max(p.rfind(", ", 0, max_chars), p.rfind(" and ", 0, max_chars), p.rfind(" ", 0, max_chars))
            out.append(p[: cut + (1 if p[cut] == "," else 0)].strip())
            p = p[cut + 1 :].strip()
        if p:
            out.append(p)
    return out


def ts(t: float) -> str:
    h, rem = divmod(max(t, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def main() -> None:
    script = {s["id"]: s for s in json.loads((HERE / "script.json").read_text())["scenes"]}
    durations = json.loads((WORK / "durations.json").read_text())
    tl = json.loads((WORK / "timeline.json").read_text())
    OUT.mkdir(exist_ok=True)
    # Skip whatever was recorded before the first scene (page warm-up, sandbox reset).
    skip = tl["scenes"][0]["start"]
    for sc in tl["scenes"]:
        sc["start"] -= skip
    tl["total"] -= skip

    # --- captions (ASS, so the style is Apple-calm: white on a soft dark pill) ---
    events = []
    for sc in tl["scenes"]:
        start, dur = sc["start"] + LEAD, durations[sc["id"]]
        pieces = chunks(script[sc["id"]]["say"])
        total = sum(len(p) for p in pieces)
        t = start
        for p in pieces:
            d = dur * len(p) / total
            events.append(f"Dialogue: 0,{ts(t)},{ts(t + d)},Cap,,0,0,0,,{p}")
            t += d
    ass = WORK / "captions.ass"
    ass.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Cap,Roboto,40,&H00FFFFFF,&H00FFFFFF,&H5A1D1D1F,&H5A1D1D1F,0,0,0,0,100,100,0,0,3,14,0,2,160,160,56,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n" + "\n".join(events) + "\n"
    )

    # --- narration mixed at scene offsets ---
    inputs, filters, labels = ["-ss", f"{skip:.3f}", "-i", str(WORK / "raw.webm")], [], []
    for i, sc in enumerate(tl["scenes"], start=1):
        inputs += ["-i", str(WORK / "audio" / f"{sc['id']}.wav")]
        ms = int((sc["start"] + LEAD) * 1000)
        filters.append(f"[{i}:a]adelay={ms}|{ms},aresample=48000[a{i}]")
        labels.append(f"[a{i}]")
    filters.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0,loudnorm=I=-16:TP=-1.5[aout]")
    filters.append(f"[0:v]scale=1920:1080:flags=lanczos,fps=30,ass={ass}[vout]")

    out = OUT / "ops-agent-demo.mp4"
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs,
        "-filter_complex", ";".join(filters), "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "slow", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", "-t", f"{tl['total']:.2f}", str(out),
    ]
    subprocess.run(cmd, check=True)
    dur = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)],
                         capture_output=True, text=True).stdout.strip()
    print(f"✓ {out} ({float(dur):.1f}s)")


if __name__ == "__main__":
    main()
