"""Task C — VS Code (Electron / CDP).

First launch VS Code with a remote-debugging port, e.g.:

    code --remote-debugging-port=9222

then:

    python -m computer.tasks.vscode "open the command palette"

The Computer skill attaches to the CDP endpoint and drives VS Code's renderer
DOM with the browser's A11y driver (an Electron window is a Chromium window, so
browser.driver.* applies verbatim). Requires Playwright to be installed; if it
is not, the electron layer reports error_code="layer_error" and the run fails
cleanly. Prints the AgentResult JSON.
"""
from __future__ import annotations

import asyncio
import sys

from computer.skill import ComputerSkill
from schemas import NodeSpec


def main(argv: list[str]) -> int:
    goal = " ".join(argv).strip() or "open the command palette"
    node = NodeSpec(
        skill="computer",
        metadata={"app": "code", "goal": goal, "electron_port": 9222},
    )
    res = asyncio.run(ComputerSkill().run(node))
    print(res.model_dump_json(indent=2))
    return 0 if res.success else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
