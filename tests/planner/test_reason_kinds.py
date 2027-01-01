# SPDX-License-Identifier: Apache-2.0
"""State or action (Phase 8, PR 8-C): every plan reason has exactly one kind.

The kind decides what "Now" and "Next" in the panel and the "next action" sensor may show. The
maintainer's finding of 2026-11-29: "battery at its reserve, the house draws from the grid" was
announced as the next planned action.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from suncore.planner import reasons
from suncore.planner.reasons import (
    ACTION,
    ACTION_KEYS,
    REASON_KINDS,
    STATE,
    STATE_KEYS,
    UNCLASSIFIED_KEYS,
    reason_kind,
)

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "gen_reason_kinds.py"
GENERATED = ROOT / "frontend" / "src" / "lib" / "plan" / "reason-kinds.json"
LOCALES = ROOT / "frontend" / "src" / "lib" / "i18n" / "locales"
FIXTURE = ROOT / "frontend" / "src" / "lib" / "plan" / "fixtures" / "plan-2026-11-29.json"


def module_keys() -> set[str]:
    return {
        value
        for name, value in vars(reasons).items()
        if name.isupper() and isinstance(value, str) and value.startswith("planner.")
    }


@pytest.fixture(scope="module")
def gen() -> ModuleType:
    spec = importlib.util.spec_from_file_location("gen_reason_kinds", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_every_key_has_exactly_one_kind() -> None:
    keys = module_keys()
    assert len(keys) > 50
    assert not UNCLASSIFIED_KEYS
    assert keys == ACTION_KEYS | STATE_KEYS
    assert not ACTION_KEYS & STATE_KEYS
    assert set(REASON_KINDS) == keys
    assert {k for k, kind in REASON_KINDS.items() if kind == ACTION} == ACTION_KEYS
    assert {k for k, kind in REASON_KINDS.items() if kind == STATE} == STATE_KEYS


def test_actions_are_what_the_plan_of_phase_8_names() -> None:
    """Plan 4.1: grid charging, holding back discharge, starting, running or holding back a
    device, limiting export, a target charge. Changing this list changes what users are told
    SunCore is about to do, so it is pinned here."""
    assert sorted(ACTION_KEYS) == [
        "planner.battery.feed_in_limit",
        "planner.battery.feed_in_price",
        "planner.battery.feed_in_value",
        "planner.battery.grid_charge",
        "planner.battery.hold_for_evening",
        "planner.battery.hold_for_expected_price",
        "planner.battery.hold_for_next_days",
        "planner.battery.hold_for_price",
        "planner.battery.one_off_hold",
        "planner.battery.one_off_target",
        "planner.battery.user_target",
        "planner.device.surplus",
        "planner.device.throttled",
        "planner.ev.floor",
        "planner.ev.grid_for_target",
        "planner.ev.surplus",
        "planner.export.limit",
        "planner.export.negative_price_avoided",
        "planner.grid.para14a",
        "planner.job.start",
        "planner.thermal.preheat_grid",
        "planner.thermal.preheat_surplus",
    ]


@pytest.mark.parametrize(
    "key",
    [
        "planner.battery.at_reserve",
        "planner.grid.import",
        "planner.interval.balanced",
        "planner.battery.charge_surplus",
        "planner.battery.evening_target",
        "planner.battery.target_shortfall",
        "planner.export.surplus",
    ],
)
def test_what_happens_anyway_is_a_state(key: str) -> None:
    assert reason_kind(key) == STATE


def test_an_unknown_key_is_a_state() -> None:
    assert reason_kind("planner.something.new") == STATE
    assert reason_kind("safety.emergency_stop") == STATE
    assert reason_kind("") == STATE


def test_the_generated_file_is_up_to_date(gen: ModuleType) -> None:
    assert GENERATED.read_text(encoding="utf-8") == gen.render()
    assert json.loads(GENERATED.read_text(encoding="utf-8")) == dict(REASON_KINDS)


def test_the_generator_check_passes_on_the_tree(
    gen: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sys, "argv", ["gen_reason_kinds.py", "--check"])
    assert gen.main() == 0


def test_the_generator_refuses_a_key_without_a_kind(
    gen: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["gen_reason_kinds.py", "--check"])
    monkeypatch.setattr(gen, "UNCLASSIFIED_KEYS", frozenset({"planner.new.thing"}))
    assert gen.main() == 1
    assert "planner.new.thing: neither a state nor an action" in capsys.readouterr().err


def test_the_generator_refuses_a_key_with_both_kinds(
    gen: ModuleType, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["gen_reason_kinds.py", "--check"])
    monkeypatch.setattr(gen, "STATE_KEYS", STATE_KEYS | {"planner.battery.grid_charge"})
    assert gen.main() == 1
    assert "planner.battery.grid_charge: both" in capsys.readouterr().err


def test_the_generator_check_notices_an_outdated_file(
    gen: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    stale = tmp_path / "reason-kinds.json"
    stale.write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["gen_reason_kinds.py", "--check"])
    monkeypatch.setattr(gen, "OUTPUT", stale)
    monkeypatch.setattr(gen, "ROOT", tmp_path)
    assert gen.main() == 1
    monkeypatch.setattr(sys, "argv", ["gen_reason_kinds.py"])
    assert gen.main() == 0
    assert stale.read_text(encoding="utf-8") == gen.render()


@pytest.mark.parametrize("lang", ["en", "de"])
def test_every_classified_key_has_a_text(lang: str) -> None:
    catalogue = json.loads((LOCALES / f"{lang}.json").read_text(encoding="utf-8"))
    assert sorted(k for k in REASON_KINDS if k not in catalogue) == []


def test_the_plan_of_2026_11_29_holds_no_action() -> None:
    """The fixture the panel tests use (reconstructed from the maintainer's description): the
    reserve, a derived evening target and its shortfall. Nothing in it is an action."""
    plan = json.loads(FIXTURE.read_text(encoding="utf-8"))
    keys = {r["key"] for i in plan["intervals"] for r in i["reasons"]}
    assert keys == {
        "planner.battery.at_reserve",
        "planner.battery.evening_target",
        "planner.battery.target_shortfall",
    }
    assert {reason_kind(k) for k in keys} == {STATE}
