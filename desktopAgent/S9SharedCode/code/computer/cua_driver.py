"""Layer `cua` — drive the desktop through trycua's `cua` (cua-computer +
cua-agent), recording every run as a replayable trajectory.

`CuaComputerDriver` is a peer of `HotkeyDriver` / `AXDriver` (computer/driver.py):
same `DriverConfig` in, same `DriverResult` (with `StepRecord`s) out, so the
Computer skill's cascade and the session persistence treat it identically.

All cua-specific code lives in `computer/_cua_runner.py`, which we launch as a
*subprocess* (see that file's docstring for the name-collision / event-loop
reasons). This module never imports cua — so importing it (the package import
smoke test) never requires cua to be installed; only actually *running* a cua
goal does.

The trajectory directory cua writes is the assignment's submission evidence; it
is surfaced on `DriverResult.note` and threaded out through ComputerOutput.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from typing import Optional

from .driver import DriverConfig, DriverResult, StepRecord

DEFAULT_MODEL = "anthropic/claude-opus-4-8"

# Absolute path to the standalone cua runner (sibling file in this package).
_RUNNER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_cua_runner.py")


def _subprocess_env() -> dict:
    """Environment for the runner. We do NOT want our own `code/` dir leaking in
    via PYTHONPATH (it would re-shadow cua's `computer` package), so strip it."""
    env = dict(os.environ)
    here = os.path.dirname(os.path.abspath(__file__))
    code = os.path.dirname(here)
    pp = env.get("PYTHONPATH", "")
    if pp:
        kept = [p for p in pp.split(os.pathsep)
                if os.path.abspath(p) not in (os.path.abspath(here), os.path.abspath(code))]
        if kept:
            env["PYTHONPATH"] = os.pathsep.join(kept)
        else:
            env.pop("PYTHONPATH", None)
    return env


def _invoke(args: list[str], out_path: str, timeout_s: float) -> dict:
    """Run the cua runner subprocess and stream its output to stdout in real
    time so the user can see progress. A non-zero exit or unreadable result
    becomes a structured failure dict (never raises)."""
    import threading

    try:
        proc = subprocess.Popen(
            [sys.executable, _RUNNER, *args, "--out", out_path],
            env=_subprocess_env(),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1,
        )
    except Exception as e:  # noqa: BLE001 — launch failure (python/runner missing)
        return {"success": False, "note": f"cua runner launch failed: {e}"}

    captured: list[str] = []

    def _stream() -> None:
        for line in proc.stdout:
            captured.append(line)
            print(f"[cua] {line}", end="", flush=True)

    t = threading.Thread(target=_stream, daemon=True)
    t.start()
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        t.join(timeout=2)
        return {"success": False, "note": f"cua runner timed out after {timeout_s:.0f}s"}
    t.join(timeout=2)

    if os.path.exists(out_path):
        try:
            with open(out_path, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:  # noqa: BLE001 — fall through to stderr diagnostics
            pass
    tail = "".join(captured).strip().splitlines()[-3:]
    return {"success": False,
            "note": f"cua runner exited {proc.returncode}: {' | '.join(tail) or 'no output'}"}


# ── public subprocess helpers (used by the skill + the call() shim) ──────────
def run_agent(goal: str, trajectory_dir: str, *, model: str = DEFAULT_MODEL,
              max_images: int = 3, timeout_s: float = 600.0) -> dict:
    """Drive `goal` via cua's ComputerAgent, recording to `trajectory_dir`.
    Returns the runner's result dict (success/note/result_text/steps/...)."""
    os.makedirs(trajectory_dir, exist_ok=True)
    out = os.path.join(trajectory_dir, "cua_result.json")
    return _invoke(["run", "--goal", goal, "--trajectory-dir", trajectory_dir,
                    "--model", model, "--max-images", str(max_images)],
                   out, timeout_s)


def replay(trajectory_dir: str, *, timeout_s: float = 600.0) -> dict:
    """Deterministically re-issue the actions recorded under `trajectory_dir`."""
    out = os.path.join(trajectory_dir, "cua_replay_result.json")
    return _invoke(["replay", "--trajectory-dir", trajectory_dir], out, timeout_s)


class CuaComputerDriver:
    """Layer `cua`. Launches the cua runner for one goal and adapts the result
    into a DriverResult. `trajectory_dir` is where cua records the run."""

    LAYER_NAME = "cua"

    def __init__(self, app: str, config: DriverConfig, *, trajectory_dir: str,
                 model: str = DEFAULT_MODEL):
        self.app = app
        self.config = config
        self.trajectory_dir = trajectory_dir
        self.model = model

    def _goal_text(self) -> str:
        """cua is goal-driven and opens the app itself, so fold the app name into
        the instruction. Any threaded upstream value (Task F) is appended."""
        app = (self.app or "").strip()
        goal = self.config.goal
        text = f"On Windows, open the {app} app and {goal}." if app else goal
        if self.config.upstream_text:
            text += f" Use this value from the previous step: {self.config.upstream_text}."
        return text

    def run(self) -> DriverResult:
        t0 = time.time()
        res = run_agent(self._goal_text(), self.trajectory_dir, model=self.model,
                        max_images=3,
                        timeout_s=max(60.0, self.config.launch_timeout_s + 600.0))
        steps = [StepRecord(
            turn=int(s.get("turn", i + 1)),
            thinking=s.get("thinking", ""),
            actions=s.get("actions") or [],
            outcome=s.get("outcome", "ok"),
            provider=s.get("provider", ""), model=s.get("model", self.model),
            tokens_in=int(s.get("tokens_in", 0) or 0),
            tokens_out=int(s.get("tokens_out", 0) or 0),
        ) for i, s in enumerate(res.get("steps") or [])]

        note = res.get("note") or "cua run"
        note = f"{note} (trajectory: {self.trajectory_dir}, {time.time() - t0:.0f}s)"
        if res.get("success"):
            return DriverResult(True, note, result_text=res.get("result_text"),
                                steps=steps)
        # A cua failure (not installed, can't connect, runner error) is a
        # layer-level error so the Computer skill escalates to the next layer.
        return DriverResult(False, note, steps=steps, layer_error=True)
