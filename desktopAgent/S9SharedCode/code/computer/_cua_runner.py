"""Standalone subprocess seam for the trycua `cua` backend.

This is the ONLY file that imports `cua` (`cua-computer` → `computer`,
`cua-agent` → `agent`). It is deliberately *not* imported by the rest of the
package — `computer/cua_driver.py` launches it as a subprocess:

    python  <abs path>/computer/_cua_runner.py  run    --goal ... --trajectory-dir ...
    python  <abs path>/computer/_cua_runner.py  replay --trajectory-dir ...

Why a subprocess instead of an in-process import?

  1. Name collision. cua-computer's top-level import is literally `computer`
     (`from computer import Computer`) and cua-agent's is `agent`
     (`from agent import ComputerAgent`). Our own package is *also* named
     `computer`, so an in-process `import computer` resolves to us and shadows
     cua. Running as a standalone script makes `sys.path[0]` the script's own
     directory; we strip our package/code dirs from `sys.path` below so the
     cua packages from site-packages win.
  2. Event-loop isolation. The AX layer already runs inside our asyncio loop;
     cua drives its own `asyncio.run`. A subprocess keeps the two loops apart.
  3. Heavy/optional dependency. Nothing in our package imports cua at module
     load, so the import smoke test still runs without cua installed.

The runner speaks plain JSON (written to `--out`) so the parent never has to
import any cua type. Every cua-specific call is funnelled through the small
helpers at the bottom; their exact method names / trajectory layout depend on
the installed cua version and are resolved defensively at runtime (see the
NOTEs). cua's own Trajectory Viewer remains the primary *visual* replay path;
`replay` here is the deterministic re-execution used as a regression check.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys


# ── isolate from our own `computer` package ──────────────────────────────────
# sys.path[0] is this file's dir (.../code/computer); its parent is .../code.
# Drop both (and cwd/'') so `import computer` / `import agent` resolve to the
# installed cua distributions in site-packages, not to our sibling modules.
def _detach_local_package() -> None:
    here = os.path.dirname(os.path.abspath(__file__))      # .../code/computer
    code = os.path.dirname(here)                           # .../code
    drop = {here, code, "", os.getcwd()}
    sys.path[:] = [p for p in sys.path
                   if os.path.abspath(p) not in {os.path.abspath(d) for d in drop}]


_detach_local_package()

DEFAULT_MODEL = "anthropic/claude-opus-4-8"


# ── Computer construction (environment-specific) ─────────────────────────────
def _build_computer():
    """Construct a cua `Computer`.

    The connection target (local Windows host vs Windows Sandbox vs cua cloud)
    is environment-specific, so the kwargs come from the environment rather than
    being hardcoded:

      CUA_COMPUTER_KWARGS  — JSON object of raw kwargs (highest precedence)
      CUA_OS_TYPE          — default "windows"
      CUA_PROVIDER_TYPE    — e.g. "windows_sandbox", "cloud", "host"
      CUA_CONTAINER_NAME   — container/VM name (cloud/sandbox)
      CUA_API_KEY          — cua cloud api key (cloud provider only)

    Confirm the exact provider/kwargs for your setup against the installed cua
    version (see computer/README.md → CUA recording & replay).
    """
    print("importing cua Computer...", flush=True)
    from computer import Computer  # cua-computer

    kwargs: dict = {}
    raw = os.environ.get("CUA_COMPUTER_KWARGS")
    if raw:
        kwargs.update(json.loads(raw))
    kwargs.setdefault("os_type", os.environ.get("CUA_OS_TYPE", "windows"))
    if "provider_type" not in kwargs and os.environ.get("CUA_PROVIDER_TYPE"):
        kwargs["provider_type"] = os.environ["CUA_PROVIDER_TYPE"]
    if "name" not in kwargs and os.environ.get("CUA_CONTAINER_NAME"):
        kwargs["name"] = os.environ["CUA_CONTAINER_NAME"]
    if "api_key" not in kwargs and os.environ.get("CUA_API_KEY"):
        kwargs["api_key"] = os.environ["CUA_API_KEY"]
    print(f"building Computer({kwargs})", flush=True)
    return Computer(**kwargs)


async def _with_computer(computer, body):
    """Run `body(computer)` with the Computer connected, tolerating both the
    async-context-manager API (`async with computer:`) and the explicit
    run/stop API across cua versions."""
    print(f"connecting computer (api={type(computer).__name__})...", flush=True)
    if hasattr(computer, "__aenter__"):
        async with computer:
            print("computer connected (context manager)", flush=True)
            return await body(computer)
    if hasattr(computer, "run"):
        await computer.run()
    print("computer connected (run/stop api)", flush=True)
    try:
        return await body(computer)
    finally:
        print("disconnecting computer...", flush=True)
        for closer in ("stop", "disconnect", "close"):
            fn = getattr(computer, closer, None)
            if fn:
                try:
                    await fn()
                except Exception:  # noqa: BLE001 — best-effort teardown
                    pass
                break


# ── run mode: drive the goal via ComputerAgent (records to trajectory_dir) ───
async def _run(goal: str, trajectory_dir: str, model: str, max_images: int) -> dict:
    print(f"importing cua ComputerAgent...", flush=True)
    from cua_agent import ComputerAgent  # cua-agent

    steps: list[dict] = []
    texts: list[str] = []
    provider = model.split("/", 1)[0] if "/" in model else ""
    print(f"goal={goal!r}  model={model}  trajectory={trajectory_dir}", flush=True)

    async def body(computer):
        print("building ComputerAgent...", flush=True)
        agent = ComputerAgent(
            model=model,
            tools=[computer],
            trajectory_dir=trajectory_dir,
            only_n_most_recent_images=max_images,
        )
        print("agent loop starting...", flush=True)
        turn = 0
        async for result in agent.run(goal):
            turn += 1
            print(f"turn {turn} complete", flush=True)
            steps.append(_adapt_result(result, turn, provider, model))
            txt = _extract_text(result)
            if txt:
                texts.append(txt)
                print(f"  text: {txt[:120]!r}", flush=True)

    await _with_computer(_build_computer(), body)
    note = texts[-1] if texts else "cua run complete"
    return {
        "success": True,
        "note": note,
        "result_text": note or None,
        "steps": steps,
        "model": model,
        "provider": provider,
        "trajectory_dir": trajectory_dir,
    }


# ── replay mode: deterministically re-issue the recorded actions ─────────────
async def _replay(trajectory_dir: str) -> dict:
    actions = _load_recorded_actions(trajectory_dir)
    replayed = 0

    async def body(computer):
        nonlocal replayed
        iface = getattr(computer, "interface", computer)
        for action in actions:
            await _dispatch_replay(iface, action)
            replayed += 1

    await _with_computer(_build_computer(), body)
    return {
        "success": True,
        "note": f"replayed {replayed} recorded action(s)",
        "replayed": replayed,
        "trajectory_dir": trajectory_dir,
    }


# ── result/trajectory adaptation (defensive; cua-version dependent) ──────────
def _get(obj, key, default=None):
    """Read `key` from a dict or an attribute off an object."""
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _adapt_result(result, turn: int, provider: str, model: str) -> dict:
    """Map one cua agent step (OpenAI-responses-style output) onto the fields
    the parent records as a StepRecord."""
    output = _get(result, "output", []) or []
    thinking_bits: list[str] = []
    actions: list[dict] = []
    for item in output:
        itype = str(_get(item, "type", "") or "")
        if "reasoning" in itype:
            for s in _get(item, "summary", []) or []:
                t = _get(s, "text")
                if t:
                    thinking_bits.append(str(t))
        elif "computer_call" in itype or _get(item, "action") is not None:
            act = _get(item, "action", item)
            actions.append(act if isinstance(act, dict) else {"raw": str(act)})
    usage = _get(result, "usage", {}) or {}
    return {
        "turn": turn,
        "thinking": " ".join(thinking_bits),
        "actions": actions,
        "outcome": "ok" if actions else "message",
        "provider": provider,
        "model": model,
        "tokens_in": int(_get(usage, "input_tokens", 0) or 0),
        "tokens_out": int(_get(usage, "output_tokens", 0) or 0),
    }


def _extract_text(result) -> str:
    """Pull assistant-visible text out of a cua agent step."""
    for item in _get(result, "output", []) or []:
        if str(_get(item, "type", "")) == "message":
            for c in _get(item, "content", []) or []:
                t = _get(c, "text")
                if t:
                    return str(t)
    return ""


def _load_recorded_actions(trajectory_dir: str) -> list[dict]:
    """Best-effort scan of a cua trajectory directory for the recorded computer
    actions, in turn order.

    NOTE: the on-disk trajectory schema is cua-version dependent. We walk the
    directory in sorted (turn) order and pull every `action` object found in any
    JSON file. Validate against your installed cua version, or rely on cua's
    Trajectory Viewer for visual replay (see README)."""
    actions: list[dict] = []
    for root, _dirs, files in os.walk(trajectory_dir):
        for name in sorted(files):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(root, name), encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:  # noqa: BLE001 — skip unreadable / non-JSON
                continue
            actions.extend(_actions_in(data))
    return actions


def _actions_in(data) -> list[dict]:
    found: list[dict] = []

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("action"), dict):
                found.append(node["action"])
            elif "type" in node and any(
                k in node for k in ("x", "y", "text", "keys", "button")
            ):
                found.append(node)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(data)
    return found


async def _dispatch_replay(iface, action: dict) -> None:
    """Re-issue one recorded action through the cua Computer interface.

    Method names are resolved defensively (`left_click`/`click`, `type_text`/
    `type`, …) to tolerate cua API variants. Unknown actions are skipped rather
    than aborting the replay."""
    atype = str(action.get("type", "")).lower()
    x, y = action.get("x"), action.get("y")

    async def call(names, *args):
        for n in names:
            fn = getattr(iface, n, None)
            if fn:
                res = fn(*args)
                if asyncio.iscoroutine(res):
                    await res
                return True
        return False

    if atype in ("click", "left_click", "mouse_down", "mouse_up") and x is not None:
        await call(("left_click", "click"), x, y)
    elif atype in ("double_click", "doubleclick") and x is not None:
        await call(("double_click", "double_click_cursor"), x, y)
    elif atype == "right_click" and x is not None:
        await call(("right_click",), x, y)
    elif atype in ("move", "mouse_move", "move_cursor") and x is not None:
        await call(("move_cursor", "mouse_move", "move"), x, y)
    elif atype in ("type", "type_text") and action.get("text") is not None:
        await call(("type_text", "type"), action["text"])
    elif atype in ("keypress", "key", "press_key", "hotkey"):
        keys = action.get("keys") or ([action["key"]] if action.get("key") else [])
        if keys:
            if not await call(("hotkey",), *keys):
                await call(("press_key", "keypress", "press"), keys[0])
    elif atype == "scroll":
        await call(("scroll",), x or 0, y or 0,
                   action.get("scroll_x", 0), action.get("scroll_y", 0))
    elif atype == "wait":
        await asyncio.sleep(float(action.get("seconds", action.get("ms", 500)) or 0) / 1000
                            if "ms" in action else float(action.get("seconds", 0.5)))
    # else: unknown action type → skip


# ── CLI ──────────────────────────────────────────────────────────────────────
def main() -> int:
    ap = argparse.ArgumentParser(description="cua subprocess runner")
    sub = ap.add_subparsers(dest="mode", required=True)

    r = sub.add_parser("run")
    r.add_argument("--goal", required=True)
    r.add_argument("--trajectory-dir", required=True)
    r.add_argument("--model", default=DEFAULT_MODEL)
    r.add_argument("--max-images", type=int, default=3)
    r.add_argument("--out", required=True)

    p = sub.add_parser("replay")
    p.add_argument("--trajectory-dir", required=True)
    p.add_argument("--out", required=True)

    args = ap.parse_args()
    print(f"cua runner started: mode={args.mode}", flush=True)
    try:
        if args.mode == "run":
            os.makedirs(args.trajectory_dir, exist_ok=True)
            result = asyncio.run(_run(args.goal, args.trajectory_dir,
                                      args.model, args.max_images))
        else:
            result = asyncio.run(_replay(args.trajectory_dir))
    except Exception as e:  # noqa: BLE001 — surface as a structured failure
        result = {"success": False, "note": f"{type(e).__name__}: {e}",
                  "error": str(e)}

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
