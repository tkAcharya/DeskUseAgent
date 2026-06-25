# Computer skill — Session 9 desktop automation

The desktop analogue of the `browser/` package: a single catalogue skill
(`computer`) that drives **native Windows apps** through a layered cascade,
escalating from cheapest to most expensive until the goal succeeds.

```
Layer 2a  hotkey    deterministic pyautogui keystrokes (no LLM)
Layer 2b  ax        pywinauto UIA tree → V9 /v1/chat → dispatched actions
Layer C   electron  Playwright connect_over_cdp → browser A11yDriver (web-DOM apps)
Layer 3   vision    set-of-marks screenshot (Electron via browser SoM driver;
                    native-window SoM not yet implemented)
```

Layer selection is in `skill.py:_layer_order`; escalation (and the
`_LayerError`-vs-clean-goal-miss distinction) is in `skill.py:run`.

> **Hand-rolled cascade + an optional `cua` backend.** The cascade above is
> hand-rolled on `pyautogui` + `pywinauto` (+ `playwright` for Electron) and is
> the default. A fifth layer — `cua` — wraps the third-party **[trycua/cua](https://github.com/trycua/cua)**
> (`cua-computer` + `cua-agent`) and adds **recording & replay**: every cua run
> is recorded to a turn-numbered trajectory directory and can be replayed. It is
> opt-in (`metadata.layer="cua"` or `ComputerSkill(cua_mode=True)`) and leaves
> the hand-rolled layers untouched. See **CUA recording & replay** below.

---

## Prerequisites

Two pre-provisioned virtualenvs (Windows):

| Env | Path | Provides |
|---|---|---|
| Gateway | `desktopAgent\llm_gatewayV9\.venv` | the LLM gateway (FastAPI/uvicorn) |
| Skill | `desktopAgent\S9SharedCode\code\.venv` (Py 3.14) | the skill + orchestrator; has `pyautogui`/`pywinauto` |

The skill venv is missing **Playwright** (only Task C needs it) — install it
once for the Electron task (see Task C below).

All commands assume PowerShell. Run skill/orchestrator commands from
`desktopAgent\S9SharedCode\code`.

---

## Step 1 — start the gateway

Needed by the AX layer (Task F) and by the **agent** path (Planner +
Formatter). Task A's hotkey layer does not call it.

```powershell
cd d:\Study\tsai\DeskUseAgent\desktopAgent\llm_gatewayV9
.\.venv\Scripts\python.exe main.py        # serves http://localhost:8109
```

Leave it running; verify at <http://localhost:8109/> (dashboard).

---

## Two ways to run

- **Direct** — call one layer in isolation, no Planner, fastest sanity check.
- **Agent (LLM)** — `flow.py "<plain-English request>"`; the Planner decomposes
  it into a DAG that includes a `computer` node, runs it, and the Formatter
  reports the result. Requires the gateway (Step 1).

Run everything below from:

```powershell
cd d:\Study\tsai\DeskUseAgent\desktopAgent\S9SharedCode\code
```

### Task A — Calculator (Layer 2a, hotkey)

```powershell
# Direct (no gateway needed):
.\.venv\Scripts\python.exe -m computer.tasks.calculator "23 * 334"

# Agent (gateway running):
.\.venv\Scripts\python.exe flow.py "open the calculator app and compute 23*334"
```
Expected: Calculator opens, gets driven, result `7682`.

### Task F — Calculator → Notepad (Layer 2a → Layer 2b, two-app DAG)

```powershell
# Direct (gateway running — the Notepad node uses the AX layer):
.\.venv\Scripts\python.exe -m computer.tasks.notepad "23 * 334"

# Agent (gateway running):
.\.venv\Scripts\python.exe flow.py "compute 23*334 in the Calculator app, then type the result into Notepad"
```
The Calculator result is threaded into the Notepad node via
`metadata.upstream_text`.

### Task C — VS Code (Layer C, Electron/CDP)

One-time setup (install Playwright into the skill venv, launch VS Code with a
debug port):

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
code --remote-debugging-port=9222
```

Then:

```powershell
# Direct (gateway running):
.\.venv\Scripts\python.exe -m computer.tasks.vscode "open the command palette"

# Agent (gateway running):
.\.venv\Scripts\python.exe flow.py "in VS Code, open the command palette"
```

---

## CUA recording & replay (trycua)

The `cua` layer drives the desktop through [trycua/cua](https://github.com/trycua/cua)
and records every run as a replayable trajectory. The assignment requires
recording every submitted run; **the trajectory directory + a YouTube demo are
the submission's evidence.**

### One-time setup

```powershell
cd d:\Study\tsai\DeskUseAgent\desktopAgent\S9SharedCode\code
.\.venv\Scripts\python.exe -m pip install -U "cua-computer[all]" "cua-agent[all]"
$env:ANTHROPIC_API_KEY = "sk-ant-..."     # cua-agent's Claude computer-use loop
```

Connect a cua **computer** for cua to drive. Point it at the **local Windows
host** (so the real Calculator/Notepad/VS Code are driven) via cua's Windows
computer-server, or use **Windows Sandbox** for an isolated desktop. The
connection target is read from the environment by `computer/_cua_runner.py`:

```powershell
# Example — confirm provider/kwargs against your installed cua version:
$env:CUA_OS_TYPE       = "windows"
$env:CUA_PROVIDER_TYPE = "windows_sandbox"   # or your host/cloud provider
# Or pass raw kwargs as JSON (highest precedence):
$env:CUA_COMPUTER_KWARGS = '{"os_type":"windows","provider_type":"windows_sandbox"}'
```

Model defaults to `anthropic/claude-opus-4-8` (override with
`ComputerSkill(cua_model=...)`). cua-agent owns the Anthropic computer-use tool
wiring/beta header internally — we only pass the model id + key.

### Run the three tasks (record → replay)

Each task records the run, prints the trajectory directory, then replays it
(deterministic re-execution against the same starting UI state):

```powershell
.\.venv\Scripts\python.exe -m computer.tasks.cua_calculator "23 * 334"
.\.venv\Scripts\python.exe -m computer.tasks.cua_notepad    "23 * 334"
.\.venv\Scripts\python.exe -m computer.tasks.cua_vscode     "open the command palette"
```

Trajectories are written under `state/recordings/run-<session_id>/` (and
`state/sessions/<sid>/trajectory/` on the agent path). Inspect them in cua's
**Trajectory Viewer** for the visual replay used in the demo.

### The `call(...)` API

The tasks use the assignment's exact recorder API
([computer/cua.py](cua.py)):

```python
from computer.cua import call
call("start_recording", {"output_dir": f"state/recordings/run-{session_id}"})
try:
    run_agent(goal)                       # any cua-backed run
finally:
    call("stop_recording", {})
call("replay_trajectory", {"trajectory_dir": f"state/recordings/run-{session_id}"})
```

### Agent path (Planner-driven, recorded)

Set `S9_COMPUTER_CUA=1` and the Planner's `computer` node is driven by cua and
recorded automatically (to `state/sessions/<sid>/trajectory/`). No code change,
no calling cua directly — just the normal `flow.py` run:

```powershell
$env:S9_COMPUTER_CUA = "1"          # route the computer node through cua + record
# optional: $env:S9_CUA_MODEL = "anthropic/claude-opus-4-8"
.\.venv\Scripts\python.exe flow.py "open the calculator and do 35*1221-322"
```

Without `S9_COMPUTER_CUA`, the agent path uses the hand-rolled cascade (hotkey
for Calculator) and records no cua trajectory. The trajectory dir is also printed
in the run's `ComputerOutput.trajectory_dir`.

> All cua-specific code lives in `computer/_cua_runner.py`, launched as a
> subprocess (cua-computer imports as `computer`, colliding with this package;
> the subprocess + `sys.path` scrubbing resolve it, and isolate cua's asyncio
> loop). Nothing in the package imports cua at load, so the import smoke test
> still runs without cua installed. The exact cua provider kwargs, trajectory
> schema, and interface method names are cua-version dependent and resolved
> defensively in the runner — confirm them against your installed cua.

---

## Notes & caveats

- **Hands off during a run.** The hotkey/AX layers drive the real
  keyboard/mouse; keep the target app frontmost and don't type.
- **Planner routing is an LLM decision.** Naming the app ("open Calculator…",
  "in VS Code…") makes the `computer` node reliable. The `flow.py` output
  prints the DAG, so you can see what the Planner picked.
- **AX layer + Gemini at `temperature=0` can loop** (gateway README gotcha). If
  the Notepad/AX run misbehaves, pin a provider, e.g. construct
  `ComputerSkill(ax_provider_pin="gr")` (Groq).
- **Native-window vision is not implemented** — Calculator/Notepad have no
  vision fallback past AX, by design this session. Electron vision works
  (delegates to the browser SoM driver over CDP).
