"""NYT Sudoku via trycua `cua` — record the run.

    python -m computer.tasks.cua_sudoku [easy|medium|hard]

Opens the New York Times Sudoku page in Chrome, then drives cua-agent to *play*
the puzzle by screen + mouse/keyboard: it reads the 9x9 grid from screenshots and
clicks cells / types digits. The run is recorded to a turn-numbered trajectory
directory (the submission evidence).

Why we open Chrome here instead of letting the agent do it: the Gemini Computer
Use loop runs in ENVIRONMENT_BROWSER and *excludes* the browser-API primitives
(`open_web_browser`, `navigate`, `scroll_document`, …) because cua drives by
screen coordinates, not a browser API. So the agent cannot launch a browser or
type a URL itself — if no browser is frontmost it acts on whatever window is
(e.g. your IDE). We therefore open + maximise Chrome at the target URL
deterministically, and give the agent a play-only goal (click + type digits),
which are actions it *can* execute.

Replay is OFF by default: a solved board is not a meaningful re-execution target
the way a Calculator/Notepad run is.

Requires cua installed, the host computer-server running, and a computer-use
model credential. In this environment that is the Gemini Computer Use loop:

    GOOGLE_API_KEY=<token>                        # Gemini key/token
    S9_CUA_MODEL=gemini-2.5-computer-use-preview-10-2025
    CUA_OS_TYPE=windows
    CUA_COMPUTER_KWARGS={"use_host_computer_server": true, "os_type": "windows"}

Keep hands off and keep Chrome frontmost during the run. See
computer/README.md → CUA recording & replay.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time

from computer.tasks._cua_task import run

_LEVELS = ("easy", "medium", "hard")
_URL = "https://www.nytimes.com/puzzles/sudoku/{level}"
_CHROME_CANDIDATES = (
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
)


def _open_chrome(url: str, *, settle_s: float = 8.0) -> None:
    """Open `url` in a fresh, maximised Chrome window and let it load. This makes
    Chrome the frontmost window so the agent's screen actions land on the puzzle,
    not on whatever else was focused."""
    exe = next((c for c in _CHROME_CANDIDATES if os.path.exists(c)), None) or shutil.which("chrome")
    if not exe:
        raise SystemExit("Google Chrome not found; install it or adjust _CHROME_CANDIDATES.")
    print(f"[sudoku] opening Chrome: {exe}\n[sudoku] url: {url}", flush=True)
    subprocess.Popen([exe, "--new-window", "--start-maximized", url],
                     close_fds=True)
    print(f"[sudoku] waiting {settle_s:.0f}s for the page to load…", flush=True)
    time.sleep(settle_s)


def main(argv: list[str]) -> int:
    level = (argv[0].strip().lower() if argv else "easy")
    if level not in _LEVELS:
        level = "easy"
    url = _URL.format(level=level)

    _open_chrome(url)

    goal = (
        "The New York Times Sudoku puzzle is already open in Google Chrome and "
        "visible on screen. Do NOT try to open a browser or navigate to a URL — "
        "the page is already loaded. First, if a cookie/consent banner or a "
        "'Welcome'/'Play'/'Continue' dialog is covering the board, click the "
        "button to dismiss it so the full 9x9 grid is visible. Then solve the "
        "Sudoku: read the 9x9 grid from the screen, work out the complete "
        "solution, and fill every empty white cell by clicking the cell and then "
        "typing its single digit (1-9) on the keyboard. Do not change the "
        "pre-filled given numbers. Work cell by cell, and keep going until every "
        "empty cell has been filled and the puzzle registers as complete."
    )
    return run("Google Chrome", goal, replay=False)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
