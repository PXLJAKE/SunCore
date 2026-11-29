# SPDX-License-Identifier: Apache-2.0
"""The start-up poll of the control stack (Phase 8, PR 8-A): ``get_config`` -> ``state``.

The start-up grace ends when Home Assistant reports ``RUNNING`` (or does not report a state at
all); every other answer, a failed call and a slow call leave it running until its time limit.
The poll runs inside the tick and never holds it up for longer than its own short timeout.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from datetime import timedelta
from typing import Any

import pytest

from suncore.app import control
from suncore.app.control import ControlStack
from suncore.app.runtime import Runtime


async def started(runtime: Runtime) -> ControlStack:
    """The demo stack with its background tick stopped and a fresh start-up grace running."""
    stack = runtime.stack
    assert stack is not None
    async with asyncio.timeout(5):
        while not stack.recovered:  # noqa: ASYNC110 - polling a plain attribute
            await asyncio.sleep(0.01)
    await stack._stop_tasks()
    stack.gate.begin_startup()
    assert stack.gate.startup_active()
    return stack


def answer(stack: ControlStack, monkeypatch: pytest.MonkeyPatch, config: Any) -> list[int]:
    """Make ``get_config`` answer ``config`` (an exception is raised); returns the call log."""
    calls: list[int] = []

    async def get_config() -> Mapping[str, Any]:
        calls.append(1)
        if isinstance(config, BaseException):
            raise config
        return config  # type: ignore[no-any-return]

    monkeypatch.setattr(stack._connection, "get_config", get_config)
    return calls


async def test_running_ends_the_start_up_grace(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = await started(demo_runtime)
    calls = answer(stack, monkeypatch, {"state": "RUNNING", "time_zone": "UTC"})
    await stack._poll_startup()
    assert not stack.gate.startup_active()
    assert calls == [1]
    await stack._poll_startup()  # nothing to ask once the grace is over
    assert calls == [1]


async def test_a_server_without_the_state_field_ends_the_grace(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = await started(demo_runtime)
    answer(stack, monkeypatch, {"time_zone": "UTC"})
    await stack._poll_startup()
    assert not stack.gate.startup_active()


@pytest.mark.parametrize("state", ["STARTING", "NOT_RUNNING", "STOPPING", "FINAL_WRITE", "", 1])
async def test_any_other_state_keeps_the_grace_running(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch, state: object
) -> None:
    stack = await started(demo_runtime)
    calls = answer(stack, monkeypatch, {"state": state})
    await stack._poll_startup()
    await stack._poll_startup()
    assert stack.gate.startup_active()
    assert calls == [1, 1]  # asked again with every tick


@pytest.mark.parametrize(
    "error", [RuntimeError("boom"), TimeoutError("no result"), ConnectionError("gone")]
)
async def test_a_failed_call_keeps_the_grace_running_and_is_not_raised(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    stack = await started(demo_runtime)
    answer(stack, monkeypatch, error)
    await stack._poll_startup()
    assert stack.gate.startup_active()


async def test_a_slow_answer_does_not_hold_up_the_tick(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review of PR 8-A, F6: the poll gives up after its own short timeout, not after the
    command timeout of the connection, and the pending call is cancelled."""
    stack = await started(demo_runtime)
    cancelled = asyncio.Event()

    async def never() -> Mapping[str, Any]:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return {}

    monkeypatch.setattr(stack._connection, "get_config", never)
    monkeypatch.setattr(control, "STARTUP_POLL_TIMEOUT_S", 0.05)
    began = time.monotonic()
    await stack._poll_startup()
    assert time.monotonic() - began < 1.0
    assert cancelled.is_set()
    assert stack.gate.startup_active()


def test_the_poll_timeout_is_far_below_the_command_timeout() -> None:
    assert 0 < control.STARTUP_POLL_TIMEOUT_S <= 5.0


async def test_the_time_limit_ends_a_grace_that_never_hears_running(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = await started(demo_runtime)
    answer(stack, monkeypatch, {"state": "STARTING"})
    limit = stack.gate.settings.startup_grace_s
    watchdog = stack.watchdog
    now = stack.now()
    assert watchdog.startup_active(now)
    await stack._poll_startup()
    assert watchdog.startup_active(now + timedelta(seconds=limit - 1))
    assert not watchdog.startup_active(now + timedelta(seconds=limit))


async def test_recover_begins_a_start_up_and_asks_at_once(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A host reboot starts SunCore and Home Assistant together: the first connect begins the
    start-up grace, and one poll right away keeps it for a starting server."""
    stack = await started(demo_runtime)
    stack.gate.ha_running()
    assert not stack.gate.startup_active()
    calls = answer(stack, monkeypatch, {"state": "STARTING"})
    stack.recovered = False
    await stack.recover()
    assert stack.recovered
    assert calls == [1]
    assert stack.gate.startup_active()


async def test_recover_beside_a_running_home_assistant_costs_no_pause(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = await started(demo_runtime)
    stack.gate.ha_running()
    calls = answer(stack, monkeypatch, {"state": "RUNNING"})
    stack.recovered = False
    await stack.recover()
    assert calls == [1]
    assert not stack.gate.startup_active()


async def test_a_reconnect_begins_a_start_up_and_asks_at_once(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After a connection loss the restored link starts the grace again, and the stack asks in
    the same step instead of waiting for the next tick."""
    stack = await started(demo_runtime)
    stack.gate.ha_running()
    await stack._disconnected()
    stack._lost = True
    calls = answer(stack, monkeypatch, {"state": "STARTING"})
    await stack._connected()
    assert not stack._lost
    assert calls == [1]
    assert stack.gate.startup_active()
    assert stack.watchdog.pause_reason("nobody", stack.now()) is not None


async def test_the_poll_never_waits_longer_than_a_tick(
    demo_runtime: Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = await started(demo_runtime)

    async def never() -> Mapping[str, Any]:
        await asyncio.sleep(3600)
        return {}

    monkeypatch.setattr(stack._connection, "get_config", never)
    monkeypatch.setattr(control, "STARTUP_POLL_TIMEOUT_S", 30.0)
    monkeypatch.setattr(stack, "_settings", stack._settings.model_copy(update={"tick_s": 0.05}))
    began = time.monotonic()
    await stack._poll_startup()
    assert time.monotonic() - began < 2.0
    assert stack.gate.startup_active()
