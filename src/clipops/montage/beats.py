"""Music analysis without heavy dependencies: onset envelope, tempo, beats, downbeats, sections.

Method (numpy only):
- onset strength: positive spectral flux on a log-magnitude STFT (hop 512 at 22.05 kHz);
- tempo: autocorrelation of the onset envelope, weighted by a log-normal prior around 120 BPM;
- beats: dynamic-programming beat tracker (Ellis 2007): maximise onset strength at beats while
  penalising deviation from the tempo period;
- downbeats: of the four bar phases, the one whose beats carry the most low-frequency energy;
- sections: per-beat RMS loudness smoothed over a bar; the "drop" is the largest sustained rise.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..media import run

SR, HOP, NFFT = 22050, 256, 2048


def load_audio(path: Path, start_s: float = 0.0, dur_s: float | None = None) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-ss", f"{start_s:.3f}"] + (["-t", f"{dur_s:.3f}"] if dur_s else []) + \
          ["-i", str(path), "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    return np.frombuffer(run(cmd, code="audio_decode_failed").stdout, np.float32).copy()


def _stft_mag(y: np.ndarray) -> np.ndarray:
    """Centred frames (frame t is centred on sample t*HOP), so onset times are not early by a window."""
    y = np.pad(y, (NFFT // 2, NFFT // 2))
    win = np.hanning(NFFT).astype(np.float32)
    n = 1 + max(0, (len(y) - NFFT) // HOP)
    frames = np.lib.stride_tricks.as_strided(y, shape=(n, NFFT), strides=(y.strides[0] * HOP, y.strides[0]))
    return np.abs(np.fft.rfft(frames * win, axis=1)).astype(np.float32)


def analyse(path: Path) -> dict:
    y = load_audio(path)
    mag = _stft_mag(y)
    logm = np.log1p(10 * mag)
    flux = np.maximum(0, np.diff(logm, axis=0)).sum(axis=1)
    onset = np.concatenate([[0], flux])
    onset = (onset - onset.mean()) / (onset.std() + 1e-9)
    onset = np.maximum(onset, 0)
    fps = SR / HOP
    # tempo by autocorrelation with a prior centred on 120 BPM
    ac = np.correlate(onset, onset, mode="full")[len(onset) - 1:]
    lags = np.arange(len(ac))
    bpm = 60 * fps / np.maximum(lags, 1)
    ok = (bpm >= 70) & (bpm <= 180)
    prior = np.exp(-0.5 * (np.log2(np.maximum(bpm, 1) / 120) / 0.9) ** 2)
    score = np.where(ok, ac * prior, 0)
    lag = int(np.argmax(score))
    if 1 <= lag < len(score) - 1:                           # parabolic refinement: sub-frame period
        a_, b_, c_ = score[lag - 1], score[lag], score[lag + 1]
        den = a_ - 2 * b_ + c_
        lag_f = lag + (0.5 * (a_ - c_) / den if den else 0.0)
    else:
        lag_f = float(lag)
    tempo = float(60 * fps / lag_f)
    # dynamic-programming beat tracking (fractional period, so long tracks do not drift)
    period = lag_f
    tight = 100.0
    n = len(onset)
    cum = onset.copy()
    back = np.full(n, -1)
    lo, hi = int(period * 0.5), int(period * 2) + 1
    for t in range(hi, n):
        prev = np.arange(t - hi, t - lo)
        txc = -tight * np.log((t - prev) / period) ** 2
        k = int(np.argmax(cum[prev] + txc))
        cum[t] = onset[t] + cum[prev[k]] + txc[k]
        back[t] = prev[k]
    tail = int(round(period))
    t = int(np.argmax(cum[-tail:]) + n - tail)
    beats = []
    while t >= 0:
        beats.append(t)
        t = back[t]
    beats = np.array(beats[::-1])
    # onsets register when the analysis window's leading half reaches the hit: ~NFFT/4 early
    beat_s = beats / fps + NFFT / 4 / SR
    if len(beat_s) > 2:
        tempo = float(60 / np.median(np.diff(beat_s)))        # finer than the autocorrelation lag grid
    # downbeat phase: low-frequency energy at beats (kick drums), bars of four
    low = mag[:, : int(150 / (SR / NFFT))].sum(axis=1)
    phase_energy = [float(low[beats[p::4]].mean()) if len(beats[p::4]) else 0 for p in range(4)]
    phase = int(np.argmax(phase_energy))
    # loudness per beat and sections
    rms = np.sqrt(np.convolve(y ** 2, np.ones(HOP) / HOP, mode="same")[::HOP] + 1e-12)
    rms_db = 20 * np.log10(rms + 1e-9)
    beat_db = np.array([float(rms_db[b:max(b + 1, (beats[i + 1] if i + 1 < len(beats) else b + int(period)))].mean())
                        for i, b in enumerate(beats)])
    # drop: the beat where the next 8 beats are loudest relative to the previous 8 (a sustained rise)
    rise = np.array([beat_db[i:i + 8].mean() - beat_db[i - 8:i].mean() for i in range(8, len(beat_db) - 8)] or [0])
    drop_i = int(np.argmax(rise)) + 8 if len(beat_db) > 16 else 0
    drop_i -= (drop_i - phase) % 4                               # drops land on a downbeat
    # hit strength per beat: the onset peak within +/- 2 frames, scaled to 0-1 (808s, kicks, cowbells)
    strength = np.array([onset[max(0, b - 2):b + 3].max() for b in beats]) if len(beats) else np.zeros(0)
    strength = strength / (strength.max() + 1e-9)
    return {"tempo_bpm": round(tempo, 1), "beats_s": [round(float(b), 4) for b in beat_s],
            "beat_strength": [round(float(x), 3) for x in strength],
            "downbeat_phase": phase, "beat_db": [round(float(x), 2) for x in beat_db],
            "drop_beat": int(max(0, drop_i)), "drop_s": round(float(beat_s[max(0, drop_i)]), 3) if len(beat_s) else 0.0,
            "duration_s": round(len(y) / SR, 3),
            "method": "spectral-flux onsets, autocorrelation tempo (prior 120 BPM), DP beat tracking (Ellis 2007)"}
