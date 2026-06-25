The Computer skill drives Windows desktop applications through a three-layer
cascade (hotkey → AX tree / Electron CDP → vision SoM), escalating from
cheapest to most expensive until the goal succeeds.

Inputs: `metadata.app` (required — name such as "calculator", "notepad",
"code", or an .exe path) and `metadata.goal` (required — free-text description
of what to accomplish). Optional: `metadata.layer` to pin a specific layer
("hotkey" | "ax" | "electron" | "vision").

Output: `ComputerOutput` with `layer_used`, `result_text` (extracted text or
confirmation), and `steps` (list of action/outcome pairs). On failure:
`error_code` is one of "app_not_found", "goal_failed", or "layer_error".

Use this skill for any task that requires controlling a native desktop
application: arithmetic in Calculator, editing files in Notepad, running
commands in VS Code, or any multi-step interaction that a web fetch cannot
accomplish. For multi-app workflows, spawn one computer node per app and wire
the result of the first node as input to the second; do not switch apps inside
a single computer node.
