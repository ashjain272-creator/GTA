"""Plan and render a beat-synced montage (ADR-0021).

Structure (sports / skills edit grammar):
- build (before the drop): calmer shots, a cut every bar (4 beats), title card;
- drop: the strongest action, cuts every 2 beats with 1-beat bursts, a zoom punch on every cut,
  hero shots in slow motion with their action peak placed on the beat;
- outro: a slow-motion hero shot, a short hold and a fade on the last downbeat.
Every cut lands on a detected beat (measured and reported). Frame counts come from absolute
beat times, so the picture never drifts from the music.
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from ..media import run
from .beats import analyse

W, H, FPS = 1080, 1920, 30


def probe(path: Path) -> dict:
    out = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
               "stream=width,height:format=duration", "-of", "json", str(path)]).stdout
    d = json.loads(out)
    s = d["streams"][0]
    return {"w": s["width"], "h": s["height"], "dur": float(d["format"]["duration"])}


def score_shot(path: Path) -> dict:
    """Motion energy over time (12 fps, small gray), the action peak, and where the action is."""
    info = probe(path)
    aw, ah = 160, int(160 * info["h"] / info["w"]) // 2 * 2
    raw = run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"fps=12,scale={aw}:{ah},format=gray",
               "-f", "rawvideo", "-"]).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, ah, aw).astype(np.float32)
    d = np.abs(np.diff(fr, axis=0))
    energy = d.mean(axis=(1, 2))
    sm = np.convolve(energy, np.ones(5) / 5, mode="same")
    peak = int(np.argmax(sm))
    cols = d.sum(axis=(0, 1))
    cx = float((cols * np.arange(aw)).sum() / max(cols.sum(), 1e-6) / aw)
    return {"path": str(path), **info, "energy_mean": float(energy.mean()), "energy_p90": float(np.percentile(energy, 90)),
            "peak_s": round((peak + 1) / 12, 3), "motion_cx": round(cx, 3)}


def plan(shots: list[dict], music: Path, target_s: float = 28.0, title: str | None = None,
         pre_drop_bars: int = 3) -> dict:
    m = analyse(music)
    beats = np.array(m["beats_s"])
    period = float(np.median(np.diff(beats)))
    drop_i = m["drop_beat"]
    start_i = max(m["downbeat_phase"], drop_i - 4 * pre_drop_bars)
    start_i -= (start_i - m["downbeat_phase"]) % 4
    n_beats = int(round(target_s / period))
    n_beats -= n_beats % 4
    end_i = min(len(beats) - 1, start_i + n_beats)
    t0 = beats[start_i]
    # cut pattern in beats: build = 4 per shot; drop = 2,2,1,1,2,2,4 ...; last bar = outro hero
    pattern = []
    i = start_i
    while i < drop_i:
        pattern.append((i, min(4, drop_i - i), "build"))
        i += 4
    drop_cycle = [2, 2, 1, 1, 2, 2, 2, 4]
    k = 0
    while i < end_i - 4:
        step = min(drop_cycle[k % len(drop_cycle)], end_i - 4 - i)
        pattern.append((i, step, "drop"))
        i += step
        k += 1
    pattern.append((i, end_i - i, "outro"))
    # shot pools: calm for the build, strongest action for the drop, best hero for the outro
    by_energy = sorted(shots, key=lambda s: s["energy_p90"], reverse=True)
    finale = [s for s in shots if s.get("finale")]
    hero = finale or [s for s in by_energy if s.get("hero")] or by_energy[:3]
    calm = sorted(shots, key=lambda s: s["energy_p90"])
    calm = [s for s in calm if s.get("calm")] or calm[: max(3, len(calm) // 3)]
    action = [s for s in by_energy if not s.get("calm") and not s.get("finale") and not s.get("teaser")]
    used: dict[str, float] = {}
    cuts = []
    ai = ci = hi = 0
    for j, (bi, nb, sec) in enumerate(pattern):
        a, b = beats[bi], beats[bi + nb] if bi + nb < len(beats) else beats[bi] + nb * period
        dur = b - a
        if sec == "build" and j == 0:
            # cold open: a hero moment in slow motion under the title (hook in the first second)
            teas = [x for x in shots if x.get("teaser")] or \
                [x for x in by_energy if x.get("hero") and not x.get("finale")] or by_energy
            s = teas[0]; speed = 0.5
        elif sec == "build":
            s = calm[ci % len(calm)]; ci += 1; speed = 1.0
        elif sec == "outro":
            s = hero[hi % len(hero)]; hi += 1; speed = 0.5
        else:
            s = action[ai % len(action)]; ai += 1
            speed = 1.0
        need = dur * speed                                   # source seconds consumed
        # place the action peak a third of the way into the shot (lands just after the cut beat)
        lead = need * (0.35 if sec != "build" else 0.5)
        src_start = max(0.0, min(s["dur"] - need - 0.05, s["peak_s"] - lead))
        if s["path"] in used and abs(used[s["path"]] - src_start) < need:   # avoid repeating the same seconds
            alt = (src_start + need) if src_start + 2 * need < s["dur"] else max(0.0, src_start - need)
            src_start = max(0.0, min(s["dur"] - need - 0.05, alt))
        used[s["path"]] = src_start
        # velocity ramp on hero shots of 2+ beats in the drop: real speed into the action peak,
        # slow motion after it (the "velocity edit" grammar); the peak lands on a beat
        ramp = sec == "drop" and nb >= 2 and s.get("hero")
        if ramp:
            half = dur / 2                                   # first half real time, second half 0.4x
            need = half * 1.0 + half * 0.4
            src_start = max(0.0, min(s["dur"] - need - 0.05, s["peak_s"] - half))
        cuts.append({"section": sec, "beat_index": int(bi), "beats": int(nb), "out_start_s": round(a - t0, 4),
                     "out_end_s": round(b - t0, 4), "src": s["path"], "src_start_s": round(src_start, 3),
                     "speed": speed, "ramp": bool(ramp), "punch": sec != "build", "motion_cx": s["motion_cx"],
                     "src_w": s["w"], "src_h": s["h"]})
    total = beats[end_i] - t0 if end_i < len(beats) else n_beats * period
    return {"music": str(music), "music_start_s": round(float(t0), 4), "duration_s": round(float(total), 4),
            "tempo_bpm": m["tempo_bpm"], "drop_out_s": round(float(beats[drop_i] - t0), 3), "title": title,
            "cuts": cuts, "analysis": {k: m[k] for k in ("tempo_bpm", "drop_s", "downbeat_phase", "method")}}


def _vf(c: dict, n_frames: int, grade: dict) -> str:
    sw, sh = c["src_w"], c["src_h"]
    if sw / sh > W / H:                                       # landscape: 9:16 window around the action
        cw = int(sh * W / H) // 2 * 2
        cx = min(max(c["motion_cx"], cw / sw / 2), 1 - cw / sw / 2)
        x = int(cx * sw - cw / 2)
        crop = f"crop={cw}:{sh}:{x}:0,"
    else:
        ch = int(sw * H / W) // 2 * 2
        crop = f"crop={sw}:{min(ch, sh)}:0:{max(0, (sh - ch) // 2)},"
    speed = c["speed"]
    vf = (f"{crop}scale={W}:{H}:flags=lanczos,setsar=1,setpts=(PTS-STARTPTS)/{speed},fps={FPS},")
    if c["punch"]:
        # zoom punch on the cut: 1.10x easing back to 1.0 over ~0.3 s (it = input time of the frame)
        vf += (f"zoompan=z='1+0.10*exp(-9*it)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={FPS},")
    vf += (f"eq=contrast={grade['contrast']}:saturation={grade['saturation']}:gamma={grade.get('gamma', 1.0)},"
           f"vignette=PI/5,trim=end_frame={n_frames},setpts=N/({FPS}*TB)")
    return vf


def _measure(path: Path) -> tuple[float, float]:
    import re
    err = subprocess.run(["ffmpeg", "-nostats", "-i", str(path), "-af", "ebur128=peak=true", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    i = float(re.findall(r"I:\s+(-?[\d.]+) LUFS", err)[-1])
    tp = float(re.findall(r"Peak:\s+(-?[\d.]+) dBFS", err)[-1])
    return i, tp


def _fix_loudness(path: Path, target: float = -14.0, tol: float = 1.0, ceiling: float = -1.5) -> None:
    """Measure the encoded file; correct gain (and limit) until -14 LUFS +/- 1 and true peak <= -1.5 dBTP."""
    for _ in range(4):
        i, tp = _measure(path)
        if abs(i - target) <= tol and tp <= ceiling:
            return
        gain = target - i
        tmp = path.with_suffix(".fix.mp4")
        run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-c:v", "copy", "-af",
             f"volume={gain:.2f}dB,alimiter=limit={10 ** ((ceiling - 0.6) / 20):.3f}:level=false",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(tmp)])
        tmp.replace(path)


def render(p: dict, out: Path, grade: dict | None = None, font: Path | None = None) -> dict:
    grade = grade or {"contrast": 1.12, "saturation": 1.22}
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        segs = []
        def encode(c: dict, start: float, n: int, name: str) -> Path:
            seg = Path(td) / name
            run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-t", f"{n / FPS * c['speed'] + 0.25:.3f}",
                 "-i", c["src"], "-an", "-vf", _vf(c, n, grade), "-frames:v", str(n), "-c:v", "libx264",
                 "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "-r", str(FPS), str(seg)],
                code="montage_segment_failed")
            return seg

        for k, c in enumerate(p["cuts"]):
            f0, f1 = round(c["out_start_s"] * FPS), round(c["out_end_s"] * FPS)
            n = max(1, f1 - f0)
            if c.get("ramp") and n >= 8:
                na = n // 2
                segs.append(encode(dict(c, speed=1.0), c["src_start_s"], na, f"s{k:03d}a.mp4"))
                segs.append(encode(dict(c, speed=0.4, punch=False), c["src_start_s"] + na / FPS, n - na, f"s{k:03d}b.mp4"))
            else:
                segs.append(encode(c, c["src_start_s"], n, f"s{k:03d}.mp4"))
        lst = Path(td) / "list.txt"
        lst.write_text("".join(f"file '{s}'\n" for s in segs))
        body = Path(td) / "body.mp4"
        run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(body)])
        dur = p["duration_s"]
        vtitle = ""
        if p.get("title") and font:
            t_end = min(p["drop_out_s"], 4 * 60 / p["tempo_bpm"] * 2)
            vtitle = (f",drawtext=fontfile='{font}':text='{p['title']}':fontsize=150:fontcolor=white:borderw=8:"
                      f"bordercolor=black:x=(w-tw)/2:y=h*0.28:enable='lt(t,{t_end:.2f})':"
                      f"alpha='if(lt(t,0.25),t/0.25,if(gt(t,{t_end - 0.25:.2f}),({t_end:.2f}-t)/0.25,1))'")
        fade = f",fade=t=out:st={dur - 0.6:.3f}:d=0.6"
        run(["ffmpeg", "-v", "error", "-y", "-i", str(body), "-ss", f"{p['music_start_s']:.3f}", "-t", f"{dur:.3f}",
             "-i", p["music"], "-filter_complex",
             f"[0:v]null{vtitle}{fade}[v];[1:a]afade=t=in:st=0:d=0.03,afade=t=out:st={dur - 1.2:.3f}:d=1.2,"
             f"loudnorm=I=-14:TP=-2:LRA=11,alimiter=limit=0.79:level=false[a]", "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "medium",
             "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest",
             "-movflags", "+faststart", str(out)], code="montage_mux_failed")
    _fix_loudness(out)
    cut_times = [c["out_start_s"] for c in p["cuts"]]
    frame_err = [abs(round(t * FPS) / FPS - t) for t in cut_times]
    return {"path": str(out), "cuts": len(cut_times), "max_cut_offset_ms": round(max(frame_err) * 1000, 1),
            "duration_s": dur}
