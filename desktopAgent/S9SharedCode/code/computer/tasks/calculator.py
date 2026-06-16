"""Task A — Calculator (Layer 2a, deterministic hotkeys, no LLM).

    python -m computer.tasks.calculator "128 * 37"   → 4736

Launches the Windows Calculator, types the arithmetic expression, and prints the
result the display reports. Exits 0 on success, 1 on failure (with the reason on
stderr). No gateway and no LLM are involved — the keystroke sequence is fully
scripted from the expression.
"""
from __future__ import annotations

import sys

from computer.driver import DriverConfig, HotkeyDriver


def main(argv: list[str]) -> int:
    expr = " ".join(argv).strip() or "128 * 37"
    cfg = DriverConfig(goal=expr, app="calculator")
    res = HotkeyDriver("calculator", cfg).run()
    if res.success and res.result_text is not None:
        print(res.result_text)
        return 0
    print(f"FAILED: {res.note}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
