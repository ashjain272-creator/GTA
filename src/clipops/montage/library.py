"""Shot library for player edits: split sources into shots and label each one (ADR-0021).

Per shot, measured (no guessing):
- motion energy (12 fps, small gray) and its peak time;
- crowd roar: loudness rise inside the shot versus the 3 s before (goals make the crowd explode);
- face: largest frontal face (OpenCV Haar cascade, optional) as a share of the frame area;
- overlay text: OCR words (Tesseract, optional), so captioned/watermarked shots can be skipped.
Labels: strike (wide, high motion, roar rising), celebration (face or medium shot within 15 s after
a roar), closeup (large face, low motion), action (everything else with motion), filler (static).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from ..media import run

AFPS = 12


def _probe(path: Path) -> dict:
    d = json.loads(run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                        "stream=width,height:format=duration", "-of", "json", str(path)]).stdout)
    return {"w": d["streams"][0]["width"], "h": d["streams"][0]["height"], "dur": float(d["format"]["duration"])}


def _gray(path: Path, w: int = 160) -> tuple[np.ndarray, int, int]:
    info = _probe(path)
    h = int(w * info["h"] / info["w"]) // 2 * 2
    raw = run(["ffmpeg", "-v", "error", "-i", str(path), "-vf", f"fps={AFPS},scale={w}:{h},format=gray",
               "-f", "rawvideo", "-"]).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, h, w).astype(np.float32), w, h


def _loudness(path: Path) -> np.ndarray:
    """Short-term RMS in dB at AFPS resolution."""
    sr = 16000
    raw = run(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"]).stdout
    y = np.frombuffer(raw, np.float32)
    hop = sr // AFPS
    n = len(y) // hop
    if n == 0:
        return np.zeros(1)
    frames = y[: n * hop].reshape(n, hop)
    return 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 1e-6)


def _faces(path: Path, t: float, info: dict) -> float:
    """Largest frontal face area / frame area at time t (0 if none or OpenCV is missing)."""
    try:
        import cv2
    except ImportError:
        return 0.0
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "f.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1",
                        "-vf", "scale=640:-2", str(f)], capture_output=True)
        img = cv2.imread(str(f), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return 0.0
    casc = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    faces = casc.detectMultiScale(img, scaleFactor=1.15, minNeighbors=6, minSize=(28, 28))
    if len(faces) == 0:
        return 0.0
    return float(max(w * h for (_, _, w, h) in faces) / (img.shape[0] * img.shape[1]))


def _ocr_words(path: Path, t: float) -> int:
    if not shutil.which("tesseract"):
        return 0
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "f.png"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(path), "-frames:v", "1", str(f)],
                       capture_output=True)
        tsv = subprocess.run(["tesseract", str(f), "stdout", "--psm", "11", "tsv"], capture_output=True, text=True).stdout
    n = 0
    for line in tsv.splitlines()[1:]:
        c = line.split("\t")
        if len(c) >= 12 and len(c[11].strip()) >= 3 and c[11].strip().isalpha():
            try:
                n += float(c[10]) >= 80
            except ValueError:
                pass
    return n


def build(path: Path, min_shot_s: float = 0.6) -> list[dict]:
    info = _probe(path)
    g, w, h = _gray(path)
    d = np.abs(np.diff(g, axis=0)).mean(axis=(1, 2))
    med = np.array([np.median(d[max(0, i - 8):i + 9]) for i in range(len(d))])
    cut_idx = [0]
    for i in np.where((d > 3 * med + 5) & (d > 14))[0]:
        if (i + 1) - cut_idx[-1] >= min_shot_s * AFPS:
            cut_idx.append(i + 1)
    cut_idx.append(len(g))
    loud = _loudness(path)
    shots = []
    for a, b in zip(cut_idx, cut_idx[1:]):
        if b - a < min_shot_s * AFPS:
            continue
        seg = d[a:max(a + 1, b - 1)]
        energy = float(np.percentile(seg, 80)) if len(seg) else 0.0
        peak = a + int(np.argmax(np.convolve(seg, np.ones(3) / 3, mode="same"))) if len(seg) else a
        la, lb = loud[a:b] if b <= len(loud) else loud[a:], loud[max(0, a - 3 * AFPS):a]
        roar = float(np.percentile(la, 90) - (np.median(lb) if len(lb) else np.median(la))) if len(la) else 0.0
        mid = (a + b) / 2 / AFPS
        face = max(_faces(path, mid, info), _faces(path, a / AFPS + 0.25, info))
        words = _ocr_words(path, mid)
        shots.append({"src": str(path), "start_s": round(a / AFPS, 3), "end_s": round(b / AFPS, 3),
                      "dur": round((b - a) / AFPS, 3), "energy": round(energy, 2), "peak_s": round(peak / AFPS, 3),
                      "roar_db": round(roar, 1), "loud_db": round(float(np.percentile(la, 90)) if len(la) else -99, 1),
                      "face": round(face, 4), "ocr_words": words, "w": info["w"], "h": info["h"]})
    # labels
    roar_times = [s["start_s"] for s in shots if s["roar_db"] >= 6]
    for s in shots:
        after_roar = any(0 <= s["start_s"] - t <= 15 for t in roar_times)
        if s["ocr_words"] >= 6:
            s["label"] = "overlay"
        elif s["face"] >= 0.02 and s["energy"] < 8:
            s["label"] = "closeup"
        elif (s["face"] >= 0.006 or s["energy"] < 10) and after_roar:
            s["label"] = "celebration"
        elif s["roar_db"] >= 6 and s["energy"] >= 4:
            s["label"] = "strike"
        elif s["energy"] >= 4:
            s["label"] = "action"
        else:
            s["label"] = "filler"
    return shots
