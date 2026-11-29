# SPDX-License-Identifier: Apache-2.0
"""Every notification that leaves SunCore is logged (Phase 8, PR 8-B, plan 1.4).

Errors and safety events as warnings, so the diagnostics export (warnings and above) can answer
"which message was sent, and when"; the text itself, with its names, stays out of the log.
"""

from __future__ import annotations

from typing import Any

from structlog.testing import capture_logs

from suncore.core.config import NotificationsConfig
from suncore.core.decisions import Reason
from suncore.ha.connection import HAError
from suncore.notify import Category, NotifyEvent
from tests.notify.test_service import ENTITY, SERVICE, T0, StubConnection, started


def sent(logs: list[Any]) -> list[dict[str, Any]]:
    return [dict(e) for e in logs if e["event"] == "notify.sent"]


PAUSED = NotifyEvent(
    Category.ERROR,
    "paused:pump",
    Reason(
        key="notify.error.paused_by_input",
        args={
            "count": 1,
            "devices": "Pool pump",
            "kind": "stale",
            "minutes": 5,
            "entity_id": "sensor.pool_power",
        },
    ),
    T0,
)


async def test_an_error_is_logged_as_a_warning_without_its_text() -> None:
    rig = await started(NotificationsConfig(targets=(SERVICE, ENTITY)))
    with capture_logs() as logs:
        await rig.service.submit(PAUSED)
    assert sent(logs) == [
        {
            "event": "notify.sent",
            "log_level": "warning",
            "key": "paused:pump",
            "category": "error",
            "text": "notify.error.paused_by_input",
            "persistent": True,
            "pushed": True,
        }
    ]
    assert "Pool pump" not in str(logs)
    await rig.service.stop()


async def test_an_ordinary_message_is_logged_as_info() -> None:
    rig = await started(NotificationsConfig(targets=(SERVICE,)))
    rig.propose()
    with capture_logs() as logs:
        await rig.tick()
    [entry] = sent(logs)
    assert entry["log_level"] == "info"
    assert entry["category"] == "proposal"
    assert entry["key"] == "proposal:i1"
    assert entry["persistent"] is False
    assert entry["pushed"] is True
    await rig.service.stop()


async def test_a_safety_event_with_its_push_switched_off_is_still_logged() -> None:
    config = NotificationsConfig(targets=(SERVICE,))
    config = config.model_copy(
        update={"categories": config.categories.model_copy(update={"safety": False})}
    )
    rig = await started(config)
    rig.source.emergency = False
    await rig.tick()  # the baseline
    rig.source.emergency = True
    with capture_logs() as logs:
        await rig.tick()
    [entry] = sent(logs)
    assert entry["log_level"] == "warning"
    assert entry["category"] == "safety"
    assert entry["persistent"] is True
    assert entry["pushed"] is False
    await rig.service.stop()


async def test_what_was_not_delivered_is_not_logged_as_sent() -> None:
    conn = StubConnection(notify_error=HAError("boom"))
    rig = await started(NotificationsConfig(targets=(SERVICE,)), conn)
    with capture_logs() as logs:
        await rig.service.submit(PAUSED)
    assert sent(logs) == []
    assert any(e["event"] == "notify.delivery_failed" for e in logs)
    await rig.service.stop()


async def test_a_duplicate_is_logged_once() -> None:
    rig = await started(NotificationsConfig(targets=(SERVICE,)))
    with capture_logs() as logs:
        await rig.service.submit(PAUSED)
        await rig.service.submit(PAUSED)
    assert len(sent(logs)) == 1
    await rig.service.stop()
