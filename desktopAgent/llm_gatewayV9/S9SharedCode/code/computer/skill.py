"""Session 9: the Computer skill — cascade wrapper around the desktop drivers.

The desktop analogue of browser/skill.py. The wrapper translates the
orchestrator's NodeSpec contract into the typed ComputerOutput / AgentResult
contract, and owns the layer cascade:

    Layer 2a — HotkeyDriver         (deterministic keystrokes, no LLM)
    Layer C  — Electron/CDP         (browser.driver.* over a Playwright CDP page)
    Layer 2b — AXDriver             (pywinauto UIA legend → V9 /v1/chat)
    Layer 3  — vision set-of-marks  (browser.driver.SetOfMarksDriver, screenshot)

Layer selection (first match wins, unless metadata.layer pins one):
  - hotkey   : app is Calculator and the goal contains arithmetic
  - electron : app is an Electron app (code/cursor/slack/notion/discord) or
               metadata.electron_port is set
  - ax       : a native Win32/WPF app (Notepad, Explorer, …)
  - vision   : explicit fallback

Escalation: if the selected layer errors (CDP disconnect, UIA access denied) the
skill escalates to the next applicable layer before giving up, exactly as the
plan specifies. A clean "goal not achieved within the step cap" is *not* a layer
error — it returns error_code="goal_failed" without escalating, because the
cheaper layer already had full perception of the app.

One app per skill invocation. Multi-app workflows (Task F: Calculator → Notepad)
are wired by the Planner as a DAG; the dispatcher threads the upstream node's
result_text in through metadata.upstream_text. This skill never switches apps
mid-run.

Electron and vision layers import Playwright / Pillow lazily, so Tasks A
(hotkey) and F (hotkey + ax) run with only pyautogui + pywinauto installed.
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Optional

from schemas import AgentResult, ComputerOutput, NodeSpec

from .driver import (
    AppNotFound,
    AXDriver,
    DriverConfig,
    DriverResult,
    HotkeyDriver,
    launch_and_focus,
    parse_expression,
)

# Friendly names that are Electron apps — their UI is a web DOM, so we drive
# them with the browser layers over CDP rather than UIA.
_ELECTRON_APPS = {"code", "cursor", "slack", "notion-desktop", "discord"}

# Layer ordering used when escalating off an errored layer. `cua` (trycua) sits
# last: it is opt-in (pinned via metadata.layer="cua" or ComputerSkill(cua_mode=
# True)) and does not escalate into or out of the hand-rolled layers.
_ESCALATION = ["hotkey", "electron", "ax", "vision", "cua"]


class ComputerSkill:
    NAME = "computer"

    def __init__(self, *, gateway_url: str = "http://localhost:8109",
                 agent_tag: str = "computer",
                 ax_provider_pin: Optional[str] = None,
                 vision_provider_pin: Optional[str] = None,
                 artifacts_root: Optional[str] = None,
                 max_steps_ax: int = 12,
                 max_steps_vision: int = 12,
                 default_electron_port: int = 9222,
                 session: Optional[str] = None,
                 cua_mode: bool = False,
                 cua_model: Optional[str] = None,
                 record_root: Optional[str] = None):
        self.gateway_url = gateway_url
        self.agent_tag = agent_tag
        self.ax_provider_pin = ax_provider_pin
        self.vision_provider_pin = vision_provider_pin
        self.artifacts_root = Path(artifacts_root) if artifacts_root else None
        self.max_steps_ax = max_steps_ax
        self.max_steps_vision = max_steps_vision
        self.default_electron_port = default_electron_port
        self.session = session
        # trycua `cua` backend: when cua_mode is on, every run is driven by the
        # cua layer and recorded to a trajectory dir (the submission evidence).
        self.cua_mode = cua_mode
        self.cua_model = cua_model
        self.record_root = record_root
        self._last_trajectory_dir: Optional[str] = None

    # ── public entry point ─────────────────────────────────────────────────
    async def run(self, node: NodeSpec) -> AgentResult:
        app = (node.metadata.get("app") or (node.inputs[0] if node.inputs else "")).strip()
        goal = node.metadata.get("goal") or ""
        layer_override = node.metadata.get("layer")
        upstream_text = node.metadata.get("upstream_text")
        electron_port = int(node.metadata.get("electron_port") or self.default_electron_port)
        is_electron = self._is_electron(app, node.metadata)

        order = self._layer_order(app, goal, layer_override, node.metadata)
        # The layer that ran (or, on the validation paths, that would have run
        # first). Surfaced as ComputerOutput.layer_used on every error path so a
        # failed run never mislabels itself as a layer it never reached.
        first_layer = order[0] if order else "ax"

        if not app:
            return self._pack_error("", goal, "app_not_found",
                                    "no app given (metadata.app or inputs[0])",
                                    layer=first_layer)
        if not goal:
            return self._pack_error(app, "", "goal_failed",
                                    "no goal given (metadata.goal)", layer=first_layer)

        t0 = time.time()
        last_err = ""
        last_layer = first_layer
        for layer in order:
            last_layer = layer
            try:
                if layer == "hotkey":
                    res = self._run_hotkey(app, goal)
                elif layer == "ax":
                    res = await self._run_ax(app, goal, upstream_text)
                elif layer == "electron":
                    res = await self._run_electron(app, goal, electron_port)
                elif layer == "vision":
                    res = await self._run_vision(app, goal, electron_port=electron_port,
                                                 is_electron=is_electron)
                elif layer == "cua":
                    res = self._run_cua(app, goal, upstream_text)
                else:
                    continue
            except AppNotFound as e:
                return self._pack_error(app, goal, "app_not_found", str(e),
                                        layer=layer, elapsed=time.time() - t0)
            except _LayerError as e:
                # A layer-level failure (CDP/UIA/import) — record and escalate.
                last_err = str(e)
                continue

            if res.success:
                return self._pack(app, goal, layer, res, elapsed=time.time() - t0)
            if getattr(res, "layer_error", False):
                # The layer could not perceive/drive the app at all (e.g. the
                # hotkey recipe could not read the result, or there is no recipe
                # for the app). Treat it like a thrown _LayerError and escalate.
                last_err = res.note
                continue
            # Clean goal-miss: the layer perceived the app fully and still
            # failed (e.g. the AX step cap). Do not escalate — report goal_failed.
            return self._pack_error(app, goal, "goal_failed",
                                    res.note or "goal not achieved",
                                    layer=layer, res=res, elapsed=time.time() - t0)

        return self._pack_error(app, goal, "layer_error",
                                f"all layers errored; last: {last_err or 'none ran'}",
                                layer=last_layer, elapsed=time.time() - t0)

    # ── layer selection ─────────────────────────────────────────────────────
    @staticmethod
    def _is_electron(app: str, metadata: dict) -> bool:
        """An Electron app (web-DOM UI we drive over CDP) by friendly name, or
        any app the caller explicitly handed a remote-debugging port for."""
        return (app.strip().lower() in _ELECTRON_APPS
                or bool(metadata.get("electron_port")))

    def _layer_order(self, app: str, goal: str, override: Optional[str],
                     metadata: dict) -> list[str]:
        if override in _ESCALATION:
            # Pinned layer first, then the natural escalation tail after it.
            # (override="cua" sits last in _ESCALATION, so its tail is empty.)
            tail = _ESCALATION[_ESCALATION.index(override) + 1:]
            return [override] + tail
        if self.cua_mode:
            # cua drives the whole run; no fallback into the hand-rolled layers.
            return ["cua"]
        key = app.strip().lower()
        if key in ("calculator", "calc") and parse_expression(goal):
            return ["hotkey", "ax", "vision"]
        if self._is_electron(app, metadata):
            return ["electron", "vision"]
        # Native app default: AX first, vision as the safety net.
        return ["ax", "vision"]

    # ── per-layer runs ──────────────────────────────────────────────────────
    def _run_hotkey(self, app: str, goal: str) -> DriverResult:
        cfg = DriverConfig(goal=goal, app=app)
        return HotkeyDriver(app, cfg).run()

    async def _run_ax(self, app: str, goal: str,
                      upstream_text: Optional[str]) -> DriverResult:
        try:
            win = launch_and_focus(app)
        except AppNotFound:
            raise
        except Exception as e:  # noqa: BLE001 — UIA backend init can fail
            raise _LayerError(f"ax: UIA unavailable: {e}") from e

        from browser.client import V9Client  # reuse the browser's gateway client
        client = V9Client(base_url=self.gateway_url, agent=self.agent_tag,
                          session=self.session)
        cfg = DriverConfig(goal=goal, app=app, max_steps=self.max_steps_ax,
                           upstream_text=upstream_text,
                           provider=self.ax_provider_pin,
                           artifacts_dir=self._artifacts_subdir("ax"))
        try:
            return await AXDriver(win, client, cfg).run()
        except Exception as e:  # noqa: BLE001 — gateway/UIA error → escalate
            raise _LayerError(f"ax: {type(e).__name__}: {e}") from e

    async def _run_electron(self, app: str, goal: str, port: int) -> DriverResult:
        """Layer C. Attach to an Electron app's CDP endpoint and drive its DOM
        with the browser a11y driver. The app must already be running with
        --remote-debugging-port=<port>."""
        from browser.driver import A11yDriver
        return await self._run_cdp(A11yDriver, goal, port, "electron",
                                   max_steps=self.max_steps_ax,
                                   provider=self.ax_provider_pin)

    async def _run_vision(self, app: str, goal: str, *, electron_port: int,
                          is_electron: bool) -> DriverResult:
        """Layer 3 vision set-of-marks fallback. An Electron window is a Chromium
        renderer, so we delegate to the browser SoM driver over the same CDP
        endpoint the electron layer used. A native Win32/WPF window would need a
        screen-capture path (pyautogui.screenshot + highlight) that is out of
        scope this session."""
        if is_electron:
            from browser.driver import SetOfMarksDriver
            return await self._run_cdp(SetOfMarksDriver, goal, electron_port,
                                       "vision", max_steps=self.max_steps_vision,
                                       provider=self.vision_provider_pin)
        try:
            from PIL import Image  # noqa: F401 — probe the vision dep
        except Exception as e:  # noqa: BLE001
            raise _LayerError(f"vision: Pillow unavailable: {e}") from e
        raise _LayerError("vision: native-window SoM not yet implemented")

    async def _run_cdp(self, driver_cls, goal: str, port: int, layer_name: str,
                       *, max_steps: int, provider: Optional[str]) -> DriverResult:
        """Shared Electron/CDP path for the electron (A11yDriver) and vision
        (SetOfMarksDriver) layers: attach to the CDP endpoint, run the browser
        driver against the renderer DOM, and adapt its result — including the
        per-turn step trace — into a computer DriverResult. A CDP
        connect/disconnect (or a missing Playwright) is a _LayerError so the
        cascade escalates rather than reporting a clean goal-miss."""
        try:
            from playwright.async_api import async_playwright
        except Exception as e:  # noqa: BLE001 — playwright not installed
            raise _LayerError(f"{layer_name}: playwright unavailable: {e}") from e

        from browser.client import V9Client
        from browser.driver import DriverConfig as BrowserCfg

        client = V9Client(base_url=self.gateway_url, agent=self.agent_tag,
                          session=self.session)
        try:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(f"http://localhost:{port}")
                ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                cfg = BrowserCfg(goal=goal, max_steps=max_steps, provider=provider,
                                 artifacts_dir=self._artifacts_subdir(layer_name))
                drv = driver_cls(page, client, cfg)
                res = await drv.run()
                steps = list(drv.steps)   # preserve the per-turn audit trail
                await browser.close()
                return DriverResult(res.success, res.note,
                                    result_text=res.note or None, steps=steps)
        except _LayerError:
            raise
        except Exception as e:  # noqa: BLE001 — CDP connect/disconnect → escalate
            raise _LayerError(f"{layer_name}: CDP attach failed on :{port}: {e}") from e

    def _run_cua(self, app: str, goal: str,
                 upstream_text: Optional[str]) -> "DriverResult":
        """Layer `cua`. Drive the goal through trycua's cua-agent (subprocess),
        recording into the active recording dir (set by cua.start_recording) or a
        per-run default. cua failures come back as layer_error DriverResults."""
        from . import cua as cua_api
        from .cua_driver import DEFAULT_MODEL, CuaComputerDriver

        tdir = cua_api.active_recording_dir() or self._default_trajectory_dir(app)
        self._last_trajectory_dir = tdir
        cfg = DriverConfig(goal=goal, app=app, upstream_text=upstream_text)
        return CuaComputerDriver(app, cfg, trajectory_dir=tdir,
                                 model=self.cua_model or DEFAULT_MODEL).run()

    def _default_trajectory_dir(self, app: str) -> str:
        """Where a cua run records when no explicit recording is active. Ties to
        the session (mirrors persistence's state/sessions/<sid>/ layout) so the
        trajectory lives next to the rest of the run's evidence."""
        name = f"{(app or 'cua').strip().lower()}-{int(time.time())}"
        if self.session:
            base = os.path.join("state", "sessions", self.session, "trajectory")
        else:
            base = self.record_root or os.path.join("state", "recordings")
        path = os.path.join(base, name)
        os.makedirs(path, exist_ok=True)
        return path

    # ── helpers ──────────────────────────────────────────────────────────────
    def _artifacts_subdir(self, layer: str) -> Optional[str]:
        if not self.artifacts_root:
            return None
        sub = self.artifacts_root / f"computer_{int(time.time())}" / layer
        sub.mkdir(parents=True, exist_ok=True)
        return str(sub)

    # ── packers ────────────────────────────────────────────────────────────
    def _pack(self, app, goal, layer, res: DriverResult, *, elapsed) -> AgentResult:
        out = ComputerOutput(
            app=app, goal=goal, layer_used=layer,
            turns=len(res.steps), result_text=res.result_text,
            steps=[{"actions": s.actions, "outcome": s.outcome} for s in res.steps],
            trajectory_dir=self._last_trajectory_dir if layer == "cua" else None,
        )
        return AgentResult(
            success=True, agent_name=self.NAME,
            output=out.model_dump(), elapsed_s=elapsed,
        )

    def _pack_error(self, app, goal, code, msg, *, layer="hotkey",
                    res: Optional[DriverResult] = None, elapsed=0.0) -> AgentResult:
        steps = ([{"actions": s.actions, "outcome": s.outcome} for s in res.steps]
                 if res else [])
        out = ComputerOutput(
            app=app or "", goal=goal, layer_used=layer if layer in
            ("hotkey", "ax", "electron", "vision", "cua") else "hotkey",
            turns=len(res.steps) if res else 0,
            result_text=res.result_text if res else None, steps=steps,
            trajectory_dir=self._last_trajectory_dir if layer == "cua" else None,
        )
        return AgentResult(
            success=False, agent_name=self.NAME,
            output=out.model_dump(), error=msg, error_code=code,
            elapsed_s=elapsed,
        )


class _LayerError(RuntimeError):
    """Internal: a layer errored (vs. cleanly missing the goal) and the cascade
    should escalate to the next layer."""
