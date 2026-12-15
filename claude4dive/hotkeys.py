"""Global keys: Esc twice stops Claude; Ctrl+Alt+Space toggles the microphone; Ctrl+Alt+D toggles your pen
(Esc also puts it away)."""
from __future__ import annotations

import time
from typing import Callable, Optional

from pynput import keyboard

DOUBLE_ESC_WINDOW = 0.8  # seconds
VK_D = 0x44


class Hotkeys:
    def __init__(self, on_double_esc: Callable[[], None], on_toggle_mic: Callable[[], None],
                 is_injecting: Callable[[], bool], on_pen: Optional[Callable[[Optional[bool]], None]] = None,
                 pen_on: Optional[Callable[[], bool]] = None):
        self.on_double_esc = on_double_esc
        self.on_toggle_mic = on_toggle_mic
        self.is_injecting = is_injecting
        self.on_pen = on_pen  # None: toggle, False: put the pen away
        self.pen_on = pen_on or (lambda: False)
        self._last_esc = 0.0
        self._ctrl = False
        self._alt = False
        self._listener = keyboard.Listener(on_press=self._press, on_release=self._release)
        self._listener.daemon = True

    def start(self) -> None:
        self._listener.start()

    def _press(self, key) -> None:
        if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            self._ctrl = True
            return
        if key in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr):
            self._alt = True
            return
        if self.is_injecting():  # keys Claude itself is sending
            return
        if key == keyboard.Key.esc:
            if self.on_pen and self.pen_on():
                self.on_pen(False)
            now = time.monotonic()
            if now - self._last_esc <= DOUBLE_ESC_WINDOW:
                self._last_esc = 0.0
                self.on_double_esc()
            else:
                self._last_esc = now
        elif key == keyboard.Key.space and self._ctrl and self._alt:
            self.on_toggle_mic()
        elif self.on_pen and self._ctrl and self._alt and getattr(key, "vk", None) == VK_D:
            self.on_pen(None)

    def _release(self, key) -> None:
        if key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r):
            self._ctrl = False
        elif key in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr):
            self._alt = False
