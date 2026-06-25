"""Task F via trycua `cua` — record + replay (Calculator → Notepad, one goal).

    python -m computer.tasks.cua_notepad "23 * 334"

cua-agent drives the whole two-app workflow from a single instruction: compute
the expression in Calculator, then type the result into Notepad. The run is
recorded to a turn-numbered trajectory directory and then replayed. Trajectory
dir + screen capture are the submission evidence.

Requires cua installed, a connected cua computer, and ANTHROPIC_API_KEY set.
See computer/README.md → CUA recording & replay for setup.
"""
from __future__ import annotations

import sys

from computer.tasks._cua_task import run


def main(argv: list[str]) -> int:
    expr = " ".join(argv).strip() or "23 * 334"
    goal = (f"compute {expr} in the Calculator, then open Notepad and type the "
            f"result into the document")
    return run("notepad", goal)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
