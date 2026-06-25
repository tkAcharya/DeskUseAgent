"""Computer drivers — the desktop analogue of browser/driver.py.

The Computer skill walks a three-layer cascade. Two of those layers live here:

  Layer 2a — HotkeyDriver : fully-scripted pyautogui key sequences, no LLM.
              Used for arithmetic in Calculator and any goal that reduces to a
              deterministic keystroke sequence. The action plan is computed from
              the goal text, not from a model.

  Layer 2b — AXDriver     : pywinauto UI-Automation control tree → text legend
              → V9 /v1/chat → dispatched click/type/key actions. This mirrors
              browser.driver.A11yDriver structurally: same per-turn loop, same
              action vocabulary, same "legend in, action JSON out" contract.
              The only difference is the enumerator (UIA descendants instead of
              a DOM querySelectorAll pass) and the dispatcher (pywinauto /
              pyautogui instead of Playwright).

The two remaining layers — Electron/CDP (Layer C) and vision set-of-marks
(Layer 3) — are delegated to the *browser* drivers over a Playwright CDP page;
see computer/skill.py. There is no point reimplementing them: an Electron app's
DOM is a web DOM, so browser.driver.A11yDriver / SetOfMarksDriver apply verbatim.

Windows-only. `pyautogui` and `pywinauto` are imported lazily inside the methods
so that importing this module (the import smoke test) does not require a desktop
session — only actually *running* a layer does.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Optional


# ─── action vocabulary (shared with the AX layer) ────────────────────────────
# Deliberately a subset of browser.driver.ACTION_SCHEMA — no scroll/drag, since
# the AX layer addresses controls by id rather than pixels. `key` covers the
# rest (Tab, Enter, Escape, arrow keys, Ctrl+S, …).
ACTION_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["thinking", "actions"],
    "properties": {
        "thinking": {"type": "string", "description": "1–2 sentences of reasoning"},
        "actions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 2,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["type"],
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": ["click", "type", "key", "wait", "done"],
                    },
                    "mark":    {"type": "integer"},
                    "value":   {"type": "string"},
                    "clear":   {"type": "boolean"},
                    "seconds": {"type": "number"},
                    "success": {"type": "boolean"},
                    "note":    {"type": "string"},
                },
            },
        },
    },
}


SYSTEM_PROMPT_AX = (
    "You are a Windows desktop-driving agent. Each turn you receive ONLY a text "
    "legend of a single application's interactive UI controls, formatted as "
    '[id]<ControlType id="AutomationId">name</ControlType>. There is no '
    "screenshot. Make progress toward the user's goal by emitting a short list "
    "of actions. Available actions:\n"
    "  click(mark)               — click the control with that id\n"
    "  type(mark, value, clear?) — focus the control then type `value`; "
    "clear=true first selects-all and deletes existing text\n"
    "  key(value)                — press a key chord like 'enter', 'tab', "
    "'esc', 'ctrl+s'\n"
    "  wait(seconds)             — pause to let the UI settle\n"
    "  done(success, note)       — finish; success=true if the goal is met\n"
    "Choose the control whose name/type best matches the next step. You CANNOT "
    "see the window — rely on the names and control types.\n"
    "\n"
    "CRITICAL RULES:\n"
    "  - Never bundle `done` with other actions in the same turn. After a "
    "click or type, observe the next turn's control list to confirm the state "
    "before declaring done.\n"
    "  - Opening a menu (File, Edit, …) must be the SINGLE action that turn — "
    "the menu items only appear in the next turn's control list.\n"
    "  - At most 2 actions per turn. Most turns should be ONE action.\n"
    "Be terse in `thinking` — one or two sentences."
)


# ─── shared records (mirror browser.driver) ──────────────────────────────────
@dataclass
class StepRecord:
    turn: int
    thinking: str
    actions: list[dict]
    outcome: str
    provider: str = ""
    model: str = ""
    latency_ms: int = 0
    tokens_in: int = 0
    tokens_out: int = 0


@dataclass
class DriverConfig:
    goal: str
    app: str = ""
    max_steps: int = 12
    max_failures: int = 3
    artifacts_dir: Optional[str] = None
    pause_between_steps: float = 0.3
    launch_timeout_s: float = 8.0
    # Text the orchestrator threaded in from an upstream node (Task F: the
    # Calculator result a Notepad node must type). The AX layer prefers this
    # over guessing from the goal.
    upstream_text: Optional[str] = None
    # V9 routing pins (AX layer only).
    provider: Optional[str] = None
    model: Optional[str] = None


@dataclass
class DriverResult:
    success: bool
    note: str
    result_text: Optional[str] = None
    steps: list[StepRecord] = field(default_factory=list)
    # Set when a layer could not perceive/drive the app at all (launch failed,
    # display unreadable, no recipe for the app) — distinct from a clean
    # goal-miss. The cascade escalates to the next layer on layer_error, but
    # reports goal_failed (no escalation) on a clean miss, since a clean miss
    # means the layer had full perception and still could not reach the goal.
    layer_error: bool = False


# ─── app launching / window focus (shared) ───────────────────────────────────
# Friendly names → launch tokens. An .exe path or unknown name is launched
# verbatim.
_APP_LAUNCH = {
    "calculator": "calc.exe",
    "calc":       "calc.exe",
    "notepad":    "notepad.exe",
}

_APP_TITLE_RE = {
    "calculator": r"Calculator",
    "calc":       r"Calculator",
    "notepad":    r".*Notepad",
}


class AppNotFound(RuntimeError):
    """The target app could not be launched or its window never appeared."""


def launch_and_focus(app: str, *, timeout_s: float = 8.0):
    """Launch `app` (friendly name or .exe path) and return its focused
    pywinauto UIA window wrapper. Raises AppNotFound on failure.

    Calculator/Notepad on Win11 are UWP/relaunch-style processes, so we cannot
    track them via the Popen handle — we poll the UIA desktop for a matching
    top-level window instead, which is the robust approach for both classic and
    packaged apps.
    """
    import subprocess

    from pywinauto import Desktop

    key = app.strip().lower()
    launch = _APP_LAUNCH.get(key, app)
    title_re = _APP_TITLE_RE.get(key, re.escape(app.rsplit(".", 1)[0]))

    desktop = Desktop(backend="uia")

    def _find():
        try:
            win = desktop.window(title_re=title_re, top_level_only=True)
            if win.exists(timeout=0.2):
                return win
        except Exception:  # noqa: BLE001 — UIA raises a zoo of element errors
            return None
        return None

    # Reuse an already-open window if one matches; otherwise launch.
    win = _find()
    if win is None:
        try:
            subprocess.Popen(launch, shell=True)
        except Exception as e:  # noqa: BLE001
            raise AppNotFound(f"could not launch {app!r} ({launch!r}): {e}") from e

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        win = _find()
        if win is not None:
            try:
                win.set_focus()
            except Exception:  # noqa: BLE001 — focus races are non-fatal
                pass
            return win
        time.sleep(0.25)
    raise AppNotFound(f"window for {app!r} (title~={title_re!r}) never appeared")


# ─── Layer 2a — HotkeyDriver (deterministic, no LLM) ──────────────────────────
# Operator normalisation. We accept unicode math operators and a leading verb
# ("compute", "calculate", "what is", …) and extract the arithmetic core.
_EXPR_RE = re.compile(r"[0-9][0-9\s.,]*(?:[+\-*/][0-9\s.,]*)+")


def parse_expression(goal: str) -> Optional[str]:
    """Pull a calculator-ready arithmetic expression out of free-text `goal`.

    Normalises ×/x/·→*, ÷→/, strips spaces and digit-group commas. Returns None
    when no arithmetic is present (the skill then escalates off the hotkey
    layer). `x` is treated as multiply only between digits to avoid mangling
    words.
    """
    g = goal.lower()
    g = g.replace("×", "*").replace("·", "*").replace("÷", "/")
    g = re.sub(r"(?<=\d)\s*x\s*(?=\d)", "*", g)
    m = _EXPR_RE.search(g)
    if not m:
        return None
    expr = m.group(0)
    expr = expr.replace(",", "").replace(" ", "")
    # Must contain at least one operator and one digit on each side.
    if not re.search(r"\d[+\-*/]\d", expr):
        return None
    return expr


def _digits_from(text: str) -> Optional[str]:
    """Extract a clean number from a noisy string like 'Display is 4,736'."""
    if not text:
        return None
    m = re.search(r"-?[\d,]*\.?\d+", text.replace(" ", ""))
    if not m:
        return None
    return m.group(0).replace(",", "")


class HotkeyDriver:
    """Layer 2a. Launches the app, types a scripted key sequence, reads the
    result. No gateway call. Currently specialised for Calculator arithmetic;
    other deterministic recipes slot in alongside `_run_calculator`."""

    LAYER_NAME = "hotkey"

    def __init__(self, app: str, config: DriverConfig):
        self.app = app
        self.config = config
        self.steps: list[StepRecord] = []

    def run(self) -> DriverResult:
        key = self.app.strip().lower()
        if key in ("calculator", "calc"):
            return self._run_calculator()
        return DriverResult(
            False, f"no hotkey recipe for app {self.app!r}", steps=self.steps,
            layer_error=True,
        )

    def _record(self, turn: int, action: str, outcome: str) -> None:
        self.steps.append(StepRecord(turn=turn, thinking="", actions=[{"type": action}],
                                     outcome=outcome))

    def _run_calculator(self) -> DriverResult:
        import pyautogui

        expr = parse_expression(self.config.goal)
        if not expr:
            return DriverResult(
                False, f"no arithmetic expression in goal: {self.config.goal!r}",
                steps=self.steps, layer_error=True,
            )

        try:
            win = launch_and_focus("calculator", timeout_s=self.config.launch_timeout_s)
        except AppNotFound as e:
            self._record(1, "launch", f"error: {e}")
            return DriverResult(False, str(e), steps=self.steps, layer_error=True)
        self._record(1, "launch", "ok")

        pause = self.config.pause_between_steps
        time.sleep(pause)
        # Clear any prior state, then type the expression and evaluate.
        pyautogui.press("esc")
        time.sleep(0.1)
        for ch in expr:
            pyautogui.typewrite(ch, interval=0.02)
        self._record(2, "type", f"typed {expr!r}")
        pyautogui.press("enter")
        time.sleep(pause)

        result = self._read_calculator_result(win)
        if result is None:
            self._record(3, "read", "error: could not read display")
            return DriverResult(False, "could not read calculator display",
                                steps=self.steps, layer_error=True)
        self._record(3, "read", f"display={result}")
        return DriverResult(True, f"{expr} = {result}", result_text=result,
                            steps=self.steps)

    @staticmethod
    def _read_calculator_result(win) -> Optional[str]:
        """Read the Calculator display. Primary: the UIA 'CalculatorResults'
        Text element (Name = 'Display is 4,736'). Fallback: Ctrl+C the result
        into the clipboard and read it back."""
        # UIA primary.
        try:
            res = win.child_window(auto_id="CalculatorResults", control_type="Text")
            if res.exists(timeout=1.0):
                num = _digits_from(res.window_text())
                if num:
                    return num
        except Exception:  # noqa: BLE001
            pass
        # Clipboard fallback.
        try:
            import pyautogui
            import pyperclip

            pyperclip.copy("")
            pyautogui.hotkey("ctrl", "c")
            time.sleep(0.2)
            return _digits_from(pyperclip.paste())
        except Exception:  # noqa: BLE001
            return None


# ─── Layer 2b — AXDriver (UIA legend → V9 /v1/chat) ──────────────────────────
@dataclass
class WinElement:
    id: int
    control_type: str
    name: str
    auto_id: str
    rect: tuple[int, int, int, int]   # (left, top, right, bottom)
    _ctrl: object = None              # pywinauto wrapper; never serialised

    @property
    def cx(self) -> int:
        return (self.rect[0] + self.rect[2]) // 2

    @property
    def cy(self) -> int:
        return (self.rect[1] + self.rect[3]) // 2

    def legend_line(self) -> str:
        aid = f' id="{self.auto_id}"' if self.auto_id else ""
        return f"[{self.id}]<{self.control_type}{aid}>{self.name}</{self.control_type}>"


@dataclass
class WinSnapshot:
    elements: list[WinElement]
    title: str

    def by_id(self, mark: int) -> Optional[WinElement]:
        return next((e for e in self.elements if e.id == mark), None)

    def legend(self, max_chars: int = 40_000) -> str:
        text = "\n".join(e.legend_line() for e in self.elements)
        return text if len(text) <= max_chars else text[:max_chars] + "\n[truncated]"


# Control types worth surfacing to the model. Everything else (panes, group
# boxes, decorative text) is noise that bloats the legend.
_INTERACTIVE_CTRL_TYPES = {
    "Button", "Edit", "Document", "CheckBox", "RadioButton", "ComboBox",
    "MenuItem", "MenuBar", "ListItem", "TabItem", "Hyperlink", "SplitButton",
    "Text",
}


def enumerate_controls(win) -> WinSnapshot:
    """UIA analogue of dom.enumerate_interactives: walk the window's descendant
    control tree and return numbered, interactive WinElements. ids are 1-based
    ordinals regenerated each call, so the AX dispatcher looks them up against
    the freshly-captured list exactly as the browser dispatcher does."""
    elements: list[WinElement] = []
    idx = 0
    try:
        descendants = win.descendants()
    except Exception:  # noqa: BLE001 — partial trees still give a usable legend
        descendants = []
    for ctrl in descendants:
        try:
            info = ctrl.element_info
            ctype = info.control_type or ""
            if ctype not in _INTERACTIVE_CTRL_TYPES:
                continue
            name = (info.name or "").strip()
            auto_id = info.automation_id or ""
            if not name and not auto_id:
                continue
            r = info.rectangle
            rect = (r.left, r.top, r.right, r.bottom)
            if rect[2] - rect[0] < 2 or rect[3] - rect[1] < 2:
                continue
            idx += 1
            elements.append(WinElement(
                id=idx, control_type=ctype, name=name[:80],
                auto_id=auto_id, rect=rect, _ctrl=ctrl,
            ))
        except Exception:  # noqa: BLE001 — skip any control that errors on read
            continue
    title = ""
    try:
        title = win.window_text()
    except Exception:  # noqa: BLE001
        pass
    return WinSnapshot(elements=elements, title=title)


def _dispatch_ax(action: dict, snap: WinSnapshot) -> str:
    import pyautogui

    t = action.get("type", "")
    if t == "click":
        el = snap.by_id(int(action.get("mark", -1)))
        if not el:
            return f"error: no control with mark {action.get('mark')!r}"
        try:
            el._ctrl.click_input()
        except Exception:  # noqa: BLE001 — fall back to a raw coordinate click
            pyautogui.click(el.cx, el.cy)
        return "ok"
    if t == "type":
        el = snap.by_id(int(action.get("mark", -1)))
        if not el:
            return f"error: no control with mark {action.get('mark')!r}"
        value = str(action.get("value", ""))
        try:
            el._ctrl.set_focus()
        except Exception:  # noqa: BLE001
            pyautogui.click(el.cx, el.cy)
        if action.get("clear", False):
            pyautogui.hotkey("ctrl", "a")
            pyautogui.press("delete")
        # Edit/Document controls accept set_edit_text directly and reliably;
        # everything else gets keystrokes.
        if el.control_type in ("Edit", "Document"):
            try:
                el._ctrl.set_edit_text(value)
                return "ok"
            except Exception:  # noqa: BLE001
                pass
        pyautogui.typewrite(value, interval=0.01)
        return "ok"
    if t == "key":
        chord = str(action.get("value", "enter"))
        keys = [k.strip().lower() for k in chord.replace("+", " ").split()]
        if len(keys) > 1:
            pyautogui.hotkey(*keys)
        else:
            pyautogui.press(keys[0])
        return "ok"
    if t == "wait":
        time.sleep(float(action.get("seconds", 0.5)))
        return "ok"
    if t == "done":
        return "ok"
    return f"error: unknown action {t!r}"


class AXDriver:
    """Layer 2b. Per-turn loop: enumerate the UIA tree → send the legend to the
    V9 chat endpoint → dispatch the returned actions. Structurally identical to
    browser.driver.A11yDriver; only the perception and dispatch back-ends differ.

    `client` is a browser.client.V9Client (async chat()). The pywinauto
    enumeration / dispatch are synchronous and fast, so only the gateway call is
    awaited.
    """

    LAYER_NAME = "ax"

    def __init__(self, win, client, config: DriverConfig):
        self.win = win
        self.client = client
        self.config = config
        self.steps: list[StepRecord] = []

    def _history_text(self) -> str:
        if not self.steps:
            return "(no actions yet)"
        lines = []
        for s in self.steps[-5:]:
            acts = ", ".join(
                f"{a['type']}({a.get('mark', a.get('value', ''))})" for a in s.actions[:3]
            )
            lines.append(f"turn {s.turn}: {acts} → {s.outcome}")
        return "\n".join(lines)

    async def _decide(self, snap: WinSnapshot, turn: int):
        upstream = ""
        if self.config.upstream_text:
            upstream = f"VALUE FROM PREVIOUS STEP: {self.config.upstream_text}\n"
        prompt = (
            f"GOAL: {self.config.goal}\n\n"
            f"{upstream}"
            f"WINDOW: {snap.title}\n"
            f"CONTROLS ({len(snap.elements)}):\n{snap.legend()}\n\n"
            f"RECENT ACTIONS:\n{self._history_text()}\n\n"
            f"What is the next set of actions? Control names/types are your only "
            f"guide — no screenshot is available."
        )
        result = await self.client.chat(
            prompt, system=SYSTEM_PROMPT_AX,
            schema=ACTION_SCHEMA, schema_name="AgentOutput", max_tokens=1024,
            provider=self.config.provider, model=self.config.model,
        )
        return result.parsed, result

    async def step(self, turn: int) -> tuple[bool, bool, str]:
        snap = enumerate_controls(self.win)
        parsed, result = await self._decide(snap, turn)
        if not parsed:
            self.steps.append(StepRecord(
                turn, "", [], f"error: no parsed output; raw={result.text[:120]!r}",
                result.provider, result.model, result.latency_ms,
                result.input_tokens, result.output_tokens,
            ))
            return False, False, "no parsed output"

        thinking = parsed.get("thinking", "")
        actions = parsed.get("actions") or []
        outcomes: list[str] = []
        done_seen = success_seen = False
        done_note = ""
        for a in actions:
            if a.get("type") == "done":
                done_seen = True
                success_seen = bool(a.get("success", False))
                done_note = a.get("note", "")
                outcomes.append(f"done({success_seen})")
                break
            try:
                outcome = _dispatch_ax(a, snap)
            except Exception as e:  # noqa: BLE001
                outcome = f"error: {type(e).__name__}: {e}"
            outcomes.append(outcome)
            if outcome.startswith("error"):
                break
            time.sleep(self.config.pause_between_steps)

        self.steps.append(StepRecord(
            turn=turn, thinking=thinking, actions=actions,
            outcome=" | ".join(outcomes) or "ok",
            provider=result.provider, model=result.model,
            latency_ms=result.latency_ms,
            tokens_in=result.input_tokens, tokens_out=result.output_tokens,
        ))
        return done_seen, success_seen, done_note

    async def run(self) -> DriverResult:
        failures = 0
        for turn in range(1, self.config.max_steps + 1):
            done, success, note = await self.step(turn)
            if "error" in self.steps[-1].outcome:
                failures += 1
                if failures >= self.config.max_failures:
                    return DriverResult(False, f"giveup after {failures} consecutive failures",
                                        steps=self.steps)
            else:
                failures = 0
            if done:
                return DriverResult(success, note, steps=self.steps)
        return DriverResult(False, f"step cap reached ({self.config.max_steps})",
                            steps=self.steps)
