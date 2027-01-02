"""Builds a controller wired to a simulated scenario and fast-forwards its history."""

from __future__ import annotations

from typing import Optional

from core.rc.controller import RcController
from core.rc.conns import SimClosingSource, SimConnSource
from core.rc.db import Database
from core.rc.settings import SettingsStore
from core.rc.sim import (SIM_GATEWAY, SIM_OWNERS, SIM_RDNS, SIM_ROWS, SIM_TARGET, Scenario, SimClock, SimProber, sim_resolve,
                         sim_route, sim_world_route)


def build_sim_controller(scenario: Scenario, settings: SettingsStore, db: Database, version: str,
                         start_epoch: Optional[float] = None, **kwargs) -> RcController:
    import time
    now = start_epoch if start_epoch is not None else time.time()
    clock = SimClock(now - scenario.history_s)
    prober = SimProber(scenario, clock, origin=now)
    settings.value.target = SIM_TARGET
    ctl = RcController(settings, db, prober, version, clock=clock.time, resolve_fn=sim_resolve,
                       route_fn=sim_world_route if scenario.world else sim_route, simulate=True,
                       facts=(SIM_OWNERS, SIM_RDNS) if scenario.world else None, **kwargs)
    closing = scenario.name == "app-closes"
    if scenario.world:
        for host, name, origin, traced, program, ports in SIM_ROWS:
            if closing and program:
                continue
            ctl.paths.add(host, name, origin, traced=traced or bool(program and scenario.name != "game-loss"),
                          program=program, ports=ports)
    ctl.programs.source = SimClosingSource(clock.time, now) if closing else SimConnSource(clock.time)
    if closing:
        for p in (SimClosingSource.CHAT, SimClosingSource.GAME):
            ctl.programs.watch(p, [])
    ctl._dns_servers = ["9.9.9.9"] if scenario.world else [SIM_GATEWAY]
    ctl.sim_clock = clock
    # Fast-forward: one engine cycle per simulated second, no sleeping.
    on_update, ctl.on_update = ctl.on_update, None
    ctl.store.recover_interrupted()
    for i in range(scenario.history_s):
        if closing and i % 2 == 0:
            ctl.programs.run_once()
        ctl.paths.run_once()
        ctl.engine.run_once()
        clock.advance(1.0)
    ctl.on_update = on_update
    clock.go_live()
    return ctl
