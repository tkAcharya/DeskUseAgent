"""Task C via trycua `cua` — record + replay (VS Code).

    python -m computer.tasks.cua_vscode "open the command palette"

cua-agent drives VS Code by screen + mouse/keyboard (no CDP port needed — cua
sees the window like a human). The run is recorded to a turn-numbered trajectory
directory and then replayed. Trajectory dir + screen capture are the submission
evidence.

Requires cua installed, a connected cua computer, VS Code installed, and
ANTHROPIC_API_KEY set. See computer/README.md → CUA recording & replay.
"""
from __future__ import annotations

import sys

from computer.tasks._cua_task import run


def main(argv: list[str]) -> int:
    goal = " ".join(argv).strip() or "open the command palette"
    return run("Visual Studio Code", goal)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
