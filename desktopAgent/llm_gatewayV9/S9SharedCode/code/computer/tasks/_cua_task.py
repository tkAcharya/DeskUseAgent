"""Shared record → run → replay driver for the cua task entry points.

Implements the assignment's exact sequence once, so `cua_calculator`,
`cua_notepad` and `cua_vscode` stay one-liners:

    call("start_recording", {"output_dir": f"state/recordings/run-{session_id}"})
    try:
        <drive the goal through the cua layer>
    finally:
        call("stop_recording", {})
    call("replay_trajectory", {"trajectory_dir": ...})

The Computer skill runs in `cua_mode=True`, so the goal is driven by trycua's
cua-agent and recorded to the active trajectory directory. The trajectory dir
(printed at the end) plus a screen capture are the submission evidence.
"""
from __future__ import annotations

import asyncio
import time
from typing import Optional

from computer.cua import call
from computer.skill import ComputerSkill
from schemas import NodeSpec


async def _go(app: str, goal: str, metadata: Optional[dict], *, replay: bool) -> int:
    session_id = f"{app.strip().lower().replace(' ', '-') or 'cua'}-{int(time.time())}"
    output_dir = f"state/recordings/run-{session_id}"

    call("start_recording", {"output_dir": output_dir})
    result = None
    rec: dict = {}
    try:
        sk = ComputerSkill(cua_mode=True, session=session_id)
        meta = {"app": app, "goal": goal}
        meta.update(metadata or {})
        result = await sk.run(NodeSpec(skill="computer", metadata=meta))
        print("== run ==")
        print(result.model_dump_json(indent=2))
    finally:
        rec = call("stop_recording", {}) or {}

    traj = rec.get("output_dir") or output_dir
    print(f"\n== trajectory recorded: {traj} ==")
    if replay:
        print("== replay (deterministic re-execution) ==")
        print(call("replay_trajectory", {"trajectory_dir": traj}))
    return 0 if (result and result.success) else 1


def run(app: str, goal: str, *, metadata: Optional[dict] = None,
        replay: bool = True) -> int:
    """Drive `goal` for `app` through the cua layer, record it, then replay.
    Returns a process exit code (0 on success)."""
    return asyncio.run(_go(app, goal, metadata, replay=replay))
