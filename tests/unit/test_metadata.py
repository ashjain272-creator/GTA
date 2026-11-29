"""Post text (ADR-0020): grounded titles, capped hashtags, licence credit, no clickbait."""
from __future__ import annotations

from pathlib import Path

import pytest

from clipops.packaging.bundle import load_profile
from clipops.packaging.metadata import build, hashtag_ok, load_rules, pick_arm, titles

REPO = Path(__file__).resolve().parents[2]
RIGHTS = {"game_policies": [{"game": "Grand Theft Auto V"}],
          "grant": {"attribution": "Clip, Someone, CC BY 4.0"}}
PLAN = {"plan_id": "plan_x", "hook": {"text": "“Did that car just fly?”", "source": "verbatim transcript quote"},
        "signals": {"impact_score": 0.6, "laughter": 0.4, "reaction": 0.7}}


@pytest.mark.smoke
@pytest.mark.parametrize("platform,cap", [("youtube", 3), ("instagram", 5), ("tiktok", 5)])
def test_hashtags_are_capped_valid_and_only_about_this_clip(platform, cap):
    t = build(PLAN, RIGHTS, load_profile(REPO, platform), platform, REPO, short_id="s1")
    assert len(t["hashtags"]) <= cap and all(hashtag_ok(h) for h in t["hashtags"])
    allowed = {"#Shorts", "#GTA5", "#GTAV", "#GTA", "#funny", "#clutch", "#gameplay", "#gaming"}
    assert set(t["hashtags"]) <= allowed
    assert "Credit: Clip, Someone, CC BY 4.0" in t["description"]


@pytest.mark.smoke
def test_titles_use_the_speakers_words_and_never_clickbait():
    rules = load_rules(REPO)
    tv = titles(PLAN, RIGHTS, rules)
    assert all("Did that car just fly?" in v for v in tv.values())
    bait = dict(PLAN, hook={"text": "“You won't believe this insane jump”", "source": "verbatim transcript quote"})
    assert titles(bait, RIGHTS, rules) == {}          # a banned phrase removes the variant instead of posting it


@pytest.mark.smoke
def test_arm_assignment_is_deterministic_and_balanced():
    arms = [pick_arm(f"short_{i}") for i in range(400)]
    assert arms == [pick_arm(f"short_{i}") for i in range(400)]
    assert 150 < arms.count("quote_led") < 250
