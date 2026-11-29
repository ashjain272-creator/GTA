"""Player edits from a cue list, in the style measured on popular fan edits (ADR-0021, E-060).

What the reference edits do (measured on 9 fan edits, E-060), and how it is rendered here:
- player-centred shots: close-ups full screen; wide play as a 16:9 band over a dark blurred copy;
- impacts on the beat: the strike lands exactly on a beat, then smooth slow motion
  (motion-interpolated, the "twixtor" look) with a short decaying camera shake;
- a theme line in small bold capitals with one accent word in red, not a big title card;
- a dark, desaturated, contrasty grade with vignette and fine grain (references: saturation
  0.25-0.41 versus 0.56 in the first montage);
- shots of 0.5-1.5 s in the drop, longer holds on emotional close-ups.

Cue fields: src, t_in (s), beats, layout ("full" | "band"), cx (0-1, crop centre for "full"),
trim_bottom (0-0.3, cut burned-in captions), mode ("hold" | "strike"), speed (hold), t_impact
(strike: the kick/contact time in the source), shake (bool).
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import numpy as np

from ..media import run
from .beats import analyse
from .edit import _fix_loudness, probe

W, H, FPS = 1080, 1920, 30


def _geom(c: dict, info: dict) -> str:
    sw, sh = info["w"], info["h"]
    tb = c.get("trim_bottom", 0.0)
    th = c.get("trim_top", 0.0)
    ch = int(sh * (1 - tb - th)) // 2 * 2
    y0 = int(sh * th)
    if c.get("layout", "full") == "band":
        bh = int(W * ch / sw) // 2 * 2
        return (f"crop={sw}:{ch}:0:{y0},split[f][b];"
                f"[b]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H},boxblur=24:2,"
                f"eq=brightness=-0.22:saturation=0.6[bg];[f]scale={W}:{bh}[fg];[bg][fg]overlay=0:(H-h)/2")
    cw = int(ch * W / H) // 2 * 2
    cx = min(max(c.get("cx", 0.5), cw / sw / 2), 1 - cw / sw / 2)
    return f"crop={cw}:{ch}:{int(cx * sw - cw / 2)}:{y0},scale={W}:{H}:flags=lanczos"


def _shake(n_start: int, amp: float = 26.0) -> str:
    """Decaying camera shake from output frame n_start (zoom 6 % so the frame edge never shows)."""
    t = f"max(0,(n-{n_start})/{FPS})"
    return (f"scale={int(W * 1.06)}:{int(H * 1.06)},"
            f"crop={W}:{H}:x='(iw-ow)/2+{amp}*sin(90*{t})*exp(-9*{t})*gte(n,{n_start})':"
            f"y='(ih-oh)/2+{amp * 0.7}*cos(70*{t})*exp(-9*{t})*gte(n,{n_start})'")


def _motion(src: Path, start: float, dur: float) -> float:
    """Mean frame difference (0-255) of the source segment at 10 fps, 160 px wide."""
    raw = run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{dur:.3f}", "-i", str(src),
               "-vf", "fps=10,scale=160:90,format=gray", "-f", "rawvideo", "-"]).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, 90, 160).astype(np.float32)
    return float(np.abs(np.diff(fr, axis=0)).mean()) if len(fr) > 1 else 0.0


def _segment(c: dict, start: float, n: int, speed: float, out: Path, shake_at: int | None, smooth: bool) -> None:
    info = probe(Path(c["src"]))
    src_need = n / FPS * speed + 0.3
    chain = f"[0:v]{_geom(c, info)},setsar=1,setpts=(PTS-STARTPTS)/{speed}"
    if smooth and speed < 0.75:
        # motion-compensated interpolation warps fast-moving faces (E-061); blend frames there instead
        mode = "mci:mc_mode=aobmc:vsbmc=1" if _motion(Path(c["src"]), start, src_need) < 30 else "blend"
        chain += f",minterpolate=fps={FPS * 2}:mi_mode={mode}"
    chain += f",fps={FPS}"
    if shake_at is not None:
        chain += "," + _shake(shake_at)
    chain += f",trim=end_frame={n},setpts=N/({FPS}*TB)[v]"
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{max(0.0, start):.3f}", "-t", f"{src_need:.3f}", "-i", c["src"],
         "-filter_complex", chain, "-map", "[v]", "-frames:v", str(n), "-an", "-c:v", "libx264", "-preset", "medium",
         "-crf", "17", "-pix_fmt", "yuv420p", "-r", str(FPS), str(out)], code="story_segment_failed")


def _ass(texts: list[dict], font: str = "DejaVu Sans") -> str:
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, "
            "Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
            "MarginL, MarginR, MarginV, Encoding\n"
            f"Style: T,{font},68,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,3,0,1,3,2,5,80,80,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")

    def ts(x: float) -> str:
        h, m, s = int(x // 3600), int(x % 3600 // 60), x % 60
        return f"{h}:{m:02d}:{s:05.2f}"
    ev = []
    for t in texts:
        import re as _re
        marked = _re.sub(r"\*([^*]+)\*", lambda mm: "{\\c&H2A2AE8&}" + mm.group(1) + "{\\c&HFFFFFF&}", t["text"])
        size = "\\fs%d" % t["size"] if t.get("size") else ""
        body = "{\\fad(120,120)\\pos(540,%d)%s}" % (int(H * t.get("y", 0.5)), size) + marked
        ev.append(f"Dialogue: 0,{ts(t['start'])},{ts(t['end'])},T,,0,0,0,,{body}")
    return head + "\n".join(ev) + "\n"


def render(cues: list[dict], music: Path, out: Path, texts_by_cue: dict | None = None,
           pre_drop_cues: int | None = None, repo: Path | None = None) -> dict:
    m = analyse(music)
    beats = np.array(m["beats_s"])
    total_beats = sum(c["beats"] for c in cues)
    # the cue marked "drop": True starts on the music's drop; everything is laid out from there
    di = next((i for i, c in enumerate(cues) if c.get("drop")), 0)
    beats_before = sum(c["beats"] for c in cues[:di])
    b0 = m["drop_beat"] - beats_before
    if b0 < 0 or b0 + total_beats >= len(beats):
        raise ValueError("cue list does not fit the track around its drop")
    t0 = beats[b0]
    texts = []
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        segs, bi = [], b0
        for k, c in enumerate(cues):
            a, b = beats[bi] - t0, beats[bi + c["beats"]] - t0
            f0, f1 = round(a * FPS), round(b * FPS)
            n = f1 - f0
            for t in (texts_by_cue or {}).get(str(k), []):
                texts.append(dict(t, start=a, end=beats[bi + t.get("beats", c["beats"])] - t0))
            if c.get("mode") == "strike":
                # run-up in real time for the first beat, the contact on the second beat, then slow motion
                beat = (b - a) / c["beats"]
                pre = min(beat, c["t_impact"] - 0.05)
                n1 = round(pre * FPS)
                p1 = Path(td) / f"s{k:03d}a.mp4"
                _segment(c, c["t_impact"] - pre, n1, 1.0, p1, None, False)
                p2 = Path(td) / f"s{k:03d}b.mp4"
                _segment(c, c["t_impact"], n - n1, c.get("slow", 0.35), p2, 0 if c.get("shake", True) else None, True)
                segs += [p1, p2]
            else:
                p = Path(td) / f"s{k:03d}.mp4"
                _segment(c, c["t_in"], n, c.get("speed", 1.0), p, 0 if c.get("shake") else None, True)
                segs.append(p)
            bi += c["beats"]
        lst = Path(td) / "l.txt"
        lst.write_text("".join(f"file '{s}'\n" for s in segs))
        body = Path(td) / "body.mp4"
        run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(body)])
        dur = beats[bi] - t0
        ass = Path(td) / "t.ass"
        ass.write_text(_ass(texts))
        fonts = (repo or Path(__file__).resolve().parents[3]) / "assets" / "fonts"
        grade = ("eq=contrast=1.16:saturation=0.82:gamma=0.96,"
                 "curves=all='0/0 0.12/0.06 0.5/0.47 1/1',vignette=PI/4.2,noise=alls=4:allf=t,"
                 f"subtitles='{ass}':fontsdir='{fonts}',fade=t=out:st={dur - 0.5:.3f}:d=0.5")
        run(["ffmpeg", "-v", "error", "-y", "-i", str(body), "-ss", f"{t0:.3f}", "-t", f"{dur:.3f}", "-i", str(music),
             "-filter_complex", f"[0:v]{grade}[v];[1:a]afade=t=in:st=0:d=0.02,afade=t=out:st={dur - 0.9:.3f}:d=0.9[a]",
             "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "slow", "-crf", "21", "-maxrate", "16M", "-bufsize", "32M", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", "-movflags", "+faststart", str(out)],
            code="story_mux_failed")
    _fix_loudness(out)
    return {"path": str(out), "duration_s": round(float(dur), 2), "tempo": m["tempo_bpm"], "cues": len(cues),
            "drop_at_s": round(float(beats[m["drop_beat"]] - t0), 2)}
