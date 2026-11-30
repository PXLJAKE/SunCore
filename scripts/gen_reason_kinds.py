#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Generate ``frontend/src/lib/plan/reason-kinds.json`` from ``suncore.planner.reasons``.

Every plan reason is a *state* or an *action* (Phase 8, PR 8-C). The planner's key module is the
only place that says which; the panel reads this file, so "Now" and "Next" in the panel and the
"next action" sensor of the Home Assistant surface agree. Run via
``uv run python scripts/gen_reason_kinds.py [--check]``; ``--check`` exits 1 if the committed
file is missing or outdated (CI drift guard, like ``gen_schemas.py``).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from suncore.planner.reasons import ACTION_KEYS, REASON_KINDS, STATE_KEYS, UNCLASSIFIED_KEYS

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "frontend" / "src" / "lib" / "plan" / "reason-kinds.json"


def render() -> str:
    return json.dumps(dict(sorted(REASON_KINDS.items())), indent=2) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if the file is outdated")
    args = parser.parse_args()
    problems = [f"{key}: neither a state nor an action" for key in sorted(UNCLASSIFIED_KEYS)]
    problems += [f"{key}: both a state and an action" for key in sorted(ACTION_KEYS & STATE_KEYS)]
    if problems:
        print(
            "gen_reason_kinds: every key of suncore/planner/reasons.py needs exactly one kind "
            "(ACTION_KEYS or STATE_KEYS):\n  " + "\n  ".join(problems),
            file=sys.stderr,
        )
        return 1
    text = render()
    if args.check:
        if not OUTPUT.exists() or OUTPUT.read_text(encoding="utf-8") != text:
            print(
                f"gen_reason_kinds: {OUTPUT.relative_to(ROOT)} is outdated; "
                "run `uv run python scripts/gen_reason_kinds.py`",
                file=sys.stderr,
            )
            return 1
        print(f"gen_reason_kinds: {len(REASON_KINDS)} reason kinds up to date")
        return 0
    OUTPUT.write_text(text, encoding="utf-8")
    print(f"gen_reason_kinds: wrote {len(REASON_KINDS)} reason kinds")
    return 0


if __name__ == "__main__":
    sys.exit(main())
