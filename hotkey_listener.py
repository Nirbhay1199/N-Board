"""Global hotkey listener for Windows."""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
from ctypes import wintypes

if sys.platform != "win32":
    raise RuntimeError("Global hotkeys are only supported on Windows.")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012
VK_V = 0x56
VK_F9 = 0x78
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
LLKHF_UP = 0x80

_VK_TO_LABEL: dict[int, str] = {}
_LABEL_TO_VK: dict[str, int] = {}


def _register(label: str, vk: int) -> None:
    _VK_TO_LABEL[vk] = label
    _LABEL_TO_VK[label] = vk


for _char in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    _register(_char, ord(_char))

_register("Space", 0x20)
for _i in range(1, 13):
    _register(f"F{_i}", 0x6F + _i)
for _digit in "0123456789":
    _register(_digit, ord(_digit))

# Keys that should not be assignable as hotkeys.
_BLOCKED_VK = {VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN, 0x10}  # Shift


def vk_to_label(vk_code: int) -> str:
    return _VK_TO_LABEL.get(vk_code, f"Key 0x{vk_code:02X}")


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wintypes.DWORD),
        ("scanCode", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


LowLevelKeyboardProc = ctypes.CFUNCTYPE(ctypes.c_long, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int,
    LowLevelKeyboardProc,
    wintypes.HINSTANCE,
    wintypes.DWORD,
]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = ctypes.c_long
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int


def _modifier_keys_down() -> bool:
    return bool(
        user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
        or user32.GetAsyncKeyState(VK_MENU) & 0x8000
        or user32.GetAsyncKeyState(VK_LWIN) & 0x8000
        or user32.GetAsyncKeyState(VK_RWIN) & 0x8000
    )


class HotkeyListener:
    """Queue-based global key listener. Poll events on the main/UI thread."""

    def __init__(self, play_vk: int = VK_V, record_vk: int | None = VK_F9):
        self._play_vk = play_vk
        self._record_vk = record_vk
        self._play_held = False
        self._record_held = False
        self._hook: wintypes.HHOOK | None = None
        self._thread: threading.Thread | None = None
        self._thread_id: int | None = None
        self._stop = threading.Event()
        self._events: queue.SimpleQueue[str] = queue.SimpleQueue()
        self._proc = LowLevelKeyboardProc(self._hook_proc)
        self._capturing = False
        self._capture_target = "play"
        self.installed = False
        self.error: str | None = None

    @property
    def vk_code(self) -> int:
        return self._play_vk

    @property
    def record_vk_code(self) -> int | None:
        return self._record_vk

    def _hook_proc(self, nCode: int, wParam: wintypes.WPARAM, lParam: wintypes.LPARAM) -> int:
        if nCode >= 0:
            kb = ctypes.cast(lParam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            is_up = bool(kb.flags & LLKHF_UP)
            is_down = wParam in (WM_KEYDOWN, WM_SYSKEYDOWN) and not is_up

            if self._capturing and is_down:
                if kb.vkCode == 0x1B:
                    self._capturing = False
                    self._events.put(f"capture:{self._capture_target}:cancel")
                elif kb.vkCode not in _BLOCKED_VK and not _modifier_keys_down():
                    self._capturing = False
                    self._events.put(f"capture:{self._capture_target}:{kb.vkCode}")
            elif kb.vkCode == self._play_vk and not _modifier_keys_down():
                if is_down:
                    if not self._play_held:
                        self._play_held = True
                        self._events.put("play:press")
                elif wParam in (WM_KEYUP, WM_SYSKEYUP) or is_up:
                    if self._play_held:
                        self._play_held = False
                        self._events.put("play:release")
            elif self._record_vk and kb.vkCode == self._record_vk and not _modifier_keys_down():
                if is_down:
                    if not self._record_held:
                        self._record_held = True
                        self._events.put("record:press")
                elif wParam in (WM_KEYUP, WM_SYSKEYUP) or is_up:
                    if self._record_held:
                        self._record_held = False
                        self._events.put("record:release")

        hook = self._hook if self._hook is not None else wintypes.HHOOK(0)
        return user32.CallNextHookEx(hook, nCode, wParam, lParam)

    def begin_capture(self, target: str = "play") -> None:
        self._capture_target = target
        self._capturing = True
        self._play_held = False
        self._record_held = False
        self._clear_events()

    def cancel_capture(self) -> None:
        self._capturing = False

    @property
    def capturing(self) -> bool:
        return self._capturing

    def poll(self) -> list[str]:
        events: list[str] = []
        while True:
            try:
                events.append(self._events.get_nowait())
            except queue.Empty:
                break
        return events

    def _clear_events(self) -> None:
        while True:
            try:
                self._events.get_nowait()
            except queue.Empty:
                break

    def start(self) -> bool:
        if self._thread and self._thread.is_alive() and self.installed:
            return True
        self._stop.clear()
        self.error = None
        self.installed = False
        self._thread = threading.Thread(target=self._run, name="HotkeyListener", daemon=True)
        self._thread.start()
        self._thread.join(timeout=1.0)
        return self.installed

    def set_vk_code(self, vk_code: int) -> None:
        self._play_vk = vk_code
        self._play_held = False
        self._clear_events()

    def set_record_vk_code(self, vk_code: int | None) -> None:
        self._record_vk = vk_code
        self._record_held = False
        self._clear_events()

    def _run(self) -> None:
        self._thread_id = kernel32.GetCurrentThreadId()
        self._hook = user32.SetWindowsHookExW(WH_KEYBOARD_LL, self._proc, wintypes.HINSTANCE(0), 0)
        if not self._hook:
            self.error = f"SetWindowsHookEx failed (error {kernel32.GetLastError()})"
            self._thread_id = None
            return

        self.installed = True
        msg = wintypes.MSG()
        while not self._stop.is_set():
            result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if result == 0 or result == -1:
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
        self._hook = None
        self._thread_id = None
        self.installed = False

    def stop(self) -> None:
        self._stop.set()
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        if self._thread:
            self._thread.join(timeout=2.0)
            self._thread = None


HoldHotkeyListener = HotkeyListener
