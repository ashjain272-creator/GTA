"""Candidate generation and crude ranking (spec 7.3-7.8), walking-skeleton grade.

Honesty note: the scoring here is an unvalidated heuristic (model_version
"skeleton-heuristic-2"). Its uncertainty is reported high on purpose. It exists
to exercise the candidate schema, gates and rejection records end to end, not
to claim it finds good moments. The Phase 4 ranker replaces it.
"""
from __future__ import annotations

import bisect
import re

MODEL_VERSION = "heuristic-v9-no-boilerplate"
# Reactions, not ordinary talk: "what's up here" and "let's go upstairs" are not reactions (E-057).
EXCLAIM = re.compile(r"\b(no way|oh my( god| gosh)?|oh no|oh god|wow|what the|holy|no no|insane)\b"
                     r"|\b(let'?s go+|yes+|what|no)\s*[!?]|!", re.I)


def _blocks(segments: list[dict], max_gap_us: int = 1_500_000) -> list[dict]:
    """Group words into utterance blocks split at pauses longer than max_gap_us.

    Word timestamps are used, not segment timestamps: Whisper-style segments can
    span long silences (observed in the walking skeleton, 2026-11-21).
    """
    blocks: list[dict] = []
    for w in (w for s in segments for w in s["words"]):
        if blocks and w["start_us"] - blocks[-1]["end_us"] <= max_gap_us:
            blocks[-1]["end_us"] = w["end_us"]
            blocks[-1]["words"].append(w)
        else:
            blocks.append({"start_us": w["start_us"], "end_us": w["end_us"], "words": [w]})
    blocks = [sub for b in blocks for sub in _split_long(b)]
    for b in blocks:
        b["text"] = " ".join(w["text"] for w in b["words"])
    return blocks


def _split_long(b: dict, soft_us: int = 8_000_000, hard_us: int = 20_000_000) -> list[dict]:
    """A non-stop talker forms one block longer than any short (SuperTuxKart commentary: one
    14-minute block, so a single candidate, E-057). Split such blocks at sentence ends after
    `soft_us`, at short pauses after `hard_us`, and unconditionally at 1.25 x `hard_us`."""
    if b["end_us"] - b["start_us"] <= hard_us:
        return [b]
    out, cur = [], []
    for k, w in enumerate(b["words"]):
        cur.append(w)
        dur = w["end_us"] - cur[0]["start_us"]
        nxt = b["words"][k + 1] if k + 1 < len(b["words"]) else None
        gap = (nxt["start_us"] - w["end_us"]) if nxt else 0
        sentence_end = w["text"].rstrip()[-1:] in ".!?"
        if nxt and ((dur >= soft_us and sentence_end) or (dur >= hard_us and gap >= 300_000) or dur >= hard_us * 1.25):
            out.append({"start_us": cur[0]["start_us"], "end_us": w["end_us"], "words": cur})
            cur = []
    if cur:
        out.append({"start_us": cur[0]["start_us"], "end_us": cur[-1]["end_us"], "words": cur})
    return out


def _window_pairs(curve: list[tuple[float, float]], times: list[float], a: float, b: float) -> list[tuple[float, float]]:
    i, j = bisect.bisect_left(times, a), bisect.bisect_right(times, b)
    return curve[i:j]


def _clip(x: float) -> float:
    return max(0.0, min(1.0, x))


def generate(source_id: str, duration_us: int, transcript: dict, curve: list[tuple[float, float]],
             scenes: list[dict], audio_summary: dict, rights: dict, cfg: dict,
             events: dict | None = None, video: dict | None = None) -> dict:
    c = cfg["candidates"]
    src_gate = _source_quality_gate(video, c)
    lead, tail = int(c["lead_in_s"] * 1e6), int(c["tail_s"] * 1e6)
    min_d, max_d = int(c["min_duration_s"] * 1e6), int(c["max_duration_s"] * 1e6)
    blocks = _blocks(transcript.get("segments", []))
    times = [t for t, _ in curve]
    base = audio_summary.get("p50_lufs", -30.0)
    cut_times = [s["time_us"] for s in scenes]

    proposals = []
    for i in range(len(blocks)):
        # extend over following blocks until the minimum duration is met
        j = i
        while blocks[j]["end_us"] - blocks[i]["start_us"] < min_d and j + 1 < len(blocks) \
                and blocks[j + 1]["end_us"] - blocks[i]["start_us"] <= max_d:
            j += 1
        start = max(0, blocks[i]["start_us"] - lead)
        end = min(duration_us, blocks[j]["end_us"] + tail)
        if end - start > max_d:
            continue
        proposals.append((start, end, blocks[i:j + 1], "utterance_block"))

    # --- event-seeded proposals: action without speech (gunfire, explosions, crashes, screams)
    all_words = [w for b in blocks for w in b["words"]]
    for start, end in _event_windows(events, curve, base, cut_times, all_words, duration_us, c):
        blks = [b for b in blocks if b["start_us"] >= start and b["end_us"] <= end]
        proposals.append((start, end, blks, "event_cluster"))

    # sentence alignment: a clip starts at the start of a sentence and ends at the end of one
    import re as _re
    ends_sentence = lambda w: bool(_re.search(r"[.!?]$", w["text"]))  # noqa: E731
    aligned = []
    for start, end, blks, seed_pattern in proposals:
        idx = [i for i, w in enumerate(all_words) if start <= w["start_us"] and w["end_us"] <= end]
        if idx:
            i0, i1 = idx[0], idx[-1]
            k = i0
            while k > 0 and not ends_sentence(all_words[k - 1]) and all_words[i0]["start_us"] - all_words[k - 1]["start_us"] < 6_000_000:
                k -= 1
            def lead_in(j):                                                # lead-in that never reaches into the previous word
                prev_end = all_words[j - 1]["end_us"] + 50_000 if j > 0 else 0
                return max(prev_end, all_words[j]["start_us"] - lead)
            def starts_sentence(j):
                if j == 0:
                    return all_words[0]["text"][:1].isupper()
                if ends_sentence(all_words[j - 1]):
                    return True
                # ASR often omits the full stop before a pause: a capitalised word after >= 1 s of silence starts anew
                return all_words[j]["text"][:1].isupper() and all_words[j]["start_us"] - all_words[j - 1]["end_us"] >= 1_000_000
            if k != i0 and starts_sentence(k):
                start = min(start, lead_in(k))                             # pull back to include the sentence start
            elif k != i0:                                                  # can't reach a sentence start: skip forward
                nxt = next((j for j in range(i0, i1 + 1) if j > 0 and ends_sentence(all_words[j - 1])), None)
                if nxt is not None:
                    start = lead_in(nxt)
            elif not starts_sentence(i0):              # window opens on a fragment (e.g. recording began mid-sentence)
                nxt = next((j for j in range(i0 + 1, i1 + 1) if starts_sentence(j)), None)
                if nxt is not None:
                    start = lead_in(nxt)
            elif i0 > 0:
                start = max(start, lead_in(i0))
            if not ends_sentence(all_words[i1]):
                k = i1
                while k + 1 < len(all_words) and not ends_sentence(all_words[k]) and all_words[k + 1]["end_us"] - all_words[i1]["end_us"] < 5_000_000:
                    k += 1
                if ends_sentence(all_words[k]):
                    end = max(end, all_words[k]["end_us"] + tail)              # finish the sentence
                else:
                    prev = next((j for j in range(i1, i0 - 1, -1) if ends_sentence(all_words[j])), None)
                    if prev is not None:
                        end = all_words[prev]["end_us"] + tail             # or end on the last complete one
            start, end = max(0, start), min(duration_us, end)
            # the tail must not sweep in the first words of the next sentence
            inside = [j for j, w in enumerate(all_words) if start <= w["start_us"] and w["end_us"] <= end]
            last_end = max((j for j in inside if ends_sentence(all_words[j])), default=None)
            if last_end is not None and last_end < (inside[-1] if inside else -1):
                end = min(end, max(all_words[last_end]["end_us"] + 100_000, all_words[last_end + 1]["start_us"] - 60_000))
            blks = [b for b in blocks if b["end_us"] > start and b["start_us"] < end]
            blks = [dict(b, words=[w for w in b["words"] if start <= w["start_us"] and w["end_us"] <= end]) for b in blks]
            blks = [dict(b, text=" ".join(w["text"] for w in b["words"])) for b in blks if b["words"]]
        aligned.append((start, end, blks, seed_pattern))
    proposals = aligned

    snapped = []
    for start, end, blks, seed_pattern in proposals:
        ws = [w for b in blks for w in b["words"]]
        first_w = ws[0]["start_us"] if ws else start
        last_w = ws[-1]["end_us"] if ws else end
        lead = [ct for ct in cut_times if start < ct <= first_w - 100_000]
        tail = [ct for ct in cut_times if last_w + 100_000 <= ct < end]
        if lead:
            start = max(lead)                        # begin on the shot change, not a few frames before it
        if tail:
            end = min(tail)                          # end on the shot change, never a few frames into the next shot
        snapped.append((start, end, blks, seed_pattern))
    proposals = snapped

    cands = []
    for start, end, blks, seed_pattern in proposals:
        words = [w for b in blks for w in b["words"]]
        text = " ".join(b["text"] for b in blks)
        dur_s = (end - start) / 1e6
        pairs = _window_pairs(curve, times, start / 1e6, end / 1e6)
        loud = [m for _, m in pairs]
        peak_t, peak = max(pairs, key=lambda tm: tm[1]) if pairs else (start / 1e6, -120.0)
        rel_peak_pos = (peak_t - start / 1e6) / max(dur_s, 1e-6)
        intensity = _clip((peak - base) / 15.0)
        density = _clip(len(words) / dur_s / 3.5)
        exclaims = len(EXCLAIM.findall(text))
        first_words = " ".join(w["text"] for w in (blks[0]["words"][:8] if blks else []))
        # --- audio-event signals (YAMNet): impacts, laughter, screams; the reaction pattern
        ev = [f for f in (events or {}).get("frames", []) if start <= f["t_us"] <= end]
        imp = max(ev, key=lambda f: max(f.get("explosion", 0), f.get("gunshot", 0), f.get("crash", 0)), default=None)
        impact_score = max(imp.get("explosion", 0), imp.get("gunshot", 0), imp.get("crash", 0)) if imp else 0.0
        laugh = max((f.get("laughter", 0.0) for f in ev), default=0.0)
        scream = max((f.get("scream", 0.0) for f in ev), default=0.0)
        payoff_us = imp["t_us"] if imp and impact_score >= 0.15 else int(peak_t * 1e6)
        # reaction: an exclamation or laugh within 3 s after the payoff event
        react_words = [w for w in words if payoff_us < w["start_us"] <= payoff_us + 3_000_000]
        reaction = _clip(len(EXCLAIM.findall(" ".join(w["text"] for w in react_words))) / 1.0 + laugh)
        rel_payoff = (payoff_us - start) / max(end - start, 1)
        pre_text = " ".join(w["text"] for w in words if w["start_us"] < payoff_us)
        setup_present = 1.0 if re.search(r"\b(watch|going to|gonna|let me|try|check this)\b", pre_text, re.I) else 0.0
        hook = _clip(0.4 * density + 0.4 * _clip(len(EXCLAIM.findall(first_words)) / 1.0) + 0.3 * setup_present)
        payoff = _clip(0.35 * intensity + 0.35 * impact_score / 0.5 + 0.3 * reaction
                       - (0.3 if rel_payoff < 0.15 else 0.0))       # payoff in the first moments has no build-up
        n_cuts = sum(1 for t in cut_times if start <= t <= end)
        visual = _clip(n_cuts / max(dur_s / 4, 1))
        mean_conf = sum(w["confidence"] for w in words) / len(words) if words else 0.0
        story = _clip(0.5 * setup_present + 0.5 * reaction)        # setup → event → reaction arc
        viability = round(0.28 * payoff + 0.18 * hook + 0.18 * story + 0.14 * intensity
                          + 0.10 * _clip(max(laugh, scream) / 0.5) + 0.07 * density + 0.05 * visual, 4)
        window_p50 = sorted(loud)[len(loud) // 2] if loud else -120.0
        if seed_pattern == "event_cluster":
            # longest stretch with nothing happening: quiet audio (< base - 15 LU) and no scene cut
            quiet, run_s, prev_t = 0.0, 0.0, None
            for t, m in pairs:
                if prev_t is not None:
                    step = t - prev_t
                    cut_near = any(abs(ct / 1e6 - t) < 0.3 for ct in cut_times)
                    run_s = run_s + step if (m < base - 15 and not cut_near) else 0.0
                    quiet = max(quiet, run_s)
                prev_t = t
            max_gap = quiet
        else:
            gaps = [(b["start_us"] - a["end_us"]) / 1e6 for a, b in zip(words, words[1:])]
            max_gap = max(gaps, default=0.0)
        gates = [
            {"name": "rights", "passed": True, "reason": f"class {rights['class']} record valid"},
            {"name": "audio_floor", "passed": window_p50 > -50.0,
             "reason": f"window median momentary loudness {window_p50:.1f} LUFS (floor -50)"},
            {"name": "duration", "passed": min_d <= end - start <= max_d,
             "reason": f"{dur_s:.1f}s vs allowed {c['min_duration_s']}-{c['max_duration_s']}s"},
            _music_gate(events, start, end, cfg["analysis"], rights),
            {"name": "dead_air", "passed": max_gap <= c["max_internal_gap_s"],
             "reason": (f"longest quiet, cut-free stretch {max_gap:.1f}s" if seed_pattern == "event_cluster"
                        else f"longest pause between words {max_gap:.1f}s") + f" (max {c['max_internal_gap_s']}s)"},
            {"name": "payoff_floor", "passed": viability >= c["min_viability"],
             "reason": f"viability {viability:.2f} vs min {c['min_viability']}"},
            src_gate,
            _boilerplate_gate(words),
        ]
        cands.append({
            "candidate_id": f"cand_{source_id[4:12]}_{start // 1000:08d}",
            "source_id": source_id, "version": 1,
            "seed": {"type": "moment" if seed_pattern == "event_cluster" else "coverage",
                     "pattern": seed_pattern, "moment_ids": []},
            "boundaries": {"start_us": start, "end_us": end, "time_base": "us",
                           "variants_considered": 1,
                           "rules": ["start lead-in before first word", "end after reaction tail",
                                     "never inside a word (block boundaries)"]},
            "scores": {
                "hook": {"value": round(hook, 3), "confidence": 0.2, "evidence": [first_words]},
                "payoff": {"value": round(payoff, 3), "confidence": 0.25,
                           "evidence": [f"payoff at {payoff_us / 1e6:.2f}s ({rel_payoff:.0%} into clip); "
                                        f"impact score {impact_score:.2f}; loudness peak {peak:.1f} LUFS",
                                        f"reaction within 3 s: {reaction:.2f}"]},
                "story_arc": {"value": round(story, 3), "confidence": 0.25,
                              "evidence": [f"setup line present: {bool(setup_present)}", f"reaction {reaction:.2f}"]},
                "emotional_intensity": {"value": round(intensity, 3), "confidence": 0.3},
                "pacing": {"value": round(density, 3), "confidence": 0.3, "evidence": [f"{len(words)} words in {dur_s:.1f}s"]},
                "visual_interest": {"value": round(visual, 3), "confidence": 0.2, "evidence": [f"{n_cuts} scene cuts"]},
                "audio_quality": {"value": round(mean_conf, 3), "confidence": 0.3,
                                  "evidence": ["mean ASR word confidence used as intelligibility proxy"]},
                "standalone_context": {"verdict": "unassessed", "context_cost_s": None},
            },
            "overall": {"viability": viability, "uncertainty": 0.85, "model_version": MODEL_VERSION},
            "gates": gates,
            "duplicates": {"within_run": [], "within_library": [], "semantic": []},
            "status": "proposed", "rejection_reason": None,
            "shelf_life": {"type": "evergreen", "expires_at": None},
            "transcript_excerpt": text,
            "signals": {"payoff_us": payoff_us, "impact_score": round(impact_score, 3),
                        "laughter": round(laugh, 3), "scream": round(scream, 3), "exclamations": exclaims,
                        "reaction": round(reaction, 3), "setup_present": bool(setup_present)},
        })

    # rank, then reject failures and overlaps (rejections are kept: spec 1.4)
    cands.sort(key=lambda x: x["overall"]["viability"], reverse=True)
    kept: list[dict] = []
    for cd in cands:
        failed = [g for g in cd["gates"] if not g["passed"]]
        if failed:
            cd["status"], cd["rejection_reason"] = "rejected", "; ".join(f"{g['name']}: {g['reason']}" for g in failed)
            continue
        overl = next((k for k in kept if _overlap(cd, k) > 0.5), None)
        if overl:
            cd["status"] = "rejected"
            cd["rejection_reason"] = f"duplicate: >50% overlap with higher-ranked {overl['candidate_id']}"
            cd["duplicates"]["within_run"].append(overl["candidate_id"])
            cd["gates"].append({"name": "duplicate", "passed": False, "reason": cd["rejection_reason"]})
            continue
        if len(kept) >= c["max_candidates_per_source"]:
            cd["status"], cd["rejection_reason"] = "rejected", "below per-source cap"
            continue
        cd["gates"].append({"name": "duplicate", "passed": True, "reason": "no >50% overlap"})
        kept.append(cd)
    return {"source_id": source_id, "model_version": MODEL_VERSION,
            "counts": {"proposed": len(kept), "rejected": len(cands) - len(kept)},
            "candidates": cands}


BOILERPLATE = re.compile(r"\b(hi folks|hey guys|hello everyone|welcome (back|to)|today'?s video|in this video|"
                         r"(like and )?subscribe|thanks? (you )?(very much )?for watching|see you (next time|in the next)|"
                         r"patreon|link in the description)\b", re.I)


def _boilerplate_gate(words: list[dict]) -> dict:
    """Channel intros and outros are not moments ("Hi folks, so for today's video...", E-058)."""
    hits = sorted({m.group(0).lower() for m in BOILERPLATE.finditer(" ".join(w["text"] for w in words))})
    return {"name": "boilerplate", "passed": not hits,
            "reason": "no intro/outro phrases" if not hits else f"channel intro/outro phrases: {', '.join(hits)}"}


def _source_quality_gate(video: dict | None, c: dict) -> dict:
    """A 1080x1920 short cannot be made from a tiny source: a 360x640 phone recording of a TV
    needs a 3x upscale and looks unwatchable (E-054). Unknown dimensions fail closed."""
    need = c.get("min_source_short_side", 540)
    if not video or not video.get("width") or not video.get("height"):
        return {"name": "source_quality", "passed": False, "reason": "source dimensions unknown: fail closed"}
    short = min(video["width"], video["height"])
    return {"name": "source_quality", "passed": short >= need,
            "reason": f"source {video['width']}x{video['height']}, short side {short}px (min {need}px)"}


def _event_windows(events, curve, base, cut_times, words, duration_us, c) -> list[tuple[int, int]]:
    """Windows around clusters of impact events and loudness peaks, cut on scene cuts, never inside words."""
    frames = (events or {}).get("frames", [])
    peaks = [f["t_us"] for f in frames
             if max(f.get("explosion", 0), f.get("gunshot", 0), f.get("crash", 0), f.get("scream", 0)) >= c["event_min_score"]]
    peaks += [int(t * 1e6) for t, m in curve if m >= base + c["event_loudness_lu"]]
    peaks.sort()
    clusters: list[list[int]] = []
    for t in peaks:
        if clusters and t - clusters[-1][-1] <= c["event_cluster_gap_s"] * 1e6:
            clusters[-1].append(t)
        else:
            clusters.append([t])
    out = []
    min_d, max_d = int(c["min_duration_s"] * 1e6), int(c["max_duration_s"] * 1e6)
    for cl in clusters:
        a = cl[0] - int(c["event_pre_s"] * 1e6)
        b = cl[-1] + int(c["event_post_s"] * 1e6)
        if b - a < min_d:
            pad = (min_d - (b - a)) // 2
            a, b = a - pad, b + pad
        if b - a > max_d:
            b = a + max_d
        lead_cuts = [ct for ct in cut_times if a <= ct <= cl[0] - 800_000]
        if lead_cuts:                                # don't open on unrelated shots: start at the last cut before the action
            a = max(lead_cuts)
        tail_cuts = [ct for ct in cut_times if cl[-1] + 1_500_000 <= ct <= b]
        if tail_cuts:                                # end on the first cut after the aftermath
            b = min(tail_cuts)
        if b - a < min_d:                            # too short after snapping: extend the end, then the start
            b = min(duration_us, a + min_d)
        b = _speech_safe_end(words, b, lo=cl[-1] + 1_000_000, hi=a + max_d)
        a = _speech_safe_start(words, a, lo=a - 3_000_000, hi=cl[0] - 500_000)
        a, b = max(0, a), min(duration_us, b)
        if min_d <= b - a <= max_d:
            out.append((a, b))
    return out


PAUSE_US, TAIL_US = 600_000, 400_000


def _speech_safe_end(words, b: int, lo: int, hi: int) -> int:
    """End in a pause, never mid-sentence: unpunctuated speech has no sentence marks, so a pause of
    >= 0.6 s is the boundary. Prefer the last pause before `b` (after `lo`); else the next one before `hi`."""
    inside = [w for w in words if w["start_us"] < b + PAUSE_US and w["end_us"] > b - PAUSE_US]
    if not inside:
        return b
    ws = sorted(words, key=lambda w: w["start_us"])
    for x, y in reversed(list(zip(ws, ws[1:]))):
        if lo <= x["end_us"] < b and y["start_us"] - x["end_us"] >= PAUSE_US:
            return min(x["end_us"] + TAIL_US, y["start_us"] - 100_000)
    for x, y in zip(ws, ws[1:]):
        if b <= x["end_us"] <= hi and y["start_us"] - x["end_us"] >= PAUSE_US:
            return min(x["end_us"] + TAIL_US, y["start_us"] - 100_000)
    return b


def _speech_safe_start(words, a: int, lo: int, hi: int) -> int:
    """Start in a pause, never mid-sentence: the latest pause start <= `hi`, searched back to `lo`."""
    if not [w for w in words if w["start_us"] < a + 300_000 and w["end_us"] > a - 300_000]:
        return a
    ws = sorted(words, key=lambda w: w["start_us"])
    best = None
    for x, y in zip(ws, ws[1:]):
        if y["start_us"] - x["end_us"] >= PAUSE_US and lo <= y["start_us"] <= hi:
            best = max(y["start_us"] - 300_000, x["end_us"] + 50_000)
            if y["start_us"] >= a:
                break
    return best if best is not None else a


def _music_gate(events: dict | None, start: int, end: int, a: dict, rights: dict | None = None) -> dict:
    """R26: suspected music blocks the candidate until mute/replace exists. Fails closed.
    Exception: the source's licence explicitly covers its audio (grant.covers_audio), e.g. a CC BY
    film whose score is part of the licensed work. Game radio music is never covered by default."""
    from ..analysis.audio_events import music_fraction
    if (rights or {}).get("grant") and rights["grant"].get("covers_audio"):
        frac = music_fraction(events or {}, start, end, a["music_threshold"])
        return {"name": "music_screen", "passed": True,
                "reason": f"music in {frac:.0%} of windows, covered by the source licence ({rights['grant'].get('document_ref')})"}
    if events is None or events.get("unscreened"):
        return {"name": "music_screen", "passed": False,
                "reason": "source not screened for music (model or runtime unavailable): fail closed"}
    frac = music_fraction(events, start, end, a["music_threshold"])
    return {"name": "music_screen", "passed": frac <= a["max_music_fraction"],
            "reason": f"music in {frac:.0%} of windows (max {a['max_music_fraction']:.0%}, threshold {a['music_threshold']})"
                      + ("" if frac <= a["max_music_fraction"] else "; mute/replace not implemented, so rejected")}


def _overlap(a: dict, b: dict) -> float:
    s = max(a["boundaries"]["start_us"], b["boundaries"]["start_us"])
    e = min(a["boundaries"]["end_us"], b["boundaries"]["end_us"])
    shorter = min(a["boundaries"]["end_us"] - a["boundaries"]["start_us"],
                  b["boundaries"]["end_us"] - b["boundaries"]["start_us"])
    return max(0, e - s) / max(shorter, 1)
