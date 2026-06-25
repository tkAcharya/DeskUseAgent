# DeskUseAgent — Session 9: Desktop Automation Agent

**EAGV3 Session 9 assignment.** Extends the Session 8 growing-graph orchestrator with a `Computer` skill that drives native Windows desktop applications through a layered, escalating cascade — and optionally records every run via [trycua/cua](https://github.com/trycua/cua).

---

## What This Assignment Is About

This is **Session 9** of the EAG (Emerging AI + GenAI) course. The assignment builds on the multi-agent, DAG-based orchestrator introduced in Session 8 and adds two major capabilities:

1. **Computer Skill** — an agent that can control native Windows GUI apps (Calculator, Notepad, VS Code) using a layered approach: keyboard shortcuts → Windows Accessibility Tree → Electron/CDP → Vision.
2. **CUA Integration** — optional routing through [trycua/cua](https://github.com/trycua/cua) to record and replay every desktop interaction as a trajectory (required for submission evidence).

The agent receives a plain-English goal like *"compute 23×334 in Calculator then type the result into Notepad"* and autonomously plans, executes, and verifies the task across real desktop applications — **no scripting, no hardcoded UI paths.**

---

## Repository Layout

```
DeskUseAgent/
├── README.md                         ← this file
├── desktopAgent/
│   ├── llm_gatewayV9/                ← LLM gateway (FastAPI, serves :8109)
│   │   ├── main.py                   ← gateway entry point
│   │   ├── providers.py              ← Gemini / Groq / Anthropic backends
│   │   ├── router.py                 ← smart routing between providers
│   │   ├── embedders.py              ← /v1/embed endpoint
│   │   └── ...
│   └── S9SharedCode/
│       ├── run_demo.sh               ← demo runner (Linux/Mac; use uv on Windows)
│       └── code/                     ← the agent runtime (Python, uv-managed)
│           ├── flow.py               ← orchestrator (Graph + Executor)
│           ├── skills.py             ← skill registry + dispatcher
│           ├── agent_config.yaml     ← skill catalogue (prompts, tools, settings)
│           ├── perception.py         ← Perception layer (goal tracking)
│           ├── decision.py           ← Decision layer (tool selection)
│           ├── memory.py             ← FAISS vector memory service
│           ├── recovery.py           ← failure classification + recovery decisions
│           ├── persistence.py        ← session / node state on disk
│           ├── gateway.py            ← thin async client for llm_gatewayV9
│           ├── schemas.py            ← shared Pydantic data models
│           ├── mcp_server.py         ← MCP tool server (web_search, fetch_url…)
│           ├── replay.py             ← session replay viewer
│           ├── sandbox.py            ← Python code sandbox
│           ├── computer/             ← Computer skill (Session 9 addition)
│           │   ├── skill.py          ← cascade orchestrator (layer selection + run)
│           │   ├── driver.py         ← hotkey + AX + Electron/CDP drivers
│           │   ├── cua.py            ← cua recorder API wrapper
│           │   ├── cua_driver.py     ← cua-backed layer driver
│           │   ├── _cua_runner.py    ← isolated subprocess for cua (avoids import collision)
│           │   ├── tasks/            ← standalone task modules (calculator, notepad, vscode)
│           │   └── README.md         ← Computer skill deep-dive
│           ├── browser/              ← Browser skill (ported from S9 spec)
│           ├── prompts/              ← system-prompt markdown files for each skill
│           ├── state/                ← runtime state (sessions, FAISS index, memory)
│           └── tests/                ← pytest unit tests (recovery, critic, etc.)
```

---

## Architecture

### Growing-Graph Orchestrator (`flow.py`)

The core runtime is a **NetworkX directed acyclic graph (DAG)** that grows at runtime. Each node in the graph is a *skill* (planner, researcher, computer, formatter, etc.). The graph starts with a single `planner` node and is extended by five mechanisms:

```
User query
    │
    ▼
[Planner] ── emits plan ──► [Researcher / Computer / Browser / ...]
                                      │
                                      ▼
                              (critic: true skill?)
                                      │ yes
                                      ▼
                                  [Critic] ── pass ──► [Formatter]
                                           └── fail ──► [Planner recovery]
```

| Growth mechanism | Where it happens |
|---|---|
| Planner seed plan | `flow.py: Executor.run` — first node always |
| Dynamic successors from any skill | `AgentResult.successors` list |
| Static `internal_successors` (e.g. Coder → SandboxExecutor) | `agent_config.yaml` |
| Critic auto-insertion on `critic: true` skills | `Graph.extend_from` |
| Recovery re-planning on node failure | `plan_recovery` + new planner node |

Nodes marked `critic: true` (e.g. the **Distiller**) automatically get a **Critic** node spliced in on every outgoing edge. The Critic receives `USER_QUERY` plus the distiller's output and emits `pass` or `fail` with a rationale. On `fail`, the orchestrator queues a recovery Planner that is aware of everything already completed.

### Skills (`agent_config.yaml` + `skills.py`)

Each skill is a YAML entry + a markdown system prompt. There is no Python class per skill — the orchestrator infers everything from the YAML:

| Skill | Role |
|---|---|
| `planner` | Decomposes the user query into a DAG; synthesises recovery subgraphs on failure |
| `researcher` | Multi-step web research via `web_search` / `fetch_url` MCP tools |
| `retriever` | Searches the FAISS memory index |
| `distiller` | Extracts structured fields; gated by a Critic automatically |
| `summariser` | Condenses long content |
| `critic` | Pass/fail judge for upstream skill output |
| `formatter` | Renders the final answer; its `output.final_answer` is what the user sees |
| `browser` | 4-layer web cascade (HTML extract → deterministic → a11y → vision SoM) |
| **`computer`** | **3-layer desktop cascade (hotkey → AX → Electron/CDP; optional cua)** |
| `coder` | Emits Python code; orchestrator hands it to `sandbox_executor` next |
| `sandbox_executor` | Runs code in an isolated subprocess |

### Computer Skill — Layer Cascade (`computer/skill.py`)

The Computer skill escalates through layers from cheapest to most expensive until the goal succeeds:

```
Layer 2a  hotkey      deterministic pyautogui keystrokes — no LLM call, instant
Layer 2b  ax          pywinauto reads the Windows UIA accessibility tree → LLM action dispatch
Layer C   electron    Playwright connects over CDP to Electron apps (VS Code) — browser-style A11y
Layer 3   vision      set-of-marks screenshot → LLM picks the element (future)
Layer cua (opt-in)    trycua/cua backend — records every interaction as a replayable trajectory
```

Layer selection is determined by `skill.py:_layer_order` based on the target app and metadata. The `cua` layer is opt-in via `S9_COMPUTER_CUA=1` in the environment or `metadata.layer="cua"` on the node.

### Memory (`memory.py`)

A four-kind typed memory store backed by FAISS vector search:

- **fact** — durable facts the agent learns
- **preference** — user preferences
- **tool_outcome** — results of tool calls (searchable by future sessions)
- **scratchpad** — run-scoped ephemeral notes (not embedded)

Memory is read once at session start. The same hits flow into every skill's prompt context.

---

## Prerequisites

| Component | Version | Notes |
|---|---|---|
| Python | ≥ 3.11 | 3.14 used in the skill venv |
| `uv` | latest | package manager / virtualenv runner |
| Playwright | ≥ 1.47 | only for Task C (VS Code/Electron) |
| `cua-computer`, `cua-agent` | latest | only for the CUA recording path |

API keys needed (copy `.env.example` → `.env` and fill in):

```
TAVILY_API_KEY=tvly-dev-...          # web search (Researcher skill)
ANTHROPIC_API_KEY=sk-ant-...         # required for the cua path only
```

---

## Setup

### 1. Install dependencies (skill runtime)

```powershell
cd d:\Study\tsai\DeskUseAgent\desktopAgent\S9SharedCode\code
uv sync
```

### 2. Start the LLM gateway (keep this terminal open)

```powershell
cd d:\Study\tsai\DeskUseAgent\desktopAgent\llm_gatewayV9
uv run main.py          # serves http://localhost:8109
```

Verify the gateway is up: open <http://localhost:8109> in a browser (shows the dashboard).

### 3. Configure secrets

```powershell
cd d:\Study\tsai\DeskUseAgent\desktopAgent\S9SharedCode\code
copy .env.example .env
# Edit .env and fill in TAVILY_API_KEY (and ANTHROPIC_API_KEY for cua)
```

---

## Running the Assignment Tasks

All commands below run from:

```powershell
cd d:\Study\tsai\DeskUseAgent\desktopAgent\S9SharedCode\code
```

### Task A — Calculator (Layer 2a: hotkey, no gateway needed)

```powershell
# Direct — no gateway, fastest sanity check:
.\.venv\Scripts\python.exe -m computer.tasks.calculator "23 * 334"

# Agent path — Planner decomposes the query, routes to Computer node:
uv run flow.py "open the calculator app and compute 23*334"
```

**What happens:** pyautogui sends Win key → types "calc" → enters the expression via keyboard shortcuts. No LLM is involved for this layer.

---

### Task F — Calculator → Notepad (Layer 2a + Layer 2b, two-app DAG)

```powershell
# Direct:
.\.venv\Scripts\python.exe -m computer.tasks.notepad "23 * 334"

# Agent path (gateway required):
uv run flow.py "compute 2444*3114 in the Calculator app, then type the result into Notepad"
```

**What happens:** The Planner creates a two-node DAG: `computer[calculator]` → `computer[notepad]`. The Calculator result is threaded into the Notepad node via `metadata.upstream_text`. Notepad uses the AX layer (pywinauto reads the UI tree and the LLM decides which field to type in).

---

### Task C — VS Code (Layer C: Electron/CDP)

**One-time setup (Playwright + debug port):**

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
.\.venv\Scripts\python.exe -m playwright install chromium
code --remote-debugging-port=9222       # launch VS Code with CDP enabled
```

```powershell
# Direct:
.\.venv\Scripts\python.exe -m computer.tasks.vscode "open the command palette"

# Agent path (gateway required):
uv run flow.py "in VS Code, open the command palette"
```

**What happens:** Playwright connects to VS Code's CDP endpoint. The agent reads VS Code's accessibility tree through the browser's DOM API and dispatches actions (keyboard shortcuts, clicks) via the same browser automation layer used by the Browser skill.

---

### CUA Recording Path (submission evidence)

Enable CUA recording to get a replayable trajectory (required for assignment submission):

```powershell
# One-time: install cua packages into the skill venv
.\.venv\Scripts\python.exe -m pip install -U "cua-computer[all]" "cua-agent[all]"

# Set environment variables (or add to .env):
$env:ANTHROPIC_API_KEY  = "sk-ant-..."
$env:S9_COMPUTER_CUA    = "1"
$env:CUA_OS_TYPE        = "windows"
$env:CUA_PROVIDER_TYPE  = "windows_sandbox"   # or your cua provider

# Run any task — trajectory is recorded automatically:
uv run flow.py "open the calculator and do 35*1221-322"
```

Trajectories are written to `state/sessions/<sid>/trajectory/`. View them in cua's **Trajectory Viewer** for the demo video.

---

## Inspecting a Run

After any `flow.py` run, the session is persisted to `state/sessions/<sid>/`:

```powershell
# List sessions (most recent first):
ls state/sessions

# Read a node's exact rendered prompt (replace <sid> and n_001):
python -c "import json; print(json.load(open('state/sessions/<sid>/nodes/n_001.json'))['prompt_sent'])"

# Replay viewer (shows DAG + per-node prompt/result):
uv run python replay.py <sid>
```

---

## Running Tests

```powershell
cd d:\Study\tsai\DeskUseAgent\desktopAgent\S9SharedCode\code
uv run pytest tests/ -v
```

Tests cover:
- **Recovery** (22 tests) — failure classification, `plan_recovery` decisions
- **Recovery amnesia** (3 tests) — the recovery Planner sees prior completed nodes
- **Critic auto-insert** (4 tests) — pre-planned `distiller → formatter` gets Critic spliced in

---

## Key Design Decisions

### Why a growing graph (not a fixed pipeline)?

The Planner is an LLM. It doesn't know ahead of time how many parallel researcher nodes are needed. The graph grows dynamically — fan-out workers, recovery branches, and critic gates are all added at runtime based on actual results, not a pre-written script.

### Why tool-blindness in the Planner?

The Planner names *skills* (e.g. `computer`, `browser`), never *tools* (e.g. `pyautogui`, `playwright`). This separation means the orchestrator can swap the underlying implementation without the Planner prompt changing.

### Why `inputs=[]` for fan-out workers?

When the Planner decomposes "find populations of London, Paris, Berlin" into three parallel Researcher nodes, each worker gets only its own city in `metadata.question`, not the full parent output. An empty `inputs` list is the signal: "this node is scoped via metadata, not by the parent's data." The orchestrator preserves the structural edge (so ordering is correct) but doesn't pass the parent's output into the worker's prompt.

### Why a separate subprocess for cua?

The `cua-computer` package exports a module named `computer`, which collides with the local `computer/` package. The CUA runner is launched as a subprocess with a scrubbed `sys.path` so it sees the cua package and nothing else. This keeps the import graph clean for all non-cua paths.

---

## File-by-File Reference

| File | What it does |
|---|---|
| `flow.py` | `Graph` (DAG wrapper) + `Executor` (async run loop). Entry point for all agent runs. |
| `skills.py` | Loads `agent_config.yaml`; resolves node inputs; renders prompts; dispatches to gateway or specialist handler. |
| `agent_config.yaml` | Skill catalogue: prompt path, tools_allowed, temperature, max_tokens, critic flag. |
| `perception.py` | Goal-list tracking (what must happen, what's done). Speaks in *intent*, not tool names. |
| `decision.py` | Maps a Perception goal to a concrete tool call. |
| `memory.py` | FAISS vector memory with four kinds. Read once per session; hits injected into every skill prompt. |
| `recovery.py` | `classify_failure` + `plan_recovery` — decides skip vs. replan. Keeps `flow.py` clean. |
| `persistence.py` | `SessionStore` — writes `graph.pkl` + per-node JSON to `state/sessions/<sid>/`. |
| `gateway.py` | Thin async client: `LLM(...)`, `embed(...)`, `ensure_gateway()`. |
| `schemas.py` | Shared Pydantic models: `AgentResult`, `NodeSpec`, `NodeState`, `Goal`, `Observation`. |
| `mcp_server.py` | MCP tool server exposing `web_search`, `fetch_url`, `search_knowledge`. |
| `computer/skill.py` | Computer skill: layer selection, escalation logic, result normalisation. |
| `computer/driver.py` | Hotkey driver (pyautogui) + AX driver (pywinauto) + Electron/CDP driver (Playwright). |
| `computer/cua.py` | `call(...)` API for start_recording / stop_recording / replay_trajectory. |
| `computer/_cua_runner.py` | Isolated subprocess that imports and drives cua without polluting the main process. |
| `replay.py` | CLI session viewer — prints DAG topology + per-node prompt/result. |
| `sandbox.py` | Runs Coder-produced Python in a sandboxed subprocess with timeout. |
| `VALIDATION.md` | Integration test results for the Browser skill and smoke tests. |

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `V9 gateway is not responding at http://localhost:8109` | Start the gateway: `cd desktopAgent/llm_gatewayV9 && uv run main.py` |
| Calculator closes immediately | Keep the Calculator window frontmost; don't click elsewhere during a hotkey run |
| AX layer loops (Notepad/Gemini at temperature=0) | Pin a provider: set `ax_provider_pin="gr"` in the `ComputerSkill` constructor (uses Groq) |
| VS Code task fails immediately | Ensure `code --remote-debugging-port=9222` is running before the task |
| `playwright` not found | `.\.venv\Scripts\python.exe -m pip install playwright && .\.venv\Scripts\python.exe -m playwright install chromium` |