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
        # keep the middle of the frame (default 78 % of the width) so players are larger in the band
        kw = int(sw * c.get("band_keep", 0.78)) // 2 * 2
        bx = int(min(max(c.get("cx", 0.5) * sw - kw / 2, 0), sw - kw))
        bh = int(W * ch / kw) // 2 * 2
        return (f"crop={kw}:{ch}:{bx}:{y0},split[f][b];"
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


def _segment(c: dict, start: float, n: int, speed: float, out: Path, shake_at: int | None, smooth: bool,
             punch: bool = False, flash: bool = False, trans_in: str | None = None,
             trans_out: str | None = None) -> None:
    info = probe(Path(c["src"]))
    src_need = n / FPS * speed + 0.3
    chain = f"[0:v]{_geom(c, info)},setsar=1,setpts=(PTS-STARTPTS)/{speed}"
    if smooth and speed < 0.75:
        # motion-compensated interpolation warps fast-moving faces (E-061); blend frames there instead
        mode = "mci:mc_mode=aobmc:vsbmc=1" if _motion(Path(c["src"]), start, src_need) < 15 else "blend"
        chain += f",minterpolate=fps={FPS * 2}:mi_mode={mode}"
    chain += f",fps={FPS}"
    # zoom: a punch on the cut (1.14x easing back), a zoom-blur transition in (1.4x -> 1.0 over ~5 frames)
    # and/or out (1.0 -> 1.35x over the last 4 frames); all in one zoompan
    zin = 0.40 if trans_in == "zoom" else (0.14 if punch else 0.0)
    kin = 0.9 if trans_in == "zoom" else 0.4
    zout = 0.35 if trans_out == "zoom" else 0.0
    if zin or zout:
        z = f"1+{zin}*exp(-{kin}*on)+{zout}*pow(max(0\\,(on-{n - 5})/4)\\,2)"
        chain += f",zoompan=z='{z}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{H}:fps={FPS}"
    if trans_in == "zoom":
        chain += ",gblur=sigma=16:enable='lt(n\\,3)'"
    if trans_out == "zoom":
        chain += f",gblur=sigma=16:enable='gte(n\\,{n - 3})'"
    if trans_in == "whip":      # directional motion blur: a whip-pan into the shot
        chain += ",avgblur=sizeX=60:sizeY=1:enable='lt(n\\,3)'"
    if trans_out == "whip":
        chain += f",avgblur=sizeX=60:sizeY=1:enable='gte(n\\,{n - 3})'"
    if trans_in == "glitch":    # RGB split for 3 frames on a hit
        chain += ",rgbashift=rh=-18:bh=18:rv=5:bv=-5:enable='lt(n\\,3)'"
    if flash:      # exposure pop on a strong hit (<= 1 per second overall; WCAG 2.3.1 allows 3)
        chain += ",eq=brightness='0.32*exp(-28*t)':eval=frame"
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
            f"Style: T,{font},80,&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,1,0,0,0,100,100,3,0,1,3,2,5,80,80,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")

    def ts(x: float) -> str:
        h, m, s = int(x // 3600), int(x % 3600 // 60), x % 60
        return f"{h}:{m:02d}:{s:05.2f}"
    ev = []
    for t in texts:
        import re as _re
        marked = _re.sub(r"\*([^*]+)\*", lambda mm: "{\\c&H2A2AE8&}" + mm.group(1) + "{\\c&HFFFFFF&}", t["text"])
        marked = _re.sub(r"_([^_]+)_", lambda mm: "{\\c&H00D7FF&}" + mm.group(1) + "{\\c&HFFFFFF&}", marked)
        tags = "\\pos(540,%d)" % int(H * t.get("y", 0.5))
        tags += "\\fs%d" % t["size"] if t.get("size") else ""
        tags += "\\fn%s" % t["font"] if t.get("font") else ""
        tags += "\\fsp%d" % t["spacing"] if t.get("spacing") is not None else ""
        tags += "\\bord%g" % t["border"] if t.get("border") is not None else ""
        if t.get("pop"):        # pop on the beat: 125 % -> 100 % in 120 ms
            tags += "\\fscx125\\fscy125\\t(0,120,\\fscx100\\fscy100)"
        elif not t.get("still"):
            tags += "\\fad(120,120)"
        body = "{" + tags + "}" + marked
        if t.get("glow"):      # soft glow: a blurred, half-transparent copy underneath the sharp text
            halo = "{" + tags + "\\blur%g\\bord8\\3c&HFFFFFF&\\3a&HA0&\\1a&H60&\\shad0}" % t["glow"] + marked
            ev.append(f"Dialogue: 0,{ts(t['start'])},{ts(t['end'])},T,,0,0,0,,{halo}")
        ev.append(f"Dialogue: 1,{ts(t['start'])},{ts(t['end'])},T,,0,0,0,,{body}")
    return head + "\n".join(ev) + "\n"


def render(cues: list[dict], music: Path, out: Path, texts_by_cue: dict | None = None,
           pre_drop_cues: int | None = None, repo: Path | None = None, transitions: list | None = None,
           grade: str | None = None, loudness: float = -14.0, overlay_texts: list | None = None,
           sfx: bool = True) -> dict:
    m = analyse(music)
    beats = np.array(m["beats_s"])
    # the cue marked "drop": True starts on the music's drop; everything is laid out from there
    di = next((i for i, c in enumerate(cues) if c.get("drop")), 0)
    beats_before = sum(c["beats"] for c in cues[:di])
    st_all = m.get("beat_strength") or [0.0] * len(beats)
    # the drop lands on the hardest hit: the loudness rise or a bar either side of it (phonk often
    # has a gap, then the hit), chosen by measured hit strength
    opts = [d for d in (m["drop_beat"] - 4, m["drop_beat"], m["drop_beat"] + 4) if 0 <= d < len(beats)]
    drop_b = max(opts, key=lambda d: st_all[d])
    # cuts on the hits you can hear: in the drop, "auto" cues end on the next strong hit (or downbeat),
    # so shot lengths follow the track's accent pattern instead of an even grid
    win = np.array(st_all[drop_b:drop_b + 96]) if len(st_all) > drop_b else np.zeros(1)
    grid_thr = float(np.percentile(win, 60)) if len(win) else 1.0
    phase = m["downbeat_phase"]

    def is_cut(x: int) -> bool:
        return x < len(st_all) and (st_all[x] >= grid_thr or (x - phase) % 4 == 0)
    pos = drop_b
    for c in cues[di:]:
        if c.get("auto"):
            mn = 2 if c.get("mode") == "strike" else c.get("min_beats", 1)
            mx = c.get("max_beats", 4 if c.get("mode") == "strike" else 3)
            c["beats"] = next((x for x in range(pos + mn, pos + mx + 1) if is_cut(x)), pos + mn) - pos
        pos += c["beats"]
    total_beats = sum(c["beats"] for c in cues)
    b0 = drop_b - beats_before
    if b0 < 0 or b0 + total_beats >= len(beats):
        raise ValueError("cue list does not fit the track around its drop")
    t0 = beats[b0]
    strength = np.array(m.get("beat_strength") or [0.0] * len(beats))
    window = strength[b0:b0 + total_beats]
    hit_thr = float(np.percentile(window, 80)) if len(window) else 1.0
    last_flash = [-9.0]
    cycle = transitions or ["zoom", "whip", "glitch", "zoom", "whip"]
    texts = []
    sfx_events: list[tuple[float, str, float]] = []      # (time s, asset, gain dB)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        segs, bi = [], b0
        for k, c in enumerate(cues):
            a, b = beats[bi] - t0, beats[bi + c["beats"]] - t0
            f0, f1 = round(a * FPS), round(b * FPS)
            n = f1 - f0
            for t in (texts_by_cue or {}).get(str(k), []):
                end = beats[bi + t.get("beats", c["beats"])] - t0
                if t.get("mode") in ("word", "build"):
                    # kinetic text: one word per beat (or every `every` beats), popping in on the beat;
                    # "build" keeps earlier words on screen, "word" replaces them
                    ws = t["text"].split()
                    every = t.get("every", 1)
                    at = t.get("at", 0)
                    for i, w in enumerate(ws):
                        s_ = beats[bi + at + i * every] - t0 - 0.03
                        # each step replaces the previous one (a growing line must not overprint itself)
                        e_ = end if i == len(ws) - 1 else beats[bi + at + (i + 1) * every] - t0 - 0.03
                        shown = " ".join(ws[: i + 1]) if t["mode"] == "build" else w
                        # only the newest word pops; the words already shown stay still
                        if t["mode"] == "build" and i > 0:
                            shown = " ".join(ws[:i]) + " {\\fscx125\\fscy125\\t(0,120,\\fscx100\\fscy100)}" + w
                            texts.append(dict(t, text=shown, start=s_, end=e_, pop=False, still=True))
                        else:
                            texts.append(dict(t, text=shown, start=s_, end=e_, pop=True))
                else:
                    texts.append(dict(t, start=beats[bi + t.get("at", 0)] - t0 - (0.03 if t.get("pop") else 0), end=end))
            t_in = c.get("trans", cycle[(k - di) % len(cycle)] if k > di else None)
            nxt = cues[k + 1] if k + 1 < len(cues) else None
            t_next = (nxt.get("trans", cycle[(k + 1 - di) % len(cycle)]) if nxt is not None and k + 1 > di else None)
            t_out = t_next if t_next in ("zoom", "whip") else None
            hit = strength[bi + 1] if c.get("mode") == "strike" and bi + 1 < len(strength) else strength[bi]
            strong = hit >= hit_thr
            flash = c.get("flash", strong and k >= di) and (a - last_flash[0]) > 1.2
            if flash:
                last_flash[0] = a
            if t_in in ("zoom", "whip"):
                sfx_events.append((max(0.0, a - 0.12), "whoosh", -15.0))
            if c.get("mode") == "strike":
                sfx_events.append((a + (b - a) / c["beats"], "impact", -11.0))
                # run-up in real time for one beat, the contact exactly on the next beat (a measured hit),
                # then a velocity ramp: 0.6x easing into 0.3x
                beat = (b - a) / c["beats"]
                pre = min(beat, c["t_impact"] - 0.05)
                n1 = round(pre * FPS)
                rest = n - n1
                n2 = max(1, round(rest * 0.3))
                p1, p2, p3 = (Path(td) / f"s{k:03d}{x}.mp4" for x in "abc")
                _segment(c, c["t_impact"] - pre, n1, 1.0, p1, None, False, punch=k >= di, trans_in=t_in)
                _segment(c, c["t_impact"], n2, 0.6, p2, 0 if c.get("shake", True) else None, True, flash=flash)
                _segment(c, c["t_impact"] + n2 / FPS * 0.6, rest - n2, c.get("slow", 0.3), p3, None, True,
                         trans_out=t_out)
                segs += [p1, p2, p3]
            else:
                p = Path(td) / f"s{k:03d}.mp4"
                _segment(c, c["t_in"], n, c.get("speed", 1.0), p, 0 if c.get("shake") else None, True,
                         punch=c.get("punch", k >= di and c["beats"] <= 2), flash=flash and c.get("flash", False),
                         trans_in=t_in, trans_out=t_out)
                segs.append(p)
            bi += c["beats"]
        lst = Path(td) / "l.txt"
        lst.write_text("".join(f"file '{s}'\n" for s in segs))
        body = Path(td) / "body.mp4"
        run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(body)])
        dur = beats[bi] - t0
        for t in overlay_texts or []:
            texts.append(dict(t, start=t.get("start", 0.0), end=t.get("end") or dur))
        ass = Path(td) / "t.ass"
        ass.write_text(_ass(texts))
        fonts = (repo or Path(__file__).resolve().parents[3]) / "assets" / "fonts"
        look = grade or ("eq=contrast=1.16:saturation=0.82:gamma=0.96,"
                         "curves=all='0/0 0.12/0.06 0.5/0.47 1/1',vignette=PI/4.2,noise=alls=4:allf=t")
        grade = f"{look},subtitles='{ass}':fontsdir='{fonts}',fade=t=out:st={dur - 0.5:.3f}:d=0.5"
        sfx_dir = (repo or Path(__file__).resolve().parents[3]) / "assets" / "sfx"
        ev = [e for e in sfx_events if e[0] < dur - 0.3] if sfx else []
        inputs, mix = [], ""
        for i, (t_, name, g) in enumerate(ev):
            inputs += ["-i", str(sfx_dir / f"{name}.wav")]
            d_ms = int(t_ * 1000)
            mix += f"[{i + 2}:a]aresample=48000,volume={g}dB,adelay={d_ms}|{d_ms}[s{i}];"
        amix = (f"[1:a]aresample=48000,afade=t=in:st=0:d=0.02,afade=t=out:st={dur - 0.9:.3f}:d=0.9[m];{mix}"
                f"[m]{''.join(f'[s{i}]' for i in range(len(ev)))}amix=inputs={len(ev) + 1}:normalize=0:duration=first[a]"
                if ev else f"[1:a]afade=t=in:st=0:d=0.02,afade=t=out:st={dur - 0.9:.3f}:d=0.9[a]")
        run(["ffmpeg", "-v", "error", "-y", "-i", str(body), "-ss", f"{t0:.3f}", "-t", f"{dur:.3f}", "-i", str(music)]
            + inputs + ["-filter_complex", f"[0:v]{grade}[v];{amix}",
             "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "slow", "-crf", "21", "-maxrate", "16M", "-bufsize", "32M", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", "-movflags", "+faststart", str(out)],
            code="story_mux_failed")
    _fix_loudness(out, target=loudness, ceiling=-1.0 if loudness > -12 else -1.5)
    return {"path": str(out), "duration_s": round(float(dur), 2), "tempo": m["tempo_bpm"], "cues": len(cues),
            "drop_at_s": round(float(beats[drop_b] - t0), 2), "hit_threshold": round(hit_thr, 3)}
