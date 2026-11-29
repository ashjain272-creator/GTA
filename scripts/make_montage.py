#!/usr/bin/env python3
"""Make a beat-synced montage from a folder of clips and a music track (ADR-0021).

Usage: python scripts/make_montage.py --clips DIR --music FILE --out FILE [--manifest JSON] [--title TEXT]
The manifest (optional) tags clips: {"<file name>": {"hero": true} | {"calm": true}}.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from clipops.montage.edit import plan, render, score_shot


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--clips", required=True)
    ap.add_argument("--music", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--manifest")
    ap.add_argument("--title")
    ap.add_argument("--seconds", type=float, default=28.0)
    a = ap.parse_args()
    tags = json.loads(Path(a.manifest).read_text()) if a.manifest else {}
    shots = []
    for f in sorted(Path(a.clips).glob("*.mp4")):
        s = score_shot(f)
        s.update(tags.get(f.name, {}))
        shots.append(s)
    p = plan(shots, Path(a.music), target_s=a.seconds, title=a.title)
    font = Path(__file__).resolve().parents[1] / "assets" / "fonts" / "DejaVuSans-Bold.ttf"
    res = render(p, Path(a.out), font=font)
    Path(a.out).with_suffix(".plan.json").write_text(json.dumps(p, indent=1))
    print(json.dumps(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
