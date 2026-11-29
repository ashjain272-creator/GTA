"""Beat-synced montage engine (ADR-0021)."""
from __future__ import annotations

import numpy as np
import pytest

from clipops.media import run
from clipops.montage.beats import analyse


@pytest.fixture
def click_track(tmp_path):
    """120 BPM: a loud kick on every beat for 16 s, quiet for the first 8 s, loud after (a 'drop')."""
    sr, bpm, dur = 22050, 120, 24
    t = np.arange(int(sr * dur)) / sr
    y = np.zeros_like(t)
    for k, bt in enumerate(np.arange(0.0, dur, 60 / bpm)):
        i = int(bt * sr)
        n = min(len(y) - i, int(0.08 * sr))
        amp = 0.15 if bt < 8 else 0.8
        y[i:i + n] += amp * np.sin(2 * np.pi * 60 * t[:n]) * np.exp(-t[:n] * 40)
    raw = tmp_path / "c.f32"
    (y.astype(np.float32)).tofile(raw)
    wav = tmp_path / "click.wav"
    run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(sr), "-ac", "1", "-i", str(raw), str(wav)])
    return wav


def test_beat_tracker_finds_tempo_beats_and_drop(click_track):
    a = analyse(click_track)
    assert abs(a["tempo_bpm"] - 120) < 3
    b = np.array(a["beats_s"])
    assert np.abs(np.diff(b) - 0.5).max() < 0.03                # every beat, evenly spaced
    assert abs(((b + 0.25) % 0.5) - 0.25).max() < 0.03          # on the clicks
    assert 6.5 <= a["drop_s"] <= 9.5                            # the loudness rise at 8 s
