"""The `cua-driver` recording/replay API the assignment describes.

The brief calls for a driver that exposes `start_recording`, `stop_recording`
and `replay_trajectory`, invoked through a `call(tool, args)` dispatcher:

    from computer.cua import call
    call("start_recording", {"output_dir": f"state/recordings/run-{session_id}"})
    try:
        run_agent(goal)                       # any cua-backed run
    finally:
        call("stop_recording", {})
    call("replay_trajectory", {"trajectory_dir": f"state/recordings/run-{session_id}"})

trycua's `cua` records automatically into a `ComputerAgent(trajectory_dir=...)`
rather than via a start/stop API, so this module is a thin shim over that:

  * `start_recording` sets the process-wide *active trajectory directory* the
    next cua-backed run writes into (CuaComputerDriver / ComputerSkill read it
    via `active_recording_dir()` when no explicit dir is passed);
  * `stop_recording` finalises and returns that directory;
  * `replay_trajectory` deterministically re-issues the recorded actions
    (delegating to `cua_driver.replay`); cua's own Trajectory Viewer remains the
    primary *visual* replay path.

`call()` is the single chokepoint — the meta tools (`start`/`stop`/`replay`) are
control operations and are not themselves recorded.
"""
from __future__ import annotations

import os
from typing import Any, Optional

# Process-wide recording state. One active trajectory dir at a time, which is
# all a single agent run needs (the assignment records one run per submission).
_state: dict[str, Optional[str]] = {"active_dir": None}


# ── recording control ────────────────────────────────────────────────────────
def start_recording(args: dict) -> dict:
    output_dir = (args or {}).get("output_dir")
    if not output_dir:
        raise ValueError("start_recording requires {'output_dir': ...}")
    os.makedirs(output_dir, exist_ok=True)
    _state["active_dir"] = output_dir
    return {"recording": True, "output_dir": output_dir}


def stop_recording(args: Optional[dict] = None) -> dict:
    output_dir = _state["active_dir"]
    _state["active_dir"] = None
    return {"recording": False, "output_dir": output_dir}


def replay_trajectory(args: dict) -> dict:
    trajectory_dir = (args or {}).get("trajectory_dir")
    if not trajectory_dir:
        raise ValueError("replay_trajectory requires {'trajectory_dir': ...}")
    from . import cua_driver  # lazy: keeps importing this module cua-free
    return cua_driver.replay(trajectory_dir)


# ── helpers for the driver / skill ───────────────────────────────────────────
def active_recording_dir() -> Optional[str]:
    """The trajectory dir a recording is currently writing into, or None."""
    return _state["active_dir"]


def is_recording() -> bool:
    return _state["active_dir"] is not None


# ── the call() dispatcher (the API surface from the brief) ───────────────────
_TOOLS = {
    "start_recording": start_recording,
    "stop_recording": stop_recording,
    "replay_trajectory": replay_trajectory,
}


def call(tool: str, args: Optional[dict] = None) -> Any:
    """Dispatch a cua-driver control tool by name, exactly as the brief uses it:
    `call("start_recording", {...})`, `call("stop_recording", {})`,
    `call("replay_trajectory", {...})`."""
    fn = _TOOLS.get(tool)
    if fn is None:
        raise KeyError(f"unknown cua tool: {tool!r} (have: {', '.join(_TOOLS)})")
    return fn(args or {})
