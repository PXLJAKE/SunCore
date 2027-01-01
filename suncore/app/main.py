# SPDX-License-Identifier: Apache-2.0
"""Composition root: wires settings, storage, Home Assistant, safety gate and the API.

One asyncio process. Uvicorn runs in-process; SIGTERM/SIGINT stop the server first,
then the HA connection and the database are closed (``Runtime.stop``).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import tempfile
from collections.abc import Awaitable, Callable, Generator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import structlog
import uvicorn

from suncore import __version__
from suncore.api import create_app
from suncore.app.demo import DemoClock, demo_tick_s
from suncore.app.lab import LAB_DIR, LabService, LabStores
from suncore.app.logconfig import configure_logging
from suncore.app.recorder import MeasurementRecorder
from suncore.app.runtime import DB_FILENAME, Runtime, utc_now
from suncore.app.settings import ENV_SUPERVISOR_TOKEN, Settings, load_settings, under_supervisor
from suncore.core.control import ControlSettings
from suncore.ha import (
    EntityCache,
    EntityCatalogue,
    HAConnection,
    WebSocketConnection,
    transport_from_env,
)
from suncore.ha.redact import register_secret
from suncore.lab.house import LAB_STEP_S
from suncore.safety.gate import Clock
from suncore.storage import (
    ConfigStore,
    Database,
    DecisionLog,
    FlexStateStore,
    LearnedParamStore,
    PlanSnapshotStore,
    PowerModelStateStore,
    SqliteRuntimeStore,
    TimeseriesStore,
    open_timeseries_or_recover,
)
from suncore.storage.timeseries import TS_FILENAME
from suncore.templates import load_templates

log = structlog.get_logger(__name__)

DEMO_SCENARIO = "summer_day"
LAB_DEMO_STEP_S = 60
"""The accelerated demo clock would otherwise ask for a dozen lab steps a second."""


@dataclass(frozen=True, slots=True)
class DemoWiring:
    """What demo mode swaps in: the fake connection and the clock/cadences that go with it."""

    connection: HAConnection
    clock: Clock
    control_sleep: Callable[[float], Awaitable[None]]
    control_settings: ControlSettings
    cadences: Mapping[str, float]
    second_connection: Callable[[], HAConnection]
    """Another client of the same fake Home Assistant, for the lab."""


def _demo_wiring(settings: Settings) -> DemoWiring:
    """The fake Home Assistant on an accelerated clock (the controller shares its time base)."""
    from suncore.sim.demo_devices import DemoDevices  # noqa: PLC0415
    from suncore.sim.fake_ha import FakeHAConnection  # noqa: PLC0415
    from suncore.sim.scenario import load_scenario  # noqa: PLC0415

    scenario = load_scenario(DEMO_SCENARIO)
    if settings.demo_battery_control:
        from suncore.sim.inverter import InverterParams  # noqa: PLC0415

        scenario = scenario.model_copy(
            update={
                "house": scenario.house.model_copy(update={"inverter": InverterParams()}),
            }
        )
    start = scenario.start
    begin = start.replace(
        hour=settings.demo_start_time.hour,
        minute=settings.demo_start_time.minute,
        second=0,
        microsecond=0,
    )
    offset_s = (begin - start).total_seconds() % scenario.duration_s
    clock = DemoClock(start + timedelta(seconds=offset_s), settings.demo_speed)

    def connect(at_s: float) -> FakeHAConnection:
        return FakeHAConnection(
            scenario,
            clock=clock,
            speed=settings.demo_speed,
            start_offset_s=at_s,
            demo_flex=settings.demo_flex,
        )

    connection = connect(offset_s)
    tick_s = demo_tick_s(settings.controller_interval_s, settings.demo_speed)
    return DemoWiring(
        connection=connection,
        clock=clock,
        control_sleep=clock.sleep,
        control_settings=ControlSettings(tick_s=tick_s),
        cadences=DemoDevices(scenario, flex=settings.demo_flex).devices.heartbeats(),
        second_connection=lambda: connect(
            (clock() - scenario.start).total_seconds() % scenario.duration_s
        ),
    )


async def seed_demo_flex_state(runtime: Runtime) -> None:
    """The runtime state of the demo's flexible loads: the car's target and the armed washing job.

    Written to ``flex_state`` of the demo's throw-away database, like the API would (nothing
    reaches a device, the demo stays in shadow). Times follow the demo clock, so the demo is
    the same whatever the wall clock says. Without ``SUNCORE_DEMO_FLEX`` (and outside the demo)
    nothing happens.
    """
    if not (runtime.demo and runtime.settings.demo_flex):
        return
    from suncore.sim.demo_flex import (  # noqa: PLC0415
        WALLBOX_ID,
        WASHER_ID,
        demo_ev_target,
        demo_washer_deadline,
    )

    now = runtime.clock()
    tz = runtime.timezone()
    local = now.astimezone(tz)
    mode, target = demo_ev_target(local)
    await runtime.set_ev_state(WALLBOX_ID, mode, target)
    await runtime.arm_program(WASHER_ID, demo_washer_deadline(local))
    runtime.demo_user = demo_flex_user


async def demo_flex_user(runtime: Runtime) -> None:
    """The demo's user arms a job for every load of the washing machine (as long as it runs).

    The simulator loads the machine again whenever a programme has finished; without this the
    demo would show a job for the first load only and none for the rest of the (accelerated)
    day. Scenario time, no wall clock.
    """
    from suncore.sim.demo_flex import WASHER_ID  # noqa: PLC0415
    from suncore.sim.fake_ha import FakeHAConnection  # noqa: PLC0415

    connection = runtime.connection
    if not isinstance(connection, FakeHAConnection):
        return
    while True:
        await runtime.control_sleep(60.0)
        try:
            demo = connection.demo
        except AssertionError:  # not connected yet
            continue
        await demo_flex_user_tick(runtime, demo.devices.devices.get(WASHER_ID))


async def demo_flex_user_tick(runtime: Runtime, washer: object) -> bool:
    """One step of :func:`demo_flex_user`: arm a job if the washing machine is loaded and has none.

    Returns whether a job was armed. Separate from the loop so a test can drive it with its own
    clock (``runtime.clock``) and a simulated programme, without any sleeping.
    """
    from suncore.sim.demo_flex import WASHER_ID, demo_washer_deadline  # noqa: PLC0415
    from suncore.sim.devices import SimProgram  # noqa: PLC0415

    if not isinstance(washer, SimProgram) or not washer.loaded:
        return False
    if runtime.program_jobs.current(WASHER_ID) is not None:
        return False
    try:
        await runtime.arm_program(WASHER_ID, demo_washer_deadline(runtime.clock()))
    except Exception:
        log.exception("demo.washer_arm_failed")
        return False
    return True


def _lab_service(
    main: Runtime, data_dir: Path, env: Mapping[str, str], wiring: DemoWiring | None
) -> LabService:
    """The lab of ``main``: a second runtime on a connection of its own (ADR-0030)."""

    def connect_home() -> HAConnection:
        if wiring is not None:
            return wiring.second_connection()
        return WebSocketConnection(transport_from_env(env))

    async def build(
        lab_dir: Path, connection: HAConnection, seed: Callable[[LabStores], Awaitable[None]]
    ) -> Runtime:
        settings = main.settings.model_copy(update={"data_dir": lab_dir, "demo_mode": False})
        return await build_runtime(
            settings,
            env=env,
            connection=connection,
            clock=main.clock,
            lab_of=main,
            lab_seed=seed,
        )

    step_s = LAB_STEP_S if wiring is None else LAB_DEMO_STEP_S
    return LabService(main, data_dir / LAB_DIR, connect_home, build, step_s)


async def build_runtime(  # noqa: PLR0912, PLR0915 - the composition root
    settings: Settings,
    *,
    env: Mapping[str, str] | None = None,
    connection: HAConnection | None = None,
    clock: Clock = utc_now,
    lab_of: Runtime | None = None,
    lab_seed: Callable[[LabStores], Awaitable[None]] | None = None,
) -> Runtime:
    """Open the database and create the services. Nothing is connected yet.

    ``lab_of``: build the lab of that runtime (ADR-0030): its time base and templates, no lab of
    its own; ``lab_seed`` fills the stores before the services read them.

    ``connection`` lets tests inject a connection (any ``HAConnection``); without it demo
    mode builds a ``FakeHAConnection`` on an accelerated clock (``suncore.app.demo``: the
    controller runs the production stack in shadow mode against the simulated house) and
    otherwise the transport is chosen from ``env``. The demo never touches ``/data``.
    """
    env = os.environ if env is None else env
    demo = settings.demo_mode
    tempdir: tempfile.TemporaryDirectory[str] | None = None
    wiring: DemoWiring | None = None
    if demo:
        # The demo never touches /data: a throw-away database holds the demo site.
        tempdir = tempfile.TemporaryDirectory(prefix="suncore-demo-")
        data_dir = Path(tempdir.name)
        if connection is None:
            wiring = _demo_wiring(settings)
            connection = wiring.connection
            clock = wiring.clock
    else:
        data_dir = settings.data_dir
        data_dir.mkdir(parents=True, exist_ok=True)
    db = await Database.open(data_dir / DB_FILENAME)
    timeseries_db: Database | None = None
    try:
        timeseries_db = await open_timeseries_or_recover(data_dir / TS_FILENAME)
        config = ConfigStore(db)
        if connection is None:
            connection = WebSocketConnection(transport_from_env(env))
        decision_log = DecisionLog(db)
        timeseries = None if timeseries_db is None else TimeseriesStore(timeseries_db)
        cache = EntityCache(clock=clock)
        catalogue = EntityCatalogue(connection, wall_clock=clock)
        user_templates = None if demo else data_dir / "templates"
        template_catalog = (
            lab_of.template_catalog
            if lab_of is not None
            else load_templates(settings.templates_dir, user_templates, app_version=__version__)
        )
        for error in template_catalog.errors:
            log.warning("templates.user_template_invalid", file=str(error))
        if demo:
            # The demo starts fully set up (the wizard stays reachable).
            from suncore.sim.demo_config import seed_demo_config  # noqa: PLC0415
            from suncore.sim.fake_ha import demo_site_config  # noqa: PLC0415

            await config.put_site(demo_site_config())
            await seed_demo_config(
                config,
                template_catalog,
                battery_control=settings.demo_battery_control,
                flex=settings.demo_flex,
            )
            if wiring is not None and settings.demo_history_days > 0 and timeseries is not None:
                from suncore.sim.demo_history import (  # noqa: PLC0415
                    seed_demo_decisions,
                    seed_demo_history,
                    seed_demo_plans,
                )

                seeded_at = clock()
                await seed_demo_history(timeseries, now=seeded_at, days=settings.demo_history_days)
                await seed_demo_decisions(decision_log, now=seeded_at)
                await seed_demo_plans(PlanSnapshotStore(db, clock=clock), now=seeded_at)
        elif lab_seed is not None:
            await lab_seed(LabStores(config, timeseries, template_catalog))
        else:
            await config.migrate_legacy_forecast()
        # Demo: `db` lives in a throw-away temp dir, so nothing below touches /data either.
        runtime = Runtime(
            settings=settings,
            db=db,
            config=config,
            decision_log=decision_log,
            runtime_store=SqliteRuntimeStore(db, clock=clock),
            power_store=PowerModelStateStore(db, clock=clock),
            flex_store=FlexStateStore(db, clock=clock),
            plans=PlanSnapshotStore(db, clock=clock),
            learned=LearnedParamStore(db, clock=clock),
            timeseries_db=timeseries_db,
            timeseries=timeseries,
            recorder=MeasurementRecorder(timeseries),
            connection=connection,
            cache=cache,
            catalogue=catalogue,
            template_catalog=template_catalog,
            clock=clock,
            demo=demo,
            supervised=under_supervisor(env),
        )
        if wiring is not None:
            runtime.real_clock = utc_now
            runtime.control_sleep = wiring.control_sleep
            runtime.control_settings = wiring.control_settings
            runtime.extra_cadences = wiring.cadences
        if lab_of is not None:
            runtime.is_lab = True
            runtime.real_clock = lab_of.real_clock
            runtime.control_sleep = lab_of.control_sleep
            runtime.control_settings = lab_of.control_settings
        else:
            runtime.lab = _lab_service(runtime, data_dir, env, wiring)
        runtime._tempdir = tempdir
        await runtime.prepare()
        await seed_demo_flex_state(runtime)
    except BaseException:
        if timeseries_db is not None:
            await timeseries_db.close()
        await db.close()
        if tempdir is not None:
            tempdir.cleanup()
        raise
    return runtime


class _Server(uvicorn.Server):
    """Uvicorn without its own signal capture: the composition root owns signals."""

    @contextlib.contextmanager
    def capture_signals(self) -> Generator[None, None, None]:
        yield


def make_server(runtime: Runtime) -> uvicorn.Server:
    app = create_app(runtime)
    config = uvicorn.Config(
        app,
        host=runtime.settings.host,
        port=runtime.settings.port,
        log_config=None,  # our logging setup stays in charge
        access_log=False,
        server_header=False,
        # The peer check reads the TCP peer; X-Forwarded-For must never replace it (uvicorn
        # trusts it from loopback by default). Security review 1.0, SEC-05.
        proxy_headers=False,
        lifespan="off",
    )
    return _Server(config)


async def serve(
    runtime: Runtime,
    *,
    stop: asyncio.Event | None = None,
    install_signals: bool = True,
    server_factory: Callable[[Runtime], uvicorn.Server] = make_server,
) -> bool:
    """Run until ``stop`` is set or SIGTERM/SIGINT arrives, then shut down in order."""
    stop = stop or asyncio.Event()
    loop = asyncio.get_running_loop()
    installed: list[signal.Signals] = []
    if install_signals:
        for sig in (signal.SIGTERM, signal.SIGINT):
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.add_signal_handler(sig, stop.set)
                installed.append(sig)
    server = server_factory(runtime)
    try:
        await runtime.start()
        server_task = asyncio.create_task(server.serve(), name="suncore-http")
        stop_task = asyncio.create_task(stop.wait(), name="suncore-stop")
        done, _ = await asyncio.wait({server_task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
        server.should_exit = True
        await server_task
        stop_task.cancel()
        clean = not (server_task in done and not stop.is_set())
        if not clean:
            log.error("http.server_exited")
    finally:
        await runtime.stop()
        for sig in installed:
            loop.remove_signal_handler(sig)
    return clean


def warn_if_peer_check_disabled(settings: Settings) -> bool:
    """Log loudly when ``SUNCORE_ALLOW_ANY_PEER`` is set (development only; the app options
    cannot set it). Security review 1.0, SEC-04."""
    if not settings.allow_any_peer:
        return False
    log.warning(
        "app.peer_check_disabled",
        detail="SUNCORE_ALLOW_ANY_PEER is set: every peer can reach the API and the UI",
        supervised=under_supervisor(),
    )
    return True


async def _amain(settings: Settings) -> int:
    log.info(
        "app.starting",
        version=__version__,
        demo=settings.demo_mode,
        port=settings.port,
        supervised=under_supervisor(),
    )
    if settings.demo_mode and settings.demo_mqtt:
        log.warning("app.demo_mqtt", note="CI only: the demo builds the MQTT entity service")
    warn_if_peer_check_disabled(settings)
    runtime = await build_runtime(settings)
    clean = await serve(runtime)
    log.info("app.stopped")
    # A server that ends without a stop signal is a failure: a non-zero code
    # lets the s6 finish script halt the container instead of restarting it.
    return 0 if clean else 1


def run(argv: list[str] | None = None) -> int:  # noqa: ARG001
    """Entry point of the long-running process; returns the exit code."""
    token = os.environ.get(ENV_SUPERVISOR_TOKEN, "").strip()
    if token:
        register_secret(token)
    try:
        settings = load_settings()
    except ValueError as exc:
        configure_logging("info")
        log.error("app.settings_invalid", error=str(exc))
        return 2
    configure_logging(settings.log_level)
    try:
        return asyncio.run(_amain(settings))
    except Exception:
        log.exception("app.crashed")
        return 1
