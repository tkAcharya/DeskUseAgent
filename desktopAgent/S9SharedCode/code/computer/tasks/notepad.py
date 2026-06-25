"""Task F — Calculator → Notepad (Layer 2a hotkey → Layer 2b AX, two-node DAG).

    python -m computer.tasks.notepad "128 * 37"

Runs Task F end to end without the orchestrator: a Calculator (hotkey) node
computes the expression, then a Notepad (AX) node types the result. The second
node receives the first node's result_text through `metadata.upstream_text` —
exactly how skills.run_skill threads an upstream computer node's output into a
downstream one (so this also smoke-tests that contract).

The Calculator node is pure hotkeys and needs no gateway; the Notepad node uses
the AX layer and therefore needs the V9 gateway running (default
http://localhost:8109). Prints both AgentResults as JSON; exits 0 only when both
nodes succeed.
"""
from __future__ import annotations

import asyncio
import sys

from computer.skill import ComputerSkill
from schemas import NodeSpec


async def _run(expr: str) -> int:
    sk = ComputerSkill()

    # Node 1 — Calculator via the deterministic hotkey layer.
    calc = await sk.run(NodeSpec(
        skill="computer", metadata={"app": "calculator", "goal": expr},
    ))
    print("== calculator node ==")
    print(calc.model_dump_json(indent=2))
    if not calc.success:
        return 1
    result = (calc.output or {}).get("result_text")
    if not result:
        print("FAILED: calculator produced no result_text", file=sys.stderr)
        return 1

    # Node 2 — Notepad via the AX layer, typing the upstream Calculator result.
    note = await sk.run(NodeSpec(skill="computer", metadata={
        "app": "notepad",
        "goal": f"type the value {result} into the document",
        "upstream_text": result,
    }))
    print("== notepad node ==")
    print(note.model_dump_json(indent=2))
    return 0 if note.success else 1


def main(argv: list[str]) -> int:
    expr = " ".join(argv).strip() or "128 * 37"
    return asyncio.run(_run(expr))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
