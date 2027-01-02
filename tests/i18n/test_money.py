# SPDX-License-Identifier: Apache-2.0
"""Prices per kWh in a reason are written in cents, in the panel and in the backend alike.

``frontend/src/lib/money.test.ts`` renders the same fixture.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from suncore.core.decisions import Reason
from suncore.i18n import LANGUAGES, load_catalogue
from suncore.i18n.money import MINOR_UNITS, OTHER_PRICE_KEYS, PRICE_ARGS
from suncore.notify.render import render_reason

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tests" / "fixtures" / "price_texts.json").read_text("utf-8"))


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c['lang']}:{c['currency']}:{c['key']}")
def test_prices_are_written_with_their_unit(case: dict[str, Any]) -> None:
    catalogue = load_catalogue(case["lang"])
    text = catalogue.render(case["key"], case["args"], currency=case["currency"])
    assert text == case["expected"]


def test_a_notification_names_the_price_in_cents() -> None:
    reason = Reason(
        key="notify.cheap_window.start", args={"start": "14:00", "end": "15:15", "price": 0.1}
    )
    assert "10.0 ct/kWh" in render_reason(reason, "en", currency="EUR").message


@pytest.mark.parametrize("language", LANGUAGES)
def test_no_message_formats_a_price_per_kwh_itself(language: str) -> None:
    path = ROOT / "suncore" / "i18n" / "catalogue" / f"{language}.json"
    formatted = re.compile(rf"\{{({'|'.join(PRICE_ARGS)}),")
    found = {k for k, v in json.loads(path.read_text("utf-8")).items() if formatted.search(v)}
    assert found <= OTHER_PRICE_KEYS


def test_the_units_equal_those_of_the_panel() -> None:
    source = (ROOT / "frontend" / "src" / "lib" / "money.ts").read_text("utf-8")
    assert dict(re.findall(r"^  ([A-Z]{3}): '([^']+)',$", source, re.M)) == MINOR_UNITS
