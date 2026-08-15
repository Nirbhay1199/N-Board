"""Ensure only one N board window runs; focus it when launched again."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Callable

if sys.platform == "win32":
    _kernel32 = ctypes.windll.kernel32
    _user32 = ctypes.windll.user32
else:
    _kernel32 = None
    _user32 = None

MUTEX_NAME = "Local\\NBoard_SingleInstance"
EVENT_NAME = "Local\\NBoard_ShowWindow"
WINDOW_TITLE = "N board"
ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
INFINITE = 0xFFFFFFFF
SW_RESTORE = 9


def _signal_existing_instance() -> bool:
    for _ in range(30):
        event = _kernel32.OpenEventW(EVENT_MODIFY_STATE, False, EVENT_NAME)
        if event:
            _kernel32.SetEvent(event)
            _kernel32.CloseHandle(event)
            return True
        time.sleep(0.05)

    hwnd = _user32.FindWindowW(None, WINDOW_TITLE)
    if hwnd:
        _user32.ShowWindow(hwnd, SW_RESTORE)
        _user32.SetForegroundWindow(hwnd)
        return True
    return False


class SingleInstanceGuard:
    """Hold a mutex; wake the main window when another instance starts."""

    def __init__(self, on_activate: Callable[[], None]) -> None:
        self._on_activate = on_activate
        self._mutex = None
        self._event = None
        self._thread: threading.Thread | None = None

        if _kernel32 is None:
            return

        self._mutex = _kernel32.CreateMutexW(None, True, MUTEX_NAME)
        if _kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
            _signal_existing_instance()
            sys.exit(0)

        self._event = _kernel32.CreateEventW(None, True, False, EVENT_NAME)
        self._thread = threading.Thread(target=self._wait_loop, daemon=True)
        self._thread.start()

    def _wait_loop(self) -> None:
        while True:
            _kernel32.WaitForSingleObject(self._event, INFINITE)
            _kernel32.ResetEvent(self._event)
            self._on_activate()


def enforce_single_instance(on_activate: Callable[[], None]) -> SingleInstanceGuard | None:
    if sys.platform != "win32":
        return None
    return SingleInstanceGuard(on_activate)
