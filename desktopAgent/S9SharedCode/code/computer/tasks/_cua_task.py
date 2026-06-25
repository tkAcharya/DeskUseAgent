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
import os
import time
from pathlib import Path
from typing import Optional

from computer.cua import call
from computer.skill import ComputerSkill
from schemas import NodeSpec


def _load_env_file() -> None:
    """Load `code/.env` into os.environ so the cua config (S9_CUA_MODEL,
    GOOGLE_API_KEY, CUA_* — inherited by the cua subprocess) applies when a task
    is run directly, exactly as flow.py does for the agent path. A real
    shell-exported var always wins (setdefault). Tiny inline parser, no
    python-dotenv dependency."""
    # _cua_task.py is code/computer/tasks/_cua_task.py → parents[2] is code/.
    path = Path(__file__).resolve().parents[2] / ".env"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, val)


async def _go(app: str, goal: str, metadata: Optional[dict], *, replay: bool,
              model: Optional[str]) -> int:
    session_id = f"{app.strip().lower().replace(' ', '-') or 'cua'}-{int(time.time())}"
    output_dir = f"state/recordings/run-{session_id}"

    call("start_recording", {"output_dir": output_dir})
    result = None
    rec: dict = {}
    try:
        sk = ComputerSkill(cua_mode=True, session=session_id, cua_model=model)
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
        replay: bool = True, model: Optional[str] = None) -> int:
    """Drive `goal` for `app` through the cua layer, record it, then replay.
    Returns a process exit code (0 on success).

    `model` selects the cua-agent model/loop; when omitted it falls back to
    `S9_CUA_MODEL` (env), then to the cua layer's own DEFAULT_MODEL. This lets a
    run pick a computer-use loop that matches the available credential (e.g.
    `gemini-2.5-computer-use-preview-*` for the Gemini CU loop)."""
    _load_env_file()
    model = model or os.environ.get("S9_CUA_MODEL") or None
    return asyncio.run(_go(app, goal, metadata, replay=replay, model=model))
