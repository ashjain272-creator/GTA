"""Checks on a source window before editing: flash risk and black edges (fades)."""
from __future__ import annotations

import re
import tempfile
from pathlib import Path

from ..media import run
from .visual import flash_check

_BLACK = re.compile(r"black_start:([\d.]+)\s+black_end:([\d.]+)")


def source_flash_risk(src: Path, start_s: float, dur_s: float, cfg: dict) -> dict:
    """Measure flashing in the source window; if unsafe, choose a photosensitivity setting that fixes it."""
    q = cfg["qa"]
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "w.mp4"
        run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}", "-i", str(src),
             "-an", "-vf", "scale=320:-2", "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", str(tmp)],
            code="flash_probe_failed")
        r = flash_check(tmp, q["max_flashes_per_s"])
        if r["passed"]:
            return {"risk": False, "max_flashes_per_s": r["max_flashes_per_s"], "mitigation": None}
        for frames, thr in cfg["flash_mitigation"]["ladder"]:
            fixed = Path(td) / f"m_{frames}_{thr}.mp4"
            run(["ffmpeg", "-v", "error", "-y", "-i", str(tmp), "-vf", f"photosensitivity=f={frames}:t={thr}",
                 "-c:v", "libx264", "-crf", "20", "-preset", "veryfast", str(fixed)], code="flash_fix_failed")
            if flash_check(fixed, q["max_flashes_per_s"])["passed"]:
                return {"risk": True, "max_flashes_per_s": r["max_flashes_per_s"],
                        "mitigation": {"frames": frames, "threshold": thr}}
        return {"risk": True, "max_flashes_per_s": r["max_flashes_per_s"],
                "mitigation": {"frames": 30, "threshold": 0.2, "note": "strongest setting; QA decides"}}


def black_edges(src: Path, start_us: int, end_us: int, min_s: float = 0.15) -> dict:
    """Black stretches touching either end of the window (fade in/out) → trimmed boundaries."""
    a, dur = start_us / 1e6, (end_us - start_us) / 1e6
    p = run(["ffmpeg", "-hide_banner", "-nostats", "-ss", f"{a:.3f}", "-t", f"{dur:.3f}", "-i", str(src), "-an",
             "-vf", f"scale=320:-2,blackdetect=d={min_s}:pix_th=0.10", "-f", "null", "-"], code="black_probe_failed")
    out = {}
    for bs, be in _BLACK.findall(p.stderr.decode(errors="replace")):
        bs, be = float(bs), float(be)
        if bs <= 0.1:
            out["start_us"] = start_us + int(be * 1e6)
        if be >= dur - 0.1:
            out["end_us"] = start_us + int(bs * 1e6)
    return out


def mean_luma(src: Path, start_s: float, dur_s: float) -> float | None:
    """Mean luma (8-bit, limited range 16-235) of the window, sampled at 2 fps on a small copy."""
    out = run(["ffmpeg", "-v", "error", "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}", "-i", str(src), "-an",
               "-vf", "fps=2,scale=192:108,signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-",
               "-f", "null", "-"], code="luma_probe_failed").stdout
    out = out.decode() if isinstance(out, bytes) else out
    vals = [float(m) for m in re.findall(r"YAVG=([\d.]+)", out)]
    return round(sum(vals) / len(vals), 1) if vals else None


def ui_text_bins(src: Path, start_s: float, dur_s: float, crop_x: int, crop_w: int, src_h: int,
                 bins: int = 20, fps: float = 1.0) -> list[float] | None:
    """Where the game draws its own text (subtitles, dialogue choices, mission text) inside the
    9:16 crop: for each of `bins` horizontal bands, the share of sampled frames with confident
    OCR words in it (Tesseract, local and free). None when Tesseract is not installed (caller warns)."""
    import shutil
    import subprocess
    if not shutil.which("tesseract"):
        return None
    hits = [0] * bins
    n = 0
    with tempfile.TemporaryDirectory() as td:
        run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start_s:.3f}", "-t", f"{dur_s:.3f}", "-i", str(src), "-an",
             "-vf", f"fps={fps},crop={crop_w}:{src_h}:{crop_x}:0", str(Path(td) / "f%03d.png")], code="ocr_frames_failed")
        for f in sorted(Path(td).glob("f*.png")):
            n += 1
            tsv = subprocess.run(["tesseract", str(f), "stdout", "--psm", "11", "tsv"], capture_output=True,
                                 text=True, timeout=60).stdout
            seen = set()
            for line in tsv.splitlines()[1:]:
                c = line.split("\t")
                if len(c) < 12 or not c[11].strip() or len(c[11].strip()) < 2:
                    continue
                try:
                    conf, top, h = float(c[10]), int(c[7]), int(c[9])
                except ValueError:
                    continue
                if conf < 70:
                    continue
                for b in range(int(top / src_h * bins), min(bins, int((top + h) / src_h * bins) + 1)):
                    seen.add(b)
            for b in seen:
                hits[b] += 1
    return [round(h / n, 2) for h in hits] if n else None
