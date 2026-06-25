# DeskUseAgent

The 3 tasks via uv (terminal 2)

cd d:\Study\tsai\DeskUseAgent\desktopAgent\S9SharedCode\code
Task A — Calculator (hotkey, no gateway/LLM):


uv run flow.py "open the calculator app and compute 23*334"     # agent path
Task F — Calculator → Notepad (two-app DAG, gateway needed):


uv run flow.py "compute 2444*3114 in the Calculator app, then type the result into Notepad"
Task C — VS Code (Electron/CDP, gateway + debug port):

code --remote-debugging-port=9222          # launch VS Code with the port first
uv run flow.py "in VS Code, open the command palette"
cua recording path (optional)

uv pip install -U "cua-computer[all]" "cua-agent[all]"   # into the uv env
$env:S9_COMPUTER_CUA = "1"
uv run flow.py "open the calculator and do 35*1221-322"  # routed through cua + recorded