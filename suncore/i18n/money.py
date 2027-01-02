# SPDX-License-Identifier: Apache-2.0
"""Prices per kWh in a reason as people read them: in cents.

Twin of ``frontend/src/lib/money.ts`` (``priceArgs``). A reason carries its prices as plain numbers
in the currency per kWh; planner and safety do not know the currency. The catalogue writes the
arguments of :data:`PRICE_ARGS` as ``{price}`` and the text with its unit is put in here.
"""

from __future__ import annotations

import math
from typing import Final

from suncore.i18n.plural import format_number
from suncore.i18n.renderer import MessageArgs

MINOR_UNITS: Final = {
    "EUR": "ct",
    "USD": "¢",
    "CAD": "¢",
    "AUD": "c",
    "NZD": "c",
    "GBP": "p",
    "CHF": "Rp.",
    "DKK": "øre",
    "NOK": "øre",
    "SEK": "öre",
    "PLN": "gr",
}
"""Currencies whose prices per kWh are quoted in the hundredth, with its sign."""

PRICE_ARGS: Final = ("price", "later_price", "surcharge")
OTHER_PRICE_KEYS: Final = frozenset({"planner.grid.peak"})
"""Messages whose ``price`` is not per kWh (the capacity price is per kW and month)."""


def _number(value: str | int | float | bool | None) -> float | None:
    """The price as a number; ``None`` for what is none (``"unknown"``)."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def format_price(value: float, currency: str | None, language: str) -> str:
    """``34.41 ct/kWh``; ``0.344 XYZ/kWh`` without a smaller unit, ``0.344/kWh`` without a currency."""
    sign = MINOR_UNITS.get(currency or "")
    if sign is not None:
        # Twelve digits cut the binary rest of the multiplication, as in the frontend.
        cents = float(f"{value * 100:.12g}")
        text = format_number(language, cents, min_fraction=1, max_fraction=2)
        return f"{text} {sign}/kWh"
    text = format_number(language, value, min_fraction=3, max_fraction=3)
    return f"{text} {currency}/kWh" if currency else f"{text}/kWh"


def price_args(
    key: str, args: MessageArgs | None, currency: str | None, language: str
) -> MessageArgs | None:
    """``args`` with the prices per kWh written out; everything else unchanged."""
    if not args or key in OTHER_PRICE_KEYS:
        return args
    shown = {
        name: format_price(number, currency, language)
        for name in PRICE_ARGS
        if (number := _number(args.get(name))) is not None
    }
    return {**args, **shown} if shown else args
