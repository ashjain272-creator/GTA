"""Post text: title, caption and hashtags per platform, grounded in the clip (ADR-0020).

Rules, in order:
1. Platform limits (config/metadata.yaml, E-056): hashtag caps, required tags.
2. Integrity: every word comes from the clip (the speaker's own line, the game
   name, a measured moment signal) or the licence credit. No claim the clip
   cannot prove (banned phrases), no unrelated trending tags.
3. Licence: CC BY / BY-SA footage carries its credit line.
4. Learning: each post text is generated in two variants ("arms"). Which arm
   was used is logged with the short, so real analytics can compare them once
   posts exist. Until then nothing here is claimed to raise views (spec 18.2 S2).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import yaml

ARMS = ("quote_led", "context_led")


def load_rules(repo: Path) -> dict:
    return yaml.safe_load((repo / "config" / "metadata.yaml").read_text())


def _game(rights: dict) -> str | None:
    return ((rights.get("game_policies") or [{}])[0]).get("game")


def _clean_quote(text: str) -> str:
    return text.strip().strip("“”\"").strip()


def _ok(text: str, rules: dict) -> bool:
    low = text.lower()
    return not any(b in low for b in rules["banned_phrases"])


def hashtags(plan: dict, rights: dict, platform: str, rules: dict) -> list[str]:
    tags = list(rules["always"].get(platform, []))
    game = _game(rights)
    tags += rules["games"].get(game, []) if game else []
    sig = plan.get("signals") or {}
    for m in rules["moments"]:
        req = m.get("also_requires")
        if sig.get(m["signal"], 0.0) >= m["min"] and (not req or sig.get(req, 0.0) > 0):
            tags.append(m["tag"])
    tags += rules["generic"]
    out, seen = [], set()
    for t in tags:
        if t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out[: rules["hashtag_caps"][platform]]


def titles(plan: dict, rights: dict, rules: dict) -> dict[str, str]:
    """Two grounded variants. quote_led: the speaker's line first. context_led: the game first."""
    game = _game(rights) or ""
    hook = plan.get("hook") or {}
    line = _clean_quote(hook.get("text", "").split(" · ")[-1])
    if line.lower() == game.lower() or (hook.get("source", "").startswith("source title")):
        line = ""
    words = line.split()
    if len(words) > rules["title_max_words"]:
        line = " ".join(words[: rules["title_max_words"]]) + "..."
    sig = plan.get("signals") or {}
    moment = ("firefight" if sig.get("impact_score", 0) >= 0.5 else
              "reaction" if sig.get("laughter", 0) >= 0.3 or sig.get("reaction", 0) >= 0.5 else "moment")
    context = f"{game} {moment}".strip() if game else moment.capitalize()
    quote_led = f"“{line}” | {game}" if line and game else (f"“{line}”" if line else context)
    context_led = f"{context}: “{line}”" if line else context
    return {a: t for a, t in (("quote_led", quote_led), ("context_led", context_led)) if _ok(t, rules)}


def pick_arm(short_id: str) -> str:
    """Deterministic 50/50 assignment by short id, so the comparison is not biased by choice."""
    return ARMS[int(hashlib.sha256(short_id.encode()).hexdigest(), 16) % 2]


def build(plan: dict, rights: dict, profile: dict, platform: str, repo: Path, short_id: str | None = None) -> dict:
    rules = load_rules(repo)
    tv = titles(plan, rights, rules)
    arm = pick_arm(short_id or plan.get("plan_id", "x"))
    title = tv.get(arm) or next(iter(tv.values()), "")
    tags = hashtags(plan, rights, platform, rules)
    grant = rights.get("grant") or {}
    lines = [title if platform != "youtube" else (_clean_quote(plan.get("hook", {}).get("text", "")) or title)]
    if grant.get("attribution"):
        lines.append(f"Credit: {grant['attribution']}")
    lines.append(" ".join(tags))
    tmax = profile["packaging"]["title_max_chars"]
    return {"title": title[:tmax].rstrip() if tmax else "",
            "description": "\n".join(x for x in lines if x)[: profile["packaging"]["description_max_chars"]],
            "hashtags": tags, "arm": arm, "variants": tv,
            "status": "DRAFT: grounded in the clip; effect on views unmeasured until analytics exist (ADR-0020)"}


def log_choice(repo: Path, short_id: str, platform: str, text: dict) -> None:
    """Append-only record of which variant went with which short (the learning dataset)."""
    p = repo / "data" / "metadata_log.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps({"short_id": short_id, "platform": platform, "arm": text["arm"], "title": text["title"],
                            "hashtags": text["hashtags"]}) + "\n")


def hashtag_ok(tag: str) -> bool:
    return bool(re.fullmatch(r"#[A-Za-z0-9_]{2,40}", tag))
