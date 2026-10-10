"""Capture one Windows app's audio, or every app except this process.

Uses the WASAPI process-loopback API (Windows 10 2004 and later) so the
captured stream can be sent to a virtual cable and played locally at
separate levels.
"""

from __future__ import annotations

import ctypes
import os
import threading
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

import numpy as np

SAMPLE_RATE = 48000
CHANNELS = 2
SHARE_ALL_PID = 0

_AUDCLNT_STREAMFLAGS_LOOPBACK = 0x00020000
_AUDCLNT_STREAMFLAGS_EVENTCALLBACK = 0x00040000
_AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM = 0x80000000
_AUDCLNT_BUFFERFLAGS_SILENT = 0x2
_WAVE_FORMAT_PCM = 1
_VT_BLOB = 65
_CLSCTX_ALL = 23
_E_NOINTERFACE = 0x80004002
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_AUDIO_SESSION_ACTIVE = 1

_SKIP_EXES = {
    "audiodg.exe",
    "svchost.exe",
    "runtimebroker.exe",
    "shellexperiencehost.exe",
    "searchhost.exe",
    "startmenuexperiencehost.exe",
    "textinputhost.exe",
    "systemsettings.exe",
    "explorer.exe",
    "applicationframehost.exe",
    "lockapp.exe",
    "widgetboard.exe",
    "widgets.exe",
    "gamebar.exe",
    "gamebarftserver.exe",
    "dllhost.exe",
    "sihost.exe",
    "taskhostw.exe",
    "ctfmon.exe",
    "dwm.exe",
    "csrss.exe",
    "winlogon.exe",
    "fontdrvhost.exe",
    "backgroundtaskhost.exe",
    "nvidia overlay.exe",
    "nvcontainer.exe",
}


class AppAudioError(RuntimeError):
    pass


@dataclass(frozen=True)
class PlayingApp:
    pid: int
    name: str
    active: bool
    peak: float


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _WAVEFORMATEX(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _ProcessLoopbackParams(ctypes.Structure):
    _fields_ = [
        ("TargetProcessId", wintypes.DWORD),
        ("ProcessLoopbackMode", wintypes.DWORD),
    ]


class _ActivationParams(ctypes.Structure):
    _fields_ = [
        ("ActivationType", wintypes.DWORD),
        ("ProcessLoopbackParams", _ProcessLoopbackParams),
    ]


class _Blob(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.ULONG),
        ("pBlobData", ctypes.c_void_p),
    ]


class _PropVariant(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.WORD),
        ("wReserved1", wintypes.WORD),
        ("wReserved2", wintypes.WORD),
        ("wReserved3", wintypes.WORD),
        ("blob", _Blob),
    ]


def _guid(text: str) -> _GUID:
    parts = text.strip("{}").split("-")
    data4 = bytes.fromhex(parts[3] + parts[4])
    value = _GUID()
    value.Data1 = int(parts[0], 16)
    value.Data2 = int(parts[1], 16)
    value.Data3 = int(parts[2], 16)
    value.Data4 = (ctypes.c_ubyte * 8).from_buffer_copy(data4)
    return value


def _same_guid(left: _GUID, right: _GUID) -> bool:
    return (
        left.Data1 == right.Data1
        and left.Data2 == right.Data2
        and left.Data3 == right.Data3
        and bytes(left.Data4) == bytes(right.Data4)
    )


_IID_IUNKNOWN = _guid("00000000-0000-0000-C000-000000000046")
_IID_IAGILE = _guid("94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")
_IID_COMPLETION = _guid("41D949AB-9862-444A-80F6-C261334DA5EB")
_IID_AUDIO_CLIENT = _guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2")
_IID_CAPTURE_CLIENT = _guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317")
_IID_DEVICE_ENUM = _guid("A95664D2-9614-4F35-A746-DE8DB63617E6")
_CLSID_DEVICE_ENUM = _guid("BCDE0395-E52F-467C-8E3D-C4579291692E")
_IID_SESSION_MANAGER = _guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F")
_IID_SESSION_CONTROL2 = _guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D")
_IID_METER = _guid("C02216F6-8C67-4B5B-9D00-D008E73E0064")

_HRESULT = ctypes.c_long
_WINFUNCTYPE = ctypes.WINFUNCTYPE

_ole32 = ctypes.WinDLL("ole32")
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_mmdevapi = ctypes.WinDLL("mmdevapi")

_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = _HRESULT
_ole32.CoUninitialize.argtypes = []
_ole32.CoUninitialize.restype = None
_ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
_ole32.CoTaskMemFree.restype = None
_ole32.CoCreateInstance.argtypes = [
    ctypes.POINTER(_GUID),
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(_GUID),
    ctypes.POINTER(ctypes.c_void_p),
]
_ole32.CoCreateInstance.restype = _HRESULT

_kernel32.CreateEventW.argtypes = [
    ctypes.c_void_p,
    wintypes.BOOL,
    wintypes.BOOL,
    wintypes.LPCWSTR,
]
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL
_kernel32.SetEvent.argtypes = [wintypes.HANDLE]
_kernel32.SetEvent.restype = wintypes.BOOL
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL

_mmdevapi.ActivateAudioInterfaceAsync.argtypes = [
    wintypes.LPCWSTR,
    ctypes.POINTER(_GUID),
    ctypes.POINTER(_PropVariant),
    ctypes.c_void_p,
    ctypes.POINTER(ctypes.c_void_p),
]
_mmdevapi.ActivateAudioInterfaceAsync.restype = _HRESULT


def _failed(hr: int) -> bool:
    return (hr & 0xFFFFFFFF) >= 0x80000000


def _check(hr: int, message: str) -> None:
    if _failed(hr):
        raise AppAudioError(f"{message} ({hr & 0xFFFFFFFF:#010x})")


def _release(punk) -> None:
    if not punk:
        return
    vtbl = ctypes.cast(punk, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    release = _WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[2])
    release(punk)


def _query_interface(punk, iid: _GUID):
    if not punk:
        raise AppAudioError("Missing COM object.")
    vtbl = ctypes.cast(punk, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    query = _WINFUNCTYPE(
        _HRESULT,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )(vtbl[0])
    out = ctypes.c_void_p()
    hr = query(punk, ctypes.byref(iid), ctypes.byref(out))
    if _failed(hr) or not out:
        return None
    return out


def _com_call(punk, index: int, restype, argtypes):
    vtbl = ctypes.cast(punk, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    prototype = _WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return prototype(vtbl[index])


def _ensure_mta() -> bool:
    hr = _ole32.CoInitializeEx(None, 0x2)
    code = hr & 0xFFFFFFFF
    if code in (0, 1):
        return True
    if code == 0x80010106:  # already initialized as a different apartment
        return False
    _check(hr, "Could not start COM")
    return False


def process_image_path(pid: int) -> str | None:
    if pid <= 0:
        return None
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(1024)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        _kernel32.CloseHandle(handle)


def process_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if handle:
        _kernel32.CloseHandle(handle)
        return True
    return ctypes.get_last_error() == 5


def _device_enumerator():
    enumerator = ctypes.c_void_p()
    _check(
        _ole32.CoCreateInstance(
            ctypes.byref(_CLSID_DEVICE_ENUM),
            None,
            _CLSCTX_ALL,
            ctypes.byref(_IID_DEVICE_ENUM),
            ctypes.byref(enumerator),
        ),
        "Could not open the audio device list",
    )
    return enumerator


def _session_enumerator(device):
    activate = _com_call(
        device,
        3,
        _HRESULT,
        [ctypes.POINTER(_GUID), wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)],
    )
    manager = ctypes.c_void_p()
    _check(
        activate(device, ctypes.byref(_IID_SESSION_MANAGER), _CLSCTX_ALL, None, ctypes.byref(manager)),
        "Could not open audio sessions",
    )
    try:
        get_enum = _com_call(manager, 5, _HRESULT, [ctypes.POINTER(ctypes.c_void_p)])
        sessions = ctypes.c_void_p()
        _check(get_enum(manager, ctypes.byref(sessions)), "Could not list audio sessions")
        return sessions
    finally:
        _release(manager)


def _iter_sessions(sessions):
    get_count = _com_call(sessions, 3, _HRESULT, [ctypes.POINTER(ctypes.c_int)])
    get_session = _com_call(sessions, 4, _HRESULT, [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)])
    count = ctypes.c_int()
    _check(get_count(sessions, ctypes.byref(count)), "Could not count audio sessions")
    for index in range(count.value):
        control = ctypes.c_void_p()
        if _failed(get_session(sessions, index, ctypes.byref(control))):
            continue
        control2 = _query_interface(control, _IID_SESSION_CONTROL2)
        _release(control)
        if control2:
            yield control2


def _session_pid(control2) -> int | None:
    get_pid = _com_call(control2, 14, _HRESULT, [ctypes.POINTER(wintypes.DWORD)])
    pid = wintypes.DWORD()
    if _failed(get_pid(control2, ctypes.byref(pid))):
        return None
    return int(pid.value)


def _session_state(control2) -> int:
    get_state = _com_call(control2, 3, _HRESULT, [ctypes.POINTER(ctypes.c_int)])
    state = ctypes.c_int()
    if _failed(get_state(control2, ctypes.byref(state))):
        return -1
    return int(state.value)


def _session_peak(control2) -> float:
    meter = _query_interface(control2, _IID_METER)
    if not meter:
        return 0.0
    try:
        get_peak = _com_call(meter, 3, _HRESULT, [ctypes.POINTER(ctypes.c_float)])
        peak = ctypes.c_float()
        if _failed(get_peak(meter, ctypes.byref(peak))):
            return 0.0
        return float(peak.value)
    finally:
        _release(meter)


def _is_system_sounds(control2) -> bool:
    is_system = _com_call(control2, 15, _HRESULT, [])
    return is_system(control2) == 0


def _active_render_devices(enumerator):
    enum_endpoints = _com_call(
        enumerator,
        3,
        _HRESULT,
        [ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p)],
    )
    collection = ctypes.c_void_p()
    _check(
        enum_endpoints(enumerator, 0, 1, ctypes.byref(collection)),
        "Could not list playback devices",
    )
    try:
        get_count = _com_call(collection, 3, _HRESULT, [ctypes.POINTER(ctypes.c_uint)])
        item = _com_call(
            collection,
            4,
            _HRESULT,
            [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
        )
        count = ctypes.c_uint()
        _check(get_count(collection, ctypes.byref(count)), "Could not count playback devices")
        for index in range(count.value):
            device = ctypes.c_void_p()
            if _failed(item(collection, index, ctypes.byref(device))):
                continue
            yield device
    finally:
        _release(collection)


def _visible_window_apps() -> dict[int, str]:
    """Processes that own a visible window, mapped to a stable app name."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.EnumWindows.argtypes = [ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM), wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t

    found: dict[int, str] = {}

    def visit(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        if user32.GetWindow(hwnd, 4):
            return True
        style = user32.GetWindowLongPtrW(hwnd, -20)
        if style & 0x80 and not style & 0x40000:
            return True
        if user32.GetWindowTextLengthW(hwnd) <= 0:
            return True
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        process_id = int(pid.value)
        if process_id <= 0 or process_id in found or process_id == os.getpid():
            return True
        image = process_image_path(process_id)
        if not image:
            return True
        exe = Path(image).name
        if exe.lower() in _SKIP_EXES:
            return True
        found[process_id] = Path(image).stem or exe
        return True

    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(visit)
    user32.EnumWindows(callback, 0)
    return found


def list_playing_apps() -> list[PlayingApp]:
    """Open apps, with a mark on any that are currently playing audio."""
    com_ready = _ensure_mta()
    enumerator = None
    by_pid: dict[int, PlayingApp] = {}
    own_pid = os.getpid()
    try:
        enumerator = _device_enumerator()
        for device in _active_render_devices(enumerator):
            sessions = None
            try:
                sessions = _session_enumerator(device)
                for control in _iter_sessions(sessions):
                    try:
                        if _is_system_sounds(control):
                            continue
                        pid = _session_pid(control)
                        if pid is None or pid <= 0 or pid == own_pid:
                            continue
                        image = process_image_path(pid)
                        if not image:
                            continue
                        exe = Path(image).name
                        if exe.lower() in _SKIP_EXES:
                            continue
                        display = Path(image).stem or exe
                        state = _session_state(control)
                        peak = _session_peak(control)
                        active = state == _AUDIO_SESSION_ACTIVE or peak > 0.01
                        current = by_pid.get(pid)
                        if current is None or (active and not current.active) or peak > current.peak:
                            by_pid[pid] = PlayingApp(
                                pid=pid,
                                name=display,
                                active=active,
                                peak=peak,
                            )
                    finally:
                        _release(control)
            except AppAudioError:
                continue
            finally:
                _release(sessions)
                _release(device)
    except AppAudioError:
        by_pid.clear()
    finally:
        _release(enumerator)
        if com_ready:
            _ole32.CoUninitialize()

    windows = _visible_window_apps()
    for pid, name in windows.items():
        if pid not in by_pid:
            by_pid[pid] = PlayingApp(pid=pid, name=name, active=False, peak=0.0)
    # Keep apps that are open on screen, and apps that are playing even with no window.
    by_pid = {
        pid: app
        for pid, app in by_pid.items()
        if app.active or pid in windows
    }

    grouped: dict[str, list[PlayingApp]] = {}
    for app in by_pid.values():
        grouped.setdefault(app.name.casefold(), []).append(app)

    chosen: list[PlayingApp] = []
    for same_name in grouped.values():
        playing = [app for app in same_name if app.active]
        if playing:
            chosen.append(max(playing, key=lambda app: app.peak))
            continue
        visible = [app for app in same_name if app.pid in windows]
        pool = visible or same_name
        chosen.append(min(pool, key=lambda app: app.pid))
    chosen.sort(key=lambda app: (not app.active, app.name.lower()))
    return chosen


class _PcmRing:
    def __init__(self, capacity: int) -> None:
        self._data = np.zeros((capacity, CHANNELS), dtype=np.float32)
        self._capacity = capacity
        self._read = 0
        self._write = 0
        self._count = 0
        self._lock = threading.Lock()

    def write(self, frames: np.ndarray) -> None:
        if frames.size == 0:
            return
        with self._lock:
            count = frames.shape[0]
            if count >= self._capacity:
                frames = frames[-self._capacity :]
                count = frames.shape[0]
                self._read = 0
                self._write = 0
                self._count = 0
            free = self._capacity - self._count
            if count > free:
                drop = count - free
                self._read = (self._read + drop) % self._capacity
                self._count -= drop
            first = min(count, self._capacity - self._write)
            self._data[self._write : self._write + first] = frames[:first]
            rest = count - first
            if rest:
                self._data[:rest] = frames[first:]
            self._write = (self._write + count) % self._capacity
            self._count += count

    def read(self, count: int) -> np.ndarray:
        out = np.zeros((count, CHANNELS), dtype=np.float32)
        with self._lock:
            take = min(count, self._count)
            if take:
                first = min(take, self._capacity - self._read)
                out[:first] = self._data[self._read : self._read + first]
                rest = take - first
                if rest:
                    out[first:take] = self._data[:rest]
                self._read = (self._read + take) % self._capacity
                self._count -= take
        return out


class _RateConverter:
    def __init__(self, source_rate: int, target_rate: int) -> None:
        self._source_rate = source_rate
        self._target_rate = target_rate
        self._carry = np.zeros((0, CHANNELS), dtype=np.float32)

    def push(self, frames: np.ndarray) -> np.ndarray:
        if frames.size == 0:
            return frames
        if self._source_rate == self._target_rate:
            return frames
        audio = frames if self._carry.size == 0 else np.concatenate((self._carry, frames), axis=0)
        available = audio.shape[0]
        if available < 2:
            self._carry = audio
            return np.zeros((0, CHANNELS), dtype=np.float32)
        produced = int((available - 1) * self._target_rate / self._source_rate)
        if produced <= 0:
            self._carry = audio
            return np.zeros((0, CHANNELS), dtype=np.float32)
        consumed = produced * self._source_rate / self._target_rate
        positions = np.linspace(0.0, consumed, produced, endpoint=False)
        left = np.floor(positions).astype(np.int32)
        left = np.clip(left, 0, available - 2)
        fraction = (positions - left).astype(np.float32)[:, None]
        mixed = audio[left] * (1.0 - fraction) + audio[left + 1] * fraction
        self._carry = audio[int(consumed) :]
        return mixed.astype(np.float32, copy=False)


def _pcm16_stereo(data_ptr, frames: int) -> np.ndarray:
    count = frames * 2
    raw = np.ctypeslib.as_array(
        ctypes.cast(data_ptr, ctypes.POINTER(ctypes.c_int16)),
        shape=(count,),
    )
    audio = raw.astype(np.float32).reshape(frames, 2) / 32768.0
    return np.ascontiguousarray(audio)


class _CompletionObject(ctypes.Structure):
    _fields_ = [("lpVtbl", ctypes.POINTER(ctypes.c_void_p))]


class _ActivateHandler:
    def __init__(self) -> None:
        self.event = threading.Event()
        self.client = ctypes.c_void_p()
        self.error = ""
        self._refs = 1

        def query_interface(this, riid, ppv):
            try:
                target = riid.contents
                if _same_guid(target, _IID_IUNKNOWN) or _same_guid(target, _IID_COMPLETION) or _same_guid(target, _IID_IAGILE):
                    ppv[0] = this
                    self._refs += 1
                    return 0
            except Exception:
                pass
            ppv[0] = None
            return ctypes.c_long(_E_NOINTERFACE).value

        def add_ref(this):
            self._refs += 1
            return self._refs

        def release(this):
            self._refs = max(0, self._refs - 1)
            return self._refs

        def activate_completed(this, operation):
            try:
                get_result = _com_call(
                    operation,
                    3,
                    _HRESULT,
                    [ctypes.POINTER(_HRESULT), ctypes.POINTER(ctypes.c_void_p)],
                )
                activate_hr = _HRESULT()
                punk = ctypes.c_void_p()
                hr = get_result(operation, ctypes.byref(activate_hr), ctypes.byref(punk))
                if _failed(hr):
                    self.error = f"App audio activation failed ({hr & 0xFFFFFFFF:#010x})"
                elif _failed(activate_hr.value):
                    self.error = f"App audio activation failed ({activate_hr.value & 0xFFFFFFFF:#010x})"
                elif not punk:
                    self.error = "App audio activation returned no client."
                else:
                    self.client = punk
            except Exception as exc:
                self.error = str(exc)
            finally:
                self.event.set()
            return 0

        query_cb = _WINFUNCTYPE(
            _HRESULT,
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        )(query_interface)
        add_cb = _WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(add_ref)
        release_cb = _WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(release)
        done_cb = _WINFUNCTYPE(_HRESULT, ctypes.c_void_p, ctypes.c_void_p)(activate_completed)
        self._callbacks = (query_cb, add_cb, release_cb, done_cb)

        vtable = (ctypes.c_void_p * 4)(
            ctypes.cast(query_cb, ctypes.c_void_p),
            ctypes.cast(add_cb, ctypes.c_void_p),
            ctypes.cast(release_cb, ctypes.c_void_p),
            ctypes.cast(done_cb, ctypes.c_void_p),
        )
        self._vtable = vtable
        self._object = _CompletionObject(ctypes.cast(vtable, ctypes.POINTER(ctypes.c_void_p)))
        self._object_ptr = ctypes.pointer(self._object)

    @property
    def pointer(self) -> ctypes.c_void_p:
        return ctypes.cast(self._object_ptr, ctypes.c_void_p)


class AppAudioTap:
    """Live float32 stereo tap of one process tree, or of every other process."""

    def __init__(self, pid: int, *, include_process: bool) -> None:
        self.pid = pid
        self.include_process = include_process
        self.ended_reason = ""
        self._ring = _PcmRing(SAMPLE_RATE // 4)
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._error = ""
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._ready.clear()
        self._error = ""
        self.ended_reason = ""
        self._thread = threading.Thread(target=self._run, name="app-audio", daemon=True)
        self._thread.start()
        if not self._ready.wait(5):
            self.stop()
            raise AppAudioError("Timed out while opening app audio.")
        if self._error:
            error = self._error
            self.stop()
            raise AppAudioError(error)

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)
            self._thread = None

    def read(self, frames: int) -> np.ndarray:
        return self._ring.read(frames)

    def _run(self) -> None:
        com_ready = False
        client = ctypes.c_void_p()
        capture = ctypes.c_void_p()
        operation = ctypes.c_void_p()
        event = None
        handler: _ActivateHandler | None = None
        try:
            com_ready = _ensure_mta()
            handler = _ActivateHandler()
            params = _ActivationParams()
            params.ActivationType = 1
            params.ProcessLoopbackParams.TargetProcessId = self.pid
            params.ProcessLoopbackParams.ProcessLoopbackMode = 0 if self.include_process else 1
            variant = _PropVariant()
            variant.vt = _VT_BLOB
            variant.blob.cbSize = ctypes.sizeof(params)
            variant.blob.pBlobData = ctypes.addressof(params)
            iid = _IID_AUDIO_CLIENT
            hr = _mmdevapi.ActivateAudioInterfaceAsync(
                "VAD\\Process_Loopback",
                ctypes.byref(iid),
                ctypes.byref(variant),
                handler.pointer,
                ctypes.byref(operation),
            )
            if _failed(hr):
                raise AppAudioError(f"Could not open app audio ({hr & 0xFFFFFFFF:#010x})")
            if not handler.event.wait(4):
                raise AppAudioError("App audio capture did not start.")
            if handler.error:
                raise AppAudioError(handler.error)
            client = handler.client

            sample_rate = SAMPLE_RATE
            fmt = _WAVEFORMATEX()
            fmt.wFormatTag = _WAVE_FORMAT_PCM
            fmt.nChannels = 2
            fmt.nSamplesPerSec = sample_rate
            fmt.wBitsPerSample = 16
            fmt.nBlockAlign = 4
            fmt.nAvgBytesPerSec = sample_rate * 4
            fmt.cbSize = 0
            initialize = _com_call(
                client,
                3,
                _HRESULT,
                [
                    ctypes.c_int,
                    wintypes.DWORD,
                    ctypes.c_int64,
                    ctypes.c_int64,
                    ctypes.POINTER(_WAVEFORMATEX),
                    ctypes.c_void_p,
                ],
            )
            flags = (
                _AUDCLNT_STREAMFLAGS_LOOPBACK
                | _AUDCLNT_STREAMFLAGS_EVENTCALLBACK
                | _AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM
            )
            hr = initialize(client, 0, flags, 0, 0, ctypes.byref(fmt), None)
            if _failed(hr):
                sample_rate = 44100
                fmt.nSamplesPerSec = sample_rate
                fmt.nAvgBytesPerSec = sample_rate * 4
                hr = initialize(client, 0, flags, 0, 0, ctypes.byref(fmt), None)
            _check(hr, "Could not start app audio capture")

            get_service = _com_call(
                client,
                14,
                _HRESULT,
                [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
            )
            _check(
                get_service(client, ctypes.byref(_IID_CAPTURE_CLIENT), ctypes.byref(capture)),
                "Could not read app audio",
            )
            event = _kernel32.CreateEventW(None, False, False, None)
            if not event:
                raise AppAudioError("Could not create the capture event.")
            set_event = _com_call(client, 13, _HRESULT, [wintypes.HANDLE])
            _check(set_event(client, event), "Could not arm app audio capture")
            start = _com_call(client, 10, _HRESULT, [])
            _check(start(client), "Could not start app audio capture")
            self._ready.set()
            converter = _RateConverter(sample_rate, SAMPLE_RATE)
            get_packet = _com_call(capture, 5, _HRESULT, [ctypes.POINTER(wintypes.UINT)])
            get_buffer = _com_call(
                capture,
                3,
                _HRESULT,
                [
                    ctypes.POINTER(ctypes.c_void_p),
                    ctypes.POINTER(wintypes.UINT),
                    ctypes.POINTER(wintypes.DWORD),
                    ctypes.POINTER(ctypes.c_uint64),
                    ctypes.POINTER(ctypes.c_uint64),
                ],
            )
            release_buffer = _com_call(capture, 4, _HRESULT, [wintypes.UINT])
            watched = self.include_process
            while not self._stop.is_set():
                _kernel32.WaitForSingleObject(event, 200)
                if watched and not process_alive(self.pid):
                    self.ended_reason = "That app closed."
                    break
                while not self._stop.is_set():
                    packet = wintypes.UINT()
                    if _failed(get_packet(capture, ctypes.byref(packet))) or packet.value == 0:
                        break
                    data = ctypes.c_void_p()
                    frames = wintypes.UINT()
                    flags = wintypes.DWORD()
                    position = ctypes.c_uint64()
                    qpc = ctypes.c_uint64()
                    if _failed(
                        get_buffer(
                            capture,
                            ctypes.byref(data),
                            ctypes.byref(frames),
                            ctypes.byref(flags),
                            ctypes.byref(position),
                            ctypes.byref(qpc),
                        )
                    ):
                        break
                    try:
                        count = int(frames.value)
                        if count <= 0:
                            continue
                        if flags.value & _AUDCLNT_BUFFERFLAGS_SILENT or not data:
                            chunk = np.zeros((count, CHANNELS), dtype=np.float32)
                        else:
                            chunk = _pcm16_stereo(data, count)
                        self._ring.write(converter.push(chunk))
                    finally:
                        release_buffer(capture, frames)
            stop = _com_call(client, 11, _HRESULT, [])
            stop(client)
        except Exception as exc:
            self._error = str(exc)
            self._ready.set()
        finally:
            _release(capture)
            _release(client)
            _release(operation)
            if event:
                _kernel32.CloseHandle(event)
            if com_ready:
                _ole32.CoUninitialize()
            self._ready.set()


# Silence unused import if a future edit drops the helper. The volume snapshot
# type is part of the restore path used by the engine.
__all__ = [
    "SHARE_ALL_PID",
    "AppAudioError",
    "AppAudioTap",
    "PlayingApp",
    "list_playing_apps",
    "process_alive",
]
