# SPDX-License-Identifier: Apache-2.0
"""The emergency stop is logged with who asked for it (Phase 8, PR 8-B, plan 1.4).

On 2026-11-29 the stop was set on the maintainer's system and nothing recorded it: with every
device in shadow mode it releases nothing, so there is no decision either.
"""

from __future__ import annotations

from typing import Any

from structlog.testing import capture_logs

from suncore.app.ha_entities import RuntimeCommandPort
from suncore.app.runtime import Runtime
from suncore.core.controlstate import STOP_SOURCE_API, STOP_SOURCE_HA_ENTITY


def stops(logs: list[Any]) -> list[tuple[str, str, str, bool]]:
    return [
        (e["event"], e["log_level"], e["source"], e["was_active"])
        for e in logs
        if str(e["event"]).startswith("control.emergency_stop")
    ]


async def test_a_stop_from_the_api_is_logged_with_its_source(demo_runtime: Runtime) -> None:
    with capture_logs() as logs:
        await demo_runtime.emergency_stop()
        await demo_runtime.emergency_stop()  # idempotent, and still on record
        await demo_runtime.clear_emergency_stop()
    assert stops(logs) == [
        ("control.emergency_stop", "warning", STOP_SOURCE_API, False),
        ("control.emergency_stop", "warning", STOP_SOURCE_API, True),
        ("control.emergency_stop_cleared", "warning", STOP_SOURCE_API, True),
    ]
    assert demo_runtime.control_state().emergency_stop is False


async def test_a_stop_from_the_home_assistant_entities_names_them(demo_runtime: Runtime) -> None:
    port = RuntimeCommandPort(demo_runtime)
    with capture_logs() as logs:
        await port.command_emergency_stop()
        await port.command_clear_stop()
    assert stops(logs) == [
        ("control.emergency_stop", "warning", STOP_SOURCE_HA_ENTITY, False),
        ("control.emergency_stop_cleared", "warning", STOP_SOURCE_HA_ENTITY, True),
    ]
