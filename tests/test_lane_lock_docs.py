# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The heavy-lane lock is documented where its users look, and every key of it has a trust level."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_the_reference_page_describes_the_lock():
    text = (ROOT / "docs" / "reference" / "watches-and-watchdogs.md").read_text(encoding="utf-8")
    for needle in ("## Heavy-lane lock", "hk lanes run", "hk lanes abort", "lock_dir", "held_env", "owner_env",
                   "lane-audit.log", "heavy-lane.lock", "HK_LANE_HELD", "MISE_TASK_PGID_MANAGED", "exclusive: HELD|free",
                   "--lane light", "priority_prefixes", "priority_yield_max_min", "light_slots", "light_held_env",
                   "heavy-lane.light", "heavy-lane.promote-waiting.json", "HK_LANE_LIGHT_HELD",
                   "heavy_patterns", "heavy-lane.queue", "heavy-lane.light.queue"):
        assert needle in text, needle


def test_every_new_key_has_a_trust_level():
    table = (ROOT / "docs" / "reference" / "trust-levels.md").read_text(encoding="utf-8")
    for key in ("lanes.lock_dir", "lanes.held_env", "lanes.owner_env", "lanes.priority_prefixes",
                "lanes.priority_yield_max_min", "lanes.light_slots", "lanes.light_held_env", "lanes.heavy_patterns"):
        assert f"| `{key}` | user | never |" in table, key

