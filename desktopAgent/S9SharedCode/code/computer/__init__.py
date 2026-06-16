"""S9 Computer skill — Windows desktop automation cascade.

Desktop analogue of the browser/ package. Three layers:
  Layer 2a  hotkey   — HotkeyDriver, deterministic pyautogui key sequences
  Layer 2b  ax       — AXDriver, pywinauto UIA legend → V9 /v1/chat
  Layer C / Layer 3  — Electron CDP + vision SoM, delegated to browser.driver.*

pyautogui / pywinauto / playwright / Pillow are all imported lazily, so this
package imports cleanly without a desktop session. See ../prompts/computer.md
for the skill contract the orchestrator sees.
"""
from .driver import (
    ACTION_SCHEMA,
    AppNotFound,
    AXDriver,
    DriverConfig,
    DriverResult,
    HotkeyDriver,
    StepRecord,
    SYSTEM_PROMPT_AX,
    WinElement,
    WinSnapshot,
    enumerate_controls,
    launch_and_focus,
    parse_expression,
)
from .skill import ComputerSkill

__all__ = [
    "ACTION_SCHEMA",
    "AXDriver",
    "AppNotFound",
    "ComputerSkill",
    "DriverConfig",
    "DriverResult",
    "HotkeyDriver",
    "StepRecord",
    "SYSTEM_PROMPT_AX",
    "WinElement",
    "WinSnapshot",
    "enumerate_controls",
    "launch_and_focus",
    "parse_expression",
]
