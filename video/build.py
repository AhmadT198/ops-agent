"""Edit the raw take into the final video. Same method as the Lead Router and Ask Your Data videos.

    python3 video/build.py   ->  video/out/ops-agent-demo.mp4 (1920x1080, H.264 + AAC), a poster and chapters

  1. an opening montage: quick cuts from the take, each with a push-in;
  2. the take at real speed. Only the blank moment while a page loads is cut.
Voice clips go where their scene starts, captions follow them, a chapter label opens each act, and soft UI sounds sit
on clicks and page changes, well under the voice.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).parent
WORK = HERE / "work"
OUT = HERE / "out"
PARTS = WORK / "parts"
FPS = 30
LEAD = 0.35  # a scene's line starts shortly after the scene does
HOOK_CUT = 0.8
HOOKS = [("run", 0.3, 0.6), ("draft", 0.5, 0.4), ("outbox", 0.4, 0.4), ("kill", 0.3, 0.6)]  # moment, where the push heads
# captions go where the page is empty: beside the draft card, or right of the opening panel; bottom centre elsewhere
STYLE = {"why": "CapSide", "edit": "CapSide", "crash": "CapSide", "approve": "CapSide", "reject": "CapSide", "trace": "CapSide",
         "title": "CapRight", "run": "CapRight"}
WIDTH = {"CapSide": 48, "CapRight": 62}  # characters per caption


def run(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args], check=True)


def enc() -> list[str]:
    return ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS), "-an"]


def chunks(text: str, max_chars: int = 78) -> list[str]:
    """Caption-sized pieces, split at sentence then clause boundaries."""
    out: list[str] = []
    for p in re.split(r"(?<=[.!?:])\s+", text):
        while len(p) > max_chars:
            if len(p) < max_chars * 1.35:  # a little too long: split near the middle, never leave one word alone
                cut = min((i for i, c in enumerate(p) if c == " "), key=lambda i: abs(i - len(p) / 2) - (16 if p[i - 1] == "," else 0))
                out.append(p[:cut].strip())
                p = p[cut:].strip()
                break
            # prefer a clause break (a comma, then " and ") in the second half of the line; else the last space
            cut = next((c for c in (p.rfind(", ", 0, max_chars), p.rfind(" and ", 0, max_chars)) if c > max_chars * 0.33), p.rfind(" ", 0, max_chars))
            out.append(p[: cut + (1 if p[cut] == "," else 0)].strip())
            p = p[cut + 1 :].strip()
        if p:
            out.append(p)
    return out


def ts(t: float) -> str:
    h, rem = divmod(max(t, 0), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


class Edit:
    def __init__(self, raw: Path, warmup: float):
        self.raw, self.warmup = raw, warmup
        self.parts: list[Path] = []
        self.length = 0.0
        self.pool, self.jobs = ThreadPoolExecutor(2), []  # the pieces don't depend on each other; more at once has run this computer out of memory

    def go(self, *args: str) -> None:
        self.jobs.append(self.pool.submit(run, *args))

    def wait(self) -> None:
        for j in self.jobs:
            j.result()  # raises if a piece failed

    def _part(self) -> Path:
        return PARTS / f"{len(self.parts):03d}.mp4"

    def seg(self, a: float, b: float, punch: dict | None = None) -> None:
        """The take from a to b (take seconds), at real speed; with `punch`, zooming in on a spot and back out."""
        if b - a < 0.04:
            return
        p = self._part()
        n = round((self.length + b - a) * FPS) - round(self.length * FPS)  # whole frames, so sound never drifts from picture
        vf = f"fps={FPS},scale=1920:1080:flags=lanczos"
        if punch:
            up, down = 0.75 * FPS, 0.6 * FPS
            ease = f"if(lt(on,{up}),1-pow(1-on/{up},3),if(gt(on,{n - down}),0.5+0.5*cos(PI*min(1,(on-{n - down})/{down})),1))"
            # aim so the target lands in the centre, kept inside the frame
            s = punch["scale"]
            aim = lambda c: min(1.0, max(0.0, (c - 0.5 / s) / (1 - 1 / s)))
            vf = (f"fps={FPS},scale=3840:2160:flags=lanczos,zoompan=z='1+{s - 1}*({ease})':x='(iw-iw/zoom)*{aim(punch['cx'])}'"
                  f":y='(ih-ih/zoom)*{aim(punch['cy'])}':d=1:s=1920x1080:fps={FPS}")
        self.go("-ss", f"{self.warmup + a:.3f}", "-i", str(self.raw), "-vf", vf + ",tpad=stop_mode=clone:stop_duration=1", "-frames:v", str(n), *enc(), str(p))
        self.parts.append(p)
        self.length += b - a

    def frame(self, t: float) -> Path:
        png = PARTS / f"f{t:08.3f}.png"
        run("-ss", f"{self.warmup + t:.3f}", "-i", str(self.raw), "-frames:v", "1", "-vf", "scale=1920:1080:flags=lanczos", str(png))
        return png

    def push(self, png: Path, dur: float, cx: float = 0.5, cy: float = 0.5, zoom: float = 0.05, back: bool = False) -> None:
        """A still held for dur seconds with an eased push-in towards (cx, cy). Upscaled first so the move doesn't jitter.
        back=True eases in and out again, so the take carries on from the held frame without a jump."""
        n = max(1, round(dur * FPS))
        z = f"1+{zoom}*(0.5-0.5*cos(2*PI*on/{n}))" if back else f"1+{zoom}*(1-pow(1-on/{n},3))"
        p = self._part()
        self.go("-loop", "1", "-i", str(png), "-vf",
            f"scale=7680:4320:flags=lanczos,zoompan=z='{z}':x='(iw-iw/zoom)*{cx}':y='(ih-ih/zoom)*{cy}':d={n}:s=1920x1080:fps={FPS}",
            "-frames:v", str(n), *enc(), str(p))
        self.parts.append(p)
        self.length += n / FPS


def main() -> None:
    scenes = [s for s in json.loads((HERE / "script.json").read_text())["scenes"] if not s.get("cut")]
    script = {s["id"]: s for s in scenes}
    durations = json.loads((WORK / "durations.json").read_text())
    tl = json.loads((WORK / "timeline.json").read_text())
    starts = {s["id"]: s["start"] for s in tl["scenes"]}
    ev = tl["events"]
    shutil.rmtree(PARTS, ignore_errors=True)
    PARTS.mkdir(parents=True)
    OUT.mkdir(exist_ok=True)
    e = Edit(WORK / "raw.mp4", tl["warmup"])

    # ---------- cuts: the blank moment while a page loads ----------
    whooshes = [x["t"] for x in ev if x["kind"] == "whoosh"]
    loads = [x["t"] for x in ev if x["kind"] == "loaded"]
    cuts = [(w + 0.15, next(l for l in loads if l > w)) for w in whooshes]
    cuts = sorted((a, b) for a, b in cuts if b - a > 0.05)

    # ---------- 1. opening montage ----------
    hooks = {x["name"]: x for x in ev if x["kind"] == "hook"}
    shown = [h for h in HOOKS if h[0] in hooks]
    for name, cx, cy in shown:
        e.push(e.frame(hooks[name]["t"] + hooks[name]["dt"]), HOOK_CUT, cx, cy, zoom=0.10)
    hook_len = e.length

    def out(t: float) -> float:
        """Take time -> output time."""
        return hook_len + t - sum(max(0.0, min(b, t) - a) for a, b in cuts if a < t)

    # ---------- 2. the take, minus the cuts, with zooms ----------
    punches = [(x["t"], x["t"] + x["dur"], x) for x in ev if x["kind"] == "punch"]
    keep, cursor = [], 0.0
    for a, b in [*cuts, (tl["total"], tl["total"])]:
        keep.append((cursor, a))
        cursor = b
    for a, b in keep:
        for pa, pb, x in punches:
            if a <= pa and pb <= b + 0.05:
                e.seg(a, pa)
                e.seg(pa, min(pb, b), x)
                a = min(pb, b)
        e.seg(a, b)
    voice = [(s["id"], out(starts[s["id"]]) + LEAD) for s in scenes]

    # join the pieces
    e.wait()
    lst = PARTS / "list.txt"
    lst.write_text("".join(f"file '{p.name}'\n" for p in e.parts))
    picture = WORK / "picture.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(picture)], check=True)

    # ---------- captions and chapter labels ----------
    lines = []
    for clip, t in voice:
        s = script[clip]
        pieces = chunks(s.get("caption", s["say"]), WIDTH.get(STYLE.get(clip), 78))
        total = sum(len(p) for p in pieces)
        for p in pieces:
            d = durations[clip] * len(p) / total
            lines.append(f"Dialogue: 0,{ts(t)},{ts(t + d)},{STYLE.get(clip, 'Cap')},,0,0,0,,{p}")
            t += d
    chapters = [(0.0, "What Ops Agent is")]
    for s in scenes:
        if s.get("chapter") and s["id"] != "title":
            t = out(starts[s["id"]])
            chapters.append((t, s["chapter"]))
            # one text move for every label: rise 12 px and fade in (300 ms), fade out (200 ms)
            lines.append(f"Dialogue: 1,{ts(t + 0.2)},{ts(t + 2.2)},Chap,,0,0,0,,{{\\fad(300,200)\\move(36,84,36,72,0,300)}}{s['chapter']}")
    for x in ev:
        if x["kind"] == "note":
            lines.append(f"Dialogue: 1,{ts(out(x['t']) + 0.3)},{ts(out(x['t']) + 0.3 + x['dur'])},Note,,0,0,0,,{{\\fad(200,200)}}{x['text']}")
    ass = WORK / "captions.ass"
    ass.write_text(
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Cap,Roboto,40,&H00FFFFFF,&H00FFFFFF,&H003E390E,&H003E390E,0,0,0,0,100,100,0,0,3,14,0,2,160,160,56,1\n"
        "Style: CapSide,Roboto,38,&H00FFFFFF,&H00FFFFFF,&H003E390E,&H003E390E,0,0,0,0,100,100,0,0,3,12,0,1,44,1586,90,1\n"
        "Style: CapRight,Roboto,40,&H00FFFFFF,&H00FFFFFF,&H003E390E,&H003E390E,0,0,0,0,100,100,0,0,3,14,0,1,1200,80,470,1\n"
        "Style: Chap,Roboto,32,&H003E390E,&H003E390E,&H00B5C9FF,&H00B5C9FF,1,0,0,0,100,100,0,0,3,12,0,7,0,0,0,1\n"
        "Style: Note,Roboto,26,&H003E390E,&H003E390E,&H00FFFFFF,&H00FFFFFF,0,0,0,0,100,100,0,0,3,10,0,1,1200,80,640,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n" + "\n".join(lines) + "\n"
    )

    # ---------- sound: voice + soft UI sounds ----------
    sfx = WORK / "sfx"
    # gains keep each sound's peak about 8-11 dB under the voice's (measured: voice peaks near -5 dBFS, the sounds near -1)
    cues: list[tuple[Path, float, float]] = []  # (file, output time, gain)
    if (sfx / "click.wav").exists():
        cues += [(sfx / "click.wav", out(x["t"]), 0.20) for x in ev if x["kind"] == "click"]
    if (sfx / "whoosh.wav").exists():
        cues += [(sfx / "whoosh.wav", out(x["t"]) - 0.12, 0.12) for x in ev if x["kind"] == "whoosh"]
        cues += [(sfx / "whoosh.wav", out(x["t"]) + 0.05, 0.08) for x in ev if x["kind"] == "punch"]
    if (sfx / "tick.wav").exists():
        cues += [(sfx / "tick.wav", i * HOOK_CUT, 0.18) for i in range(len(shown))]
    inputs, filters, labels = ["-i", str(picture)], [], []
    n = 1
    for clip, t in voice:
        inputs += ["-i", str(WORK / "audio" / f"{clip}.wav")]
        ms = int(t * 1000)
        filters.append(f"[{n}:a]aresample=48000,aformat=channel_layouts=mono,adelay={ms}[v{n}]")
        labels.append(f"[v{n}]")
        n += 1
    vmix = f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0[voice]"
    filters.append(vmix)
    slabels = []
    for f, t, g in cues:
        inputs += ["-i", str(f)]
        ms = int(max(t, 0) * 1000)
        filters.append(f"[{n}:a]aresample=48000,aformat=channel_layouts=mono,volume={g},adelay={ms}[s{n}]")
        slabels.append(f"[s{n}]")
        n += 1
    if slabels:
        filters.append(f"[voice]{''.join(slabels)}amix=inputs={1 + len(slabels)}:normalize=0[mix]")
    else:
        filters.append("[voice]anull[mix]")
    filters.append("[mix]loudnorm=I=-16:TP=-2:LRA=11,aresample=48000,alimiter=limit=0.63:level=false[aout]")  # headroom: AAC can push a sharp consonant several dB over
    filters.append(f"[0:v]ass={ass}[vout]")
    final = OUT / "ops-agent-demo.mp4"
    run(*inputs, "-filter_complex", ";".join(filters), "-map", "[vout]", "-map", "[aout]",
        "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "224k", "-ar", "48000", "-movflags", "+faststart", "-t", f"{e.length:.2f}", str(final))

    # poster: the closing card, without captions
    run("-ss", f"{out(starts['end']) + 3:.2f}", "-i", str(picture), "-frames:v", "1", "-q:v", "3", str(OUT / "video-poster.jpg"))
    # chapters (YouTube's format, and for the /video page) + what the checks need
    (OUT / "chapters.json").write_text(json.dumps([{"t": round(t, 1), "title": c} for t, c in chapters], indent=1))
    (OUT / "chapters.txt").write_text("".join(f"{int(t // 60)}:{int(t % 60):02d} {c}\n" for t, c in chapters))
    (WORK / "edit.json").write_text(json.dumps({
        "hook": hook_len, "length": e.length, "voice": voice,
        "scenes": {k: out(v) for k, v in starts.items()},
    }, indent=1))
    short = [c for (t, c), (t2, _) in zip(chapters, chapters[1:] + [(e.length, "")]) if t2 - t < 10]
    print(f"✓ {final} ({e.length:.1f}s), hook {hook_len:.1f}s")
    print("chapters:", " | ".join(f"{int(t // 60)}:{int(t % 60):02d} {c}" for t, c in chapters), *(["SHORT: " + ", ".join(short)] if short else []))


if __name__ == "__main__":
    main()
