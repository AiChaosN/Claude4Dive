"""Everything that talks to the operating system, one implementation per system.

The rest of Claude4Dive is shared and never calls the OS itself. It imports these
four modules from here, and the right implementation is picked at start-up:

* screen: monitors, scale factors, screen capture (imported first: on Windows it
  makes the process DPI-aware before anything reads screen metrics)
* input:  the mouse and keyboard events Claude's actions send
* layers: transparent click-through windows for the canvas, pointer and cards
* system: browser for the panel, running programs, OS words for the prompt, main loop
"""
from __future__ import annotations

import sys

if sys.platform == "win32":
    from .windows import screen  # noqa: F401  (first: DPI awareness)
    from .windows import input, layers, system  # noqa: F401
elif sys.platform == "darwin":
    raise ImportError("Claude4Dive does not support macOS yet: the macOS platform layer is still to be written.")
else:
    raise ImportError(f"Claude4Dive runs on Windows; {sys.platform} is not supported.")

NAME = system.NAME
