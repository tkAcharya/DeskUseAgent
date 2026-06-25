"""Task A via trycua `cua` — record + replay.

    python -m computer.tasks.cua_calculator "23 * 334"

Drives the Windows Calculator through cua-agent, records the run to a
turn-numbered trajectory directory, then replays it against the same starting UI
state. The trajectory dir (printed at the end) plus a YouTube screen capture are
the submission evidence.

Requires cua installed in this venv, a connected cua computer (local Windows host
or Windows Sandbox), and ANTHROPIC_API_KEY set. See
computer/README.md → CUA recording & replay for setup.
"""
from __future__ import annotations

import sys

from computer.tasks._cua_task import run


def main(argv: list[str]) -> int:
    expr = " ".join(argv).strip() or "23 * 334"
    return run("calculator", f"compute {expr} and read back the result")


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
