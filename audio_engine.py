"""Multi-source soundboard audio engine with mic mixing for virtual cable output."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
import wave
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Callable

import numpy as np
import sounddevice as sd
import yt_dlp

from app_audio import SHARE_ALL_PID, AppAudioTap

SAMPLE_RATE = 48000
CHANNELS = 2
BLOCK = 1024
DEFAULT_YT_GAIN = 0.8
DEFAULT_MIC_GAIN = 1.0
MAX_RECORD_SECONDS = 120
RECORD_BLOCK = 1024


def _hidden_popen_kwargs() -> dict:
    kwargs: dict = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return kwargs


def get_ffmpeg_path() -> str:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys._MEIPASS) / "ffmpeg" / "ffmpeg.exe")
    candidates.append(Path(__file__).resolve().parent / "vendor" / "ffmpeg" / "ffmpeg.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return "ffmpeg"


def get_deno_path() -> str | None:
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        meipass = Path(sys._MEIPASS)
        candidates.append(meipass / "deno" / "deno.exe")
        candidates.append(meipass / "deno.exe")
        candidates.append(Path(sys.executable).resolve().parent / "deno.exe")
    candidates.append(Path(__file__).resolve().parent / "vendor" / "deno" / "deno.exe")
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("deno")


def _ydl_js_opts() -> dict:
    """YouTube needs an external JS runtime plus EJS solver scripts."""
    runtimes: dict[str, dict] = {}
    deno = get_deno_path()
    if deno:
        runtimes["deno"] = {"path": deno}
    node = shutil.which("node")
    if node:
        runtimes["node"] = {"path": node}
    opts: dict = {
        "quiet": True,
        "noplaylist": True,
        "noprogress": True,
        "remote_components": ["ejs:github"],
    }
    if runtimes:
        opts["js_runtimes"] = runtimes
    return opts


# Browser whose YouTube cookies last succeeded. None until a sign-in wall is cleared.
_youtube_cookie_browser: str | None = None


def _installed_cookie_browsers() -> list[str]:
    """Browsers yt-dlp can read cookies from, in the order to try on Windows."""
    local = Path(os.environ.get("LOCALAPPDATA", ""))
    roaming = Path(os.environ.get("APPDATA", ""))
    candidates = (
        ("edge", local / "Microsoft" / "Edge" / "User Data"),
        ("chrome", local / "Google" / "Chrome" / "User Data"),
        ("brave", local / "BraveSoftware" / "Brave-Browser" / "User Data"),
        ("chromium", local / "Chromium" / "User Data"),
        ("vivaldi", local / "Vivaldi" / "User Data"),
        ("opera", roaming / "Opera Software" / "Opera Stable"),
        ("firefox", roaming / "Mozilla" / "Firefox"),
    )
    return [name for name, path in candidates if path.is_dir()]


def _is_youtube_auth_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(
        marker in text
        for marker in (
            "sign in to confirm",
            "not a bot",
            "cookies-from-browser",
            "login details are needed",
        )
    )


def _is_cookie_read_error(exc: BaseException) -> bool:
    text = str(exc).lower()
    if _is_youtube_auth_error(exc):
        return False
    return any(marker in text for marker in ("cookie", "decrypt", "dpapi"))


def _copy_shared_read(src: str, dst: str) -> None:
    """Copy a file another process still has open, such as a browser cookie database."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    invalid = wintypes.HANDLE(-1).value
    handle = kernel32.CreateFileW(src, 0x80000000, 0x1 | 0x2 | 0x4, None, 3, 0x80, None)
    if handle == invalid or not handle:
        raise OSError(ctypes.get_last_error(), f"Could not read {src}")
    try:
        with open(dst, "wb") as out:
            while True:
                buf = ctypes.create_string_buffer(1024 * 1024)
                read = wintypes.DWORD()
                if not kernel32.ReadFile(handle, buf, len(buf), ctypes.byref(read), None):
                    raise OSError(ctypes.get_last_error(), f"Could not read {src}")
                if read.value == 0:
                    break
                out.write(buf.raw[: read.value])
    finally:
        kernel32.CloseHandle(handle)


_locked_cookie_copy_installed = False


def _enable_locked_cookie_copy() -> None:
    """Let yt-dlp read a Chromium cookie database while that browser is still open."""
    global _locked_cookie_copy_installed
    if _locked_cookie_copy_installed or sys.platform != "win32":
        return

    import sqlite3

    import yt_dlp.cookies as cookies

    original = cookies._open_database_copy

    def _open_database_copy(database_path, tmpdir):
        try:
            return original(database_path, tmpdir)
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if getattr(exc, "errno", None) != 13 and winerror not in (5, 32, 33):
                raise
        database_copy_path = os.path.join(tmpdir, "temporary.sqlite")
        _copy_shared_read(database_path, database_copy_path)
        for suffix in ("-wal", "-shm"):
            sidecar = f"{database_path}{suffix}"
            if os.path.exists(sidecar):
                try:
                    _copy_shared_read(sidecar, database_copy_path + suffix)
                except OSError:
                    pass
        connection = sqlite3.connect(database_copy_path)
        return connection.cursor()

    cookies._open_database_copy = _open_database_copy
    _locked_cookie_copy_installed = True


def _extract_youtube_info(source: str, **extra: object) -> dict:
    """Resolve a YouTube URL. Retry with local browser cookies if YouTube demands a sign-in."""
    global _youtube_cookie_browser
    _enable_locked_cookie_copy()

    order: list[str | None] = []
    if _youtube_cookie_browser:
        order.append(_youtube_cookie_browser)
    order.append(None)

    tried: set[str | None] = set()
    auth_failure = False
    last_exc: Exception | None = None
    index = 0
    while index < len(order):
        browser = order[index]
        index += 1
        if browser in tried:
            continue
        tried.add(browser)

        opts = _ydl_js_opts()
        opts.update(extra)
        if browser:
            opts["cookiesfrombrowser"] = (browser,)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(source, download=False)
            if not info:
                raise RuntimeError("YouTube returned no audio for this link.")
            if browser:
                _youtube_cookie_browser = browser
            return info
        except Exception as exc:
            last_exc = exc
            if _is_youtube_auth_error(exc):
                auth_failure = True
                if browser == _youtube_cookie_browser:
                    _youtube_cookie_browser = None
                for name in _installed_cookie_browsers():
                    if name not in tried and name not in order:
                        order.append(name)
                continue
            if browser is not None and _is_cookie_read_error(exc):
                continue
            raise

    if auth_failure:
        raise RuntimeError(
            "YouTube asked you to sign in. Open YouTube in Microsoft Edge or Chrome, "
            "sign in, then try this sound again."
        ) from last_exc
    if last_exc:
        raise last_exc
    raise RuntimeError("YouTube returned no audio for this link.")


class SourceType(str, Enum):
    FILE = "file"
    YOUTUBE = "youtube"


@dataclass
class SoundSource:
    name: str
    source: str
    source_type: SourceType = SourceType.FILE
    volume: float = 1.0
    start_time: float | None = None
    end_time: float | None = None
    id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])


def parse_timestamp(value: str) -> float | None:
    value = value.strip()
    if not value:
        return None
    try:
        if ":" in value:
            parts = [float(part) for part in value.split(":")]
            if len(parts) == 2:
                minutes, seconds = parts
                return minutes * 60 + seconds
            if len(parts) == 3:
                hours, minutes, seconds = parts
                return hours * 3600 + minutes * 60 + seconds
            raise ValueError("too many colons")
        seconds = float(value)
        if seconds < 0:
            raise ValueError("negative time")
        return seconds
    except ValueError as exc:
        raise ValueError(f"Invalid timestamp: {value!r}") from exc


def format_timestamp(seconds: float | None) -> str:
    if seconds is None:
        return ""
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    if minutes:
        return f"{minutes}:{secs:02d}"
    return str(secs)


def probe_media_duration(source: str, source_type: SourceType) -> float | None:
    """Return media length in seconds, or None if it cannot be read."""
    if not source.strip():
        return None
    try:
        if source_type == SourceType.FILE:
            path = Path(source).expanduser()
            if not path.is_file():
                return None
            kwargs: dict = {"capture_output": True, "text": True}
            if sys.platform == "win32":
                kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            result = subprocess.run(
                [get_ffmpeg_path(), "-nostdin", "-i", str(path)],
                **kwargs,
            )
            text = f"{result.stderr or ''}{result.stdout or ''}"
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
            if not match:
                return None
            hours, minutes, seconds = match.groups()
            return int(hours) * 3600 + int(minutes) * 60 + float(seconds)

        info = _extract_youtube_info(source, skip_download=True)
        duration = info.get("duration") if info else None
        return float(duration) if duration else None
    except Exception:
        return None


def save_wav_mono(path: Path, samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clipped = np.clip(samples.astype(np.float32), -1.0, 1.0)
    pcm = (clipped * 32767).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


def _wasapi_hostapi_ids() -> set[int]:
    return {
        i for i, hostapi in enumerate(sd.query_hostapis())
        if "wasapi" in hostapi["name"].lower()
    }


def _is_wasapi_device(index: int) -> bool:
    return sd.query_devices(index)["hostapi"] in _wasapi_hostapi_ids()


def _wasapi_equivalent(index: int | None) -> int | None:
    if index is None:
        return None
    if _is_wasapi_device(index):
        return index

    name = sd.query_devices(index)["name"].lower()
    for device_index, device in enumerate(sd.query_devices()):
        if not _is_wasapi_device(device_index):
            continue
        device_name = device["name"].lower()
        if device_name == name or name in device_name or device_name in name:
            return device_index
    return None


def _wasapi_settings() -> sd.WasapiSettings:
    return sd.WasapiSettings(exclusive=False, auto_convert=True)


def _stream_extra_settings(device_index: int) -> sd.WasapiSettings | None:
    if _is_wasapi_device(device_index):
        return _wasapi_settings()
    return None


def _same_hostapi(device_a: int, device_b: int) -> bool:
    return sd.query_devices(device_a)["hostapi"] == sd.query_devices(device_b)["hostapi"]


def find_mic_device(preferred: int | None = None, hostapi: int | None = None) -> int:
    if preferred is not None:
        info = sd.query_devices(preferred)
        if info["max_input_channels"] > 0 and (hostapi is None or info["hostapi"] == hostapi):
            return preferred

    wasapi_ids = _wasapi_hostapi_ids()
    candidates: list[tuple[int, int]] = []

    for index, device in enumerate(sd.query_devices()):
        if device["max_input_channels"] == 0:
            continue
        if hostapi is not None and device["hostapi"] != hostapi:
            continue

        name = device["name"].lower()
        if any(skip in name for skip in ("cable", "vb-audio", "stereo mix", "sound mapper")):
            continue
        if not any(keyword in name for keyword in ("microphone", "mic", "headset")):
            continue

        score = 1
        if "headset" in name:
            score = 4
        elif "microphone" in name or " mic" in name:
            score = 3
        if device["hostapi"] in wasapi_ids:
            score += 2
        candidates.append((score, index))

    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][1]

    if hostapi is not None:
        for index, device in enumerate(sd.query_devices()):
            if device["max_input_channels"] > 0 and device["hostapi"] == hostapi:
                return index

    default = sd.query_devices(kind="input")
    return int(default["index"])


def find_vb_cable_output(preferred: int | None = None, hostapi: int | None = None) -> int | None:
    if preferred is not None:
        info = sd.query_devices(preferred)
        if info["max_output_channels"] > 0 and (hostapi is None or info["hostapi"] == hostapi):
            return preferred

    wasapi_ids = _wasapi_hostapi_ids()
    candidates: list[tuple[int, int]] = []

    for index, device in enumerate(sd.query_devices()):
        if device["max_output_channels"] == 0:
            continue
        if hostapi is not None and device["hostapi"] != hostapi:
            continue

        name = device["name"].lower()
        if not any(marker in name for marker in ("cable", "vb-audio")):
            continue

        score = 1
        if "cable input" in name:
            score += 4
        elif "cable in" in name:
            score += 3
        if device["hostapi"] in wasapi_ids:
            score += 5
        candidates.append((score, index))

    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][1]
    return None


def find_listen_device(preferred: int | None = None, exclude: int | None = None) -> int | None:
    preferred = _wasapi_equivalent(preferred)
    exclude = _wasapi_equivalent(exclude)

    if preferred is not None:
        info = sd.query_devices(preferred)
        if info["max_output_channels"] > 0:
            name = info["name"].lower()
            if not any(marker in name for marker in ("cable", "vb-audio")):
                if exclude is None or preferred != exclude:
                    return preferred

    wasapi_ids = _wasapi_hostapi_ids()
    default = sd.query_devices(kind="output")
    default_idx = _wasapi_equivalent(int(default["index"])) or int(default["index"])
    candidates: list[tuple[int, int]] = []

    for index, device in enumerate(sd.query_devices()):
        if device["max_output_channels"] == 0:
            continue
        if exclude is not None and index == exclude:
            continue

        name = device["name"].lower()
        if any(marker in name for marker in ("cable", "vb-audio")):
            continue

        score = 1
        if index == default_idx:
            score += 10
        if any(keyword in name for keyword in ("headphone", "headset", "speaker", "realtek")):
            score += 3
        if device["hostapi"] in wasapi_ids:
            score += 5
        candidates.append((score, index))

    if candidates:
        candidates.sort(reverse=True)
        return candidates[0][1]
    return None


def find_compatible_devices(
    mic_preferred: int | None = None,
    output_preferred: int | None = None,
) -> tuple[int, int]:
    mic_preferred = _wasapi_equivalent(mic_preferred)
    output_preferred = _wasapi_equivalent(output_preferred)

    if (
        mic_preferred is not None
        and output_preferred is not None
        and _same_hostapi(mic_preferred, output_preferred)
    ):
        return mic_preferred, output_preferred

    for hostapi_id in sorted(_wasapi_hostapi_ids(), reverse=True):
        out = find_vb_cable_output(output_preferred, hostapi=hostapi_id)
        if out is None:
            continue
        mic = find_mic_device(mic_preferred, hostapi=sd.query_devices(out)["hostapi"])
        if _same_hostapi(mic, out):
            return mic, out

    mic = find_mic_device(mic_preferred)
    out = find_vb_cable_output(output_preferred, hostapi=sd.query_devices(mic)["hostapi"])
    if out is not None:
        return mic, out

    default_out = int(sd.query_devices(kind="output")["index"])
    default_out = _wasapi_equivalent(default_out) or default_out
    mic = find_mic_device(mic_preferred, hostapi=sd.query_devices(default_out)["hostapi"])
    return mic, default_out


def resolve_default_devices() -> tuple[int, int, int | None]:
    """Prefer VB-Cable output with a matching mic and a listen device."""
    out = find_vb_cable_output()
    if out is not None:
        hostapi = sd.query_devices(out)["hostapi"]
        mic = find_mic_device(hostapi=hostapi)
        if _same_hostapi(mic, out):
            listen = find_listen_device(exclude=out)
            return mic, out, listen

    mic, out = find_compatible_devices(None, out)
    listen = find_listen_device(exclude=out)
    return mic, out, listen


def list_input_devices() -> list[tuple[int, str]]:
    devices = [
        (i, d["name"])
        for i, d in enumerate(sd.query_devices())
        if d["max_input_channels"] > 0
    ]
    wasapi = [(i, name) for i, name in devices if _is_wasapi_device(i)]
    return wasapi or devices


def list_output_devices() -> list[tuple[int, str]]:
    devices = [
        (i, d["name"])
        for i, d in enumerate(sd.query_devices())
        if d["max_output_channels"] > 0
    ]
    wasapi = [(i, name) for i, name in devices if _is_wasapi_device(i)]
    return wasapi or devices


def find_device_by_name(name: str | None, *, kind: str) -> int | None:
    """Find a current device index from a saved name. Prefer WASAPI matches."""
    if not name:
        return None
    target = name.strip().lower()
    if not target:
        return None

    matches: list[tuple[int, int]] = []
    for index, device in enumerate(sd.query_devices()):
        if kind == "input" and device["max_input_channels"] <= 0:
            continue
        if kind == "output" and device["max_output_channels"] <= 0:
            continue
        device_name = str(device["name"]).lower()
        if device_name != target and target not in device_name and device_name not in target:
            continue
        score = 0
        if device_name == target:
            score += 10
        if _is_wasapi_device(index):
            score += 5
        matches.append((score, index))

    if not matches:
        return None
    matches.sort(reverse=True)
    return matches[0][1]


def resolve_saved_device(
    index: int | None,
    name: str | None,
    *,
    kind: str,
) -> int | None:
    """Restore a device from its saved name, falling back to a still-valid index."""
    found = find_device_by_name(name, kind=kind)
    if found is not None:
        return found
    if index is None:
        return None
    try:
        device_index = int(index)
        info = sd.query_devices(device_index)
    except Exception:
        return None
    if kind == "input" and info["max_input_channels"] <= 0:
        return None
    if kind == "output" and info["max_output_channels"] <= 0:
        return None
    if name:
        current = str(info["name"]).lower()
        saved = name.strip().lower()
        if saved not in current and current not in saved:
            return None
    return device_index


def _is_loopback_mic_name(name: str) -> bool:
    lowered = name.lower()
    if any(skip in lowered for skip in ("microphone", " mic", "array", "cable output")):
        return False
    return True


def find_loopback_microphone(preferred_output_index: int | None = None):
    import soundcard as sc

    if preferred_output_index is not None:
        sd_name = sd.query_devices(preferred_output_index)["name"]
        try:
            return sc.get_microphone(sd_name, include_loopback=True)
        except IndexError:
            pass
        for mic in sc.all_microphones(include_loopback=True):
            if not _is_loopback_mic_name(mic.name):
                continue
            if sd_name[:20] in mic.name or mic.name[:20] in sd_name:
                return mic

    speaker = sc.default_speaker()
    return sc.get_microphone(speaker.name, include_loopback=True)


def _ensure_com_thread() -> bool:
    if sys.platform != "win32":
        return False
    import ctypes

    ole32 = ctypes.OleDLL("ole32")
    COINIT_MULTITHREADED = 0x2
    RPC_E_CHANGED_MODE = 0x80010106
    hr = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    unsigned = hr & 0xFFFFFFFF
    if unsigned in (0, 1):
        return True
    if unsigned == RPC_E_CHANGED_MODE:
        return False
    raise RuntimeError(f"CoInitializeEx failed: {unsigned:#010x}")


def _release_com_thread(initialized: bool) -> None:
    if not initialized or sys.platform != "win32":
        return
    import ctypes

    ctypes.OleDLL("ole32").CoUninitialize()


class SystemAudioRecorder:
    def __init__(self) -> None:
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._chunks: list[np.ndarray] = []
        self._error: Exception | None = None
        self._preferred_output: int | None = None

    def start(self, preferred_output_index: int | None) -> None:
        self._stop_event.clear()
        self._error = None
        self._preferred_output = preferred_output_index
        with self._lock:
            self._chunks.clear()

        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        com_initialized = False
        try:
            com_initialized = _ensure_com_thread()
            loopback = find_loopback_microphone(self._preferred_output)
            with loopback.recorder(samplerate=SAMPLE_RATE, channels=CHANNELS) as recorder:
                while not self._stop_event.is_set():
                    data = recorder.record(numframes=RECORD_BLOCK)
                    mono = data.mean(axis=1).astype(np.float32)
                    with self._lock:
                        total = sum(chunk.shape[0] for chunk in self._chunks)
                        if total >= MAX_RECORD_SECONDS * SAMPLE_RATE:
                            self._stop_event.set()
                            break
                        remaining = MAX_RECORD_SECONDS * SAMPLE_RATE - total
                        if mono.shape[0] > remaining:
                            mono = mono[:remaining]
                        if mono.size:
                            self._chunks.append(mono)
        except Exception as exc:
            self._error = exc
            self._stop_event.set()
        finally:
            _release_com_thread(com_initialized)

    def stop(self) -> np.ndarray | None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None
        if self._error is not None:
            raise RuntimeError(f"System audio capture failed: {self._error}") from self._error
        with self._lock:
            chunks = self._chunks
            self._chunks = []
        if not chunks:
            return None
        return np.concatenate(chunks, axis=0)


def resolve_audio_url(source: str, source_type: SourceType) -> tuple[str, str | None]:
    if source_type == SourceType.FILE:
        path = Path(source).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Audio file not found: {path}")
        return str(path.resolve()), None

    info = _extract_youtube_info(source, format="bestaudio/best")
    headers = info.get("http_headers") or {}
    header_str = "".join(f"{key}: {value}\r\n" for key, value in headers.items()) or None
    if not info.get("url"):
        raise RuntimeError("YouTube returned no audio for this link.")
    return info["url"], header_str


def _segment_duration_args(start_time: float | None, end_time: float | None) -> list[str]:
    if start_time is not None and end_time is not None:
        if end_time <= start_time:
            raise ValueError("End time must be after start time.")
        return ["-t", str(end_time - start_time)]
    if end_time is not None:
        return ["-to", str(end_time)]
    return []


def _ffmpeg_input_args(
    audio_url: str,
    headers: str | None,
    source_type: SourceType,
    start_time: float | None = None,
    end_time: float | None = None,
) -> list[str]:
    args = [get_ffmpeg_path(), "-nostdin", "-loglevel", "error"]
    duration_args = _segment_duration_args(start_time, end_time)
    if source_type == SourceType.FILE:
        if start_time is not None:
            args.extend(["-ss", str(start_time)])
        args.extend(["-i", audio_url])
        args.extend(duration_args)
        return args

    args.extend(
        [
            "-reconnect",
            "1",
            "-reconnect_streamed",
            "1",
            "-reconnect_delay_max",
            "5",
        ]
    )
    if headers:
        args.extend(["-headers", headers])
    args.extend(["-i", audio_url])
    if start_time is not None:
        args.extend(["-ss", str(start_time)])
    args.extend(duration_args)
    args.extend(["-vn", "-sn", "-dn"])
    return args



class _SlotPlayer:
    def __init__(self, slot_id: str, volume: float):
        self.slot_id = slot_id
        self.volume = volume
        self._pcm = np.empty((0, CHANNELS), dtype=np.float32)
        self._position = 0
        self._ready = threading.Event()
        self._ffmpeg: subprocess.Popen | None = None
        self._thread: threading.Thread | None = None
        self._running = False
        self._paused = False
        self._lock = threading.Lock()
        self._generation = 0
        self.loop = False
        self.on_finished: Callable[[str], None] | None = None
        self._source = ""
        self._source_type = SourceType.FILE
        self._start_time: float | None = None
        self._end_time: float | None = None
        self._load_lock = threading.Lock()

    def _clear_buffer(self) -> None:
        self._pcm = np.empty((0, CHANNELS), dtype=np.float32)
        self._position = 0
        self._ready.clear()

    def _signal_finished(self) -> None:
        with self._lock:
            if not self._running:
                return
            self._running = False
            finished_id = self.slot_id
            callback = self.on_finished
        if callback:
            callback(finished_id)

    def _reader(self) -> None:
        assert self._ffmpeg is not None and self._ffmpeg.stdout is not None

        data = bytearray()
        while self._running:
            chunk = self._ffmpeg.stdout.read(65536)
            if not chunk:
                break
            data.extend(chunk)

        with self._lock:
            if not self._running:
                return
            if len(data) >= CHANNELS * 4:
                trim = len(data) - (len(data) % (CHANNELS * 4))
                self._pcm = np.frombuffer(data[:trim], dtype=np.float32).reshape(-1, CHANNELS).copy()
            else:
                self._pcm = np.empty((0, CHANNELS), dtype=np.float32)
            self._position = 0
        self._ready.set()

        while self._running:
            time.sleep(0.05)

    def _cleanup_ffmpeg(self) -> None:
        ffmpeg = self._ffmpeg
        self._ffmpeg = None
        if ffmpeg is not None:
            if ffmpeg.stdout is not None:
                try:
                    ffmpeg.stdout.close()
                except OSError:
                    pass
            ffmpeg.terminate()
            try:
                ffmpeg.wait(timeout=2)
            except subprocess.TimeoutExpired:
                ffmpeg.kill()

    def _try_decode(
        self,
        generation: int,
        audio_url: str,
        headers: str | None,
        source_type: SourceType,
        start_time: float | None,
        end_time: float | None,
    ) -> str:
        """Load audio into memory. Returns 'ok', 'empty', or 'cancelled'."""
        self._ready.clear()
        self._clear_buffer()

        self._ffmpeg = subprocess.Popen(
            _ffmpeg_input_args(audio_url, headers, source_type, start_time, end_time)
            + [
                "-af",
                "aresample=48000",
                "-f",
                "f32le",
                "-ac",
                str(CHANNELS),
                "-ar",
                str(SAMPLE_RATE),
                "-",
            ],
            **_hidden_popen_kwargs(),
        )

        with self._lock:
            if self._generation != generation:
                self._cleanup_ffmpeg()
                return "cancelled"

        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()

        if not self._ready.wait(timeout=120):
            with self._lock:
                self._running = False
            self._cleanup_ffmpeg()
            with self._lock:
                if self._generation != generation:
                    return "cancelled"
            return "empty"

        with self._lock:
            if self._generation != generation:
                return "cancelled"
            if self._pcm.size == 0:
                self._running = False
                return "empty"
            if self._ffmpeg is not None and self._ffmpeg.poll() is None:
                self._cleanup_ffmpeg()
        return "ok"

    def start(
        self,
        source: str,
        source_type: SourceType,
        loop: bool = False,
        start_time: float | None = None,
        end_time: float | None = None,
    ) -> None:
        with self._load_lock:
            self._stop_unlocked()
            self.loop = loop
            self._source = source
            self._source_type = source_type
            self._start_time = start_time
            self._end_time = end_time

            attempts = 3 if source_type == SourceType.YOUTUBE else 2

            for attempt in range(attempts):
                with self._lock:
                    self._generation += 1
                    generation = self._generation
                    self._running = True
                    self._paused = False

                try:
                    audio_url, headers = resolve_audio_url(source, source_type)
                except Exception:
                    with self._lock:
                        if self._generation == generation:
                            self._running = False
                    raise

                with self._lock:
                    if self._generation != generation:
                        return

                result = self._try_decode(
                    generation, audio_url, headers, source_type, start_time, end_time
                )
                if result == "ok":
                    return
                if result == "cancelled":
                    return

                self._cleanup_ffmpeg()
                if attempt + 1 < attempts:
                    time.sleep(0.4 * (attempt + 1))

            with self._lock:
                self._running = False
            raise RuntimeError("No audio could be decoded.")

    def _stop_unlocked(self) -> None:
        with self._lock:
            self._generation += 1
            self._running = False
            self._paused = False
        self._cleanup_ffmpeg()
        self._ready.set()
        self._clear_buffer()

    def stop(self) -> None:
        with self._load_lock:
            self._stop_unlocked()

    def is_active(self) -> bool:
        with self._lock:
            return self._running and self._ready.is_set()

    def is_playing(self) -> bool:
        with self._lock:
            return self._running and self._ready.is_set() and not self._paused

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused and self._running and self._ready.is_set()

    def pause(self) -> None:
        with self._lock:
            if self._running and self._ready.is_set():
                self._paused = True

    def resume(self) -> None:
        with self._lock:
            if self._running and self._ready.is_set():
                self._paused = False

    def total_samples(self) -> int:
        with self._lock:
            return int(self._pcm.shape[0])

    def position_samples(self) -> int:
        with self._lock:
            return int(self._position)

    def seek_to_ratio(self, ratio: float) -> None:
        with self._lock:
            if self._pcm.size == 0:
                return
            ratio = max(0.0, min(1.0, ratio))
            self._position = int(ratio * self._pcm.shape[0])
            if self._position >= self._pcm.shape[0]:
                self._position = max(0, self._pcm.shape[0] - 1)

    def take_frames(self, frames: int) -> np.ndarray:
        out = np.zeros((frames, CHANNELS), dtype=np.float32)
        filled = 0
        finished = False

        while filled < frames:
            with self._lock:
                if not self._running or self._pcm.size == 0:
                    break
                if self._paused:
                    break

                pos = self._position
                total = self._pcm.shape[0]
                if pos >= total:
                    if self.loop:
                        self._position = 0
                        pos = 0
                    else:
                        self._running = False
                        finished = True
                        break

                end = min(pos + (frames - filled), total)
                n = end - pos
                out[filled : filled + n] = self._pcm[pos:end]
                self._position = end
                if not self.loop and self._position >= total:
                    self._running = False
                    finished = True

            filled += n
            if finished:
                break

        if finished:
            threading.Thread(target=self._signal_finished, daemon=True).start()
        return out


class AudioEngine:
    def __init__(
        self,
        output_device: int | None = None,
        mic_device: int | None = None,
        master_volume: float = 1.0,
        mic_gain: float = DEFAULT_MIC_GAIN,
        sound_gain: float = DEFAULT_YT_GAIN,
        monitor_device: int | None = None,
        monitor_enabled: bool = False,
        share_local_gain: float = 1.0,
        share_send_gain: float = 1.0,
    ):
        self.mic_device, self.output_device = find_compatible_devices(mic_device, output_device)
        self.master_volume = master_volume
        self.mic_gain = mic_gain
        self.sound_gain = sound_gain
        self.mic_muted = True
        self.monitor_enabled = monitor_enabled
        self.monitor_device = monitor_device or find_listen_device(exclude=self.output_device)
        self.share_local_gain = share_local_gain
        self.share_send_gain = share_send_gain
        self._share_pid: int | None = None
        self._share_tap: AppAudioTap | None = None
        self.share_error = ""

        self._players: dict[str, _SlotPlayer] = {}
        self._players_lock = threading.Lock()
        self._stream: sd.Stream | None = None
        self._monitor_stream: sd.OutputStream | None = None
        self._monitor_queue: deque[np.ndarray] = deque(maxlen=24)
        self._monitor_lock = threading.Lock()
        self._engine_running = False
        self._active_slot: str | None = None
        self.on_slot_finished: Callable[[str], None] | None = None
        self._recording = False
        self._record_started_at: float | None = None
        self._system_recorder: SystemAudioRecorder | None = None

    @property
    def is_running(self) -> bool:
        return self._engine_running

    def get_playing_slots(self) -> list[str]:
        with self._players_lock:
            return [sid for sid, p in self._players.items() if p.is_playing()]

    def get_active_slots(self) -> list[str]:
        with self._players_lock:
            return [sid for sid, p in self._players.items() if p.is_active()]

    def is_slot_paused(self, slot_id: str) -> bool:
        with self._players_lock:
            player = self._players.get(slot_id)
        return player is not None and player.is_paused()

    def pause_slot(self, slot_id: str) -> None:
        with self._players_lock:
            player = self._players.get(slot_id)
        if player is not None:
            player.pause()

    def resume_slot(self, slot_id: str) -> None:
        with self._players_lock:
            player = self._players.get(slot_id)
        if player is not None:
            player.resume()

    def toggle_pause_slot(self, slot_id: str) -> bool:
        """Pause if playing, resume if paused. Returns True if now playing."""
        with self._players_lock:
            player = self._players.get(slot_id)
        if player is None or not player.is_active():
            return False
        if player.is_paused():
            player.resume()
            return True
        player.pause()
        return False

    def get_playback_info(self, slot_id: str | None = None) -> dict | None:
        sid = slot_id or self._active_slot
        if not sid:
            return None
        with self._players_lock:
            player = self._players.get(sid)
        if player is None or not player.is_active():
            return None
        total = player.total_samples()
        if total <= 0:
            return None
        position = player.position_samples()
        return {
            "slot_id": sid,
            "position": position,
            "total": total,
            "position_sec": position / SAMPLE_RATE,
            "duration_sec": total / SAMPLE_RATE,
            "ratio": position / total,
            "paused": player.is_paused(),
        }

    def seek_slot(self, slot_id: str, ratio: float) -> None:
        with self._players_lock:
            player = self._players.get(slot_id)
        if player is not None:
            player.seek_to_ratio(ratio)

    def start_engine(self) -> None:
        if self._engine_running:
            return

        if self.output_device is None:
            raise RuntimeError("No output device selected. Choose VB-CABLE or another output.")

        self._close_streams()

        try:
            extra = _stream_extra_settings(self.output_device)
            self._stream = sd.Stream(
                device=(self.mic_device, self.output_device),
                samplerate=SAMPLE_RATE,
                channels=(1, CHANNELS),
                dtype="float32",
                blocksize=BLOCK,
                callback=self._callback,
                extra_settings=extra,
            )
            self._stream.start()
        except sd.PortAudioError as exc:
            self._close_streams()
            raise RuntimeError(f"Could not open audio devices: {exc}") from exc

        self._engine_running = True
        self._sync_monitor()
        if self._share_pid is not None:
            try:
                self._start_share_tap()
            except Exception as exc:
                self.share_error = str(exc)
                self._share_pid = None

    def stop_engine(self) -> None:
        if self._recording:
            self._recording = False
            self._record_started_at = None
            if self._system_recorder is not None:
                try:
                    self._system_recorder.stop()
                except Exception:
                    pass
                self._system_recorder = None
        self.stop_all()
        self._stop_share_tap()
        self._stop_monitor()
        self._close_streams()
        self._engine_running = False

    def _close_streams(self) -> None:
        if self._stream is not None:
            self._stream.stop()
            self._stream.close()
            self._stream = None

    def _get_or_create_player(self, slot_id: str, volume: float) -> _SlotPlayer:
        with self._players_lock:
            if slot_id not in self._players:
                player = _SlotPlayer(slot_id, volume)
                player.on_finished = self._handle_slot_finished
                self._players[slot_id] = player
            else:
                self._players[slot_id].volume = volume
            return self._players[slot_id]

    def _handle_slot_finished(self, slot_id: str) -> None:
        if self._active_slot == slot_id:
            self._active_slot = None
        with self._players_lock:
            player = self._players.get(slot_id)
            if player is None or not player.loop:
                if self.on_slot_finished:
                    self.on_slot_finished(slot_id)
                return

            source = player._source
            source_type = player._source_type
            volume = player.volume
            loop = player.loop
            start_time = player._start_time
            end_time = player._end_time

        threading.Thread(
            target=lambda: self.play_slot(
                slot_id, source, source_type, volume, loop, start_time, end_time
            ),
            daemon=True,
        ).start()

    def play_slot(
        self,
        slot_id: str,
        source: str,
        source_type: SourceType,
        volume: float = 1.0,
        loop: bool = False,
        start_time: float | None = None,
        end_time: float | None = None,
    ) -> None:
        if not self._engine_running:
            if threading.current_thread() is not threading.main_thread():
                raise RuntimeError("Audio engine is not running.")
            self.start_engine()

        with self._players_lock:
            for sid, player in list(self._players.items()):
                if sid != slot_id:
                    player.stop()

        self._active_slot = slot_id
        player = self._get_or_create_player(slot_id, volume)
        player.loop = loop
        player.start(source, source_type, loop=loop, start_time=start_time, end_time=end_time)

    def stop_slot(self, slot_id: str) -> None:
        with self._players_lock:
            player = self._players.get(slot_id)
        if player is not None:
            player.stop()
        if self._active_slot == slot_id:
            self._active_slot = None

    def stop_all(self) -> None:
        with self._players_lock:
            players = list(self._players.values())
        for player in players:
            player.stop()
        self._active_slot = None

    def toggle_slot(self, slot_id: str, source: str, source_type: SourceType, volume: float = 1.0) -> bool:
        """Play if stopped, stop if playing. Returns True if now playing."""
        with self._players_lock:
            player = self._players.get(slot_id)
            playing = player is not None and player.is_playing()

        if playing:
            self.stop_slot(slot_id)
            return False

        self.play_slot(slot_id, source, source_type, volume)
        return True

    def set_mic_muted(self, muted: bool) -> None:
        self.mic_muted = muted

    def start_recording(self) -> None:
        if self._recording:
            return
        recorder = SystemAudioRecorder()
        try:
            recorder.start(self.monitor_device)
        except Exception as exc:
            raise RuntimeError(f"Could not start system audio capture: {exc}") from exc
        self._system_recorder = recorder
        self._recording = True
        self._record_started_at = time.monotonic()

    def stop_recording(self) -> np.ndarray | None:
        self._recording = False
        self._record_started_at = None
        recorder = self._system_recorder
        self._system_recorder = None
        if recorder is None:
            return None
        return recorder.stop()

    def is_recording(self) -> bool:
        return self._recording

    def recording_duration(self) -> float:
        if not self._recording or self._record_started_at is None:
            return 0.0
        return time.monotonic() - self._record_started_at

    def set_share_target(self, pid: int | None) -> None:
        """Send one app to the cable. None stops. 0 sends every other app."""
        self._stop_share_tap()
        self._share_pid = pid
        self.share_error = ""
        if pid is None or not self._engine_running:
            self._sync_monitor()
            return
        try:
            self._start_share_tap()
        except Exception:
            self._share_pid = None
            self._sync_monitor()
            raise

    def share_target(self) -> int | None:
        return self._share_pid

    def poll_share(self) -> str | None:
        """Return a message when sharing stops on its own, such as the app closing."""
        tap = self._share_tap
        if tap is not None and tap.ended_reason:
            reason = tap.ended_reason
            self.set_share_target(None)
            return reason
        if self.share_error:
            reason = self.share_error
            self.share_error = ""
            return reason
        return None

    def set_share_local_gain(self, gain: float) -> None:
        self.share_local_gain = gain
        self._sync_monitor()

    def _start_share_tap(self) -> None:
        pid = self._share_pid
        if pid is None:
            return
        if pid == SHARE_ALL_PID:
            tap = AppAudioTap(os.getpid(), include_process=False)
        else:
            tap = AppAudioTap(pid, include_process=True)
        tap.start()
        self._share_tap = tap
        self._sync_monitor()

    def _stop_share_tap(self) -> None:
        tap = self._share_tap
        self._share_tap = None
        if tap is not None:
            tap.stop()

    def set_monitor_enabled(self, enabled: bool) -> None:
        self.monitor_enabled = enabled
        self._sync_monitor()

    def set_monitor_device(self, device_index: int | None) -> None:
        self.monitor_device = device_index
        if not self._engine_running:
            return
        if self._wants_monitor():
            self._start_monitor()
        else:
            self._stop_monitor()

    def _wants_monitor(self) -> bool:
        if self.monitor_device is None or self.monitor_device == self.output_device:
            return False
        if self.monitor_enabled:
            return True
        return self._share_tap is not None and self.share_local_gain > 0

    def _sync_monitor(self) -> None:
        if not self._engine_running:
            return
        if self._wants_monitor():
            if self._monitor_stream is None:
                self._start_monitor()
        else:
            self._stop_monitor()

    def _start_monitor(self) -> None:
        self._stop_monitor()
        if self.monitor_device is None:
            return
        if self.monitor_device == self.output_device:
            return

        try:
            extra = _stream_extra_settings(self.monitor_device)
            self._monitor_stream = sd.OutputStream(
                device=self.monitor_device,
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="float32",
                blocksize=BLOCK,
                callback=self._monitor_callback,
                extra_settings=extra,
            )
            self._monitor_stream.start()
        except sd.PortAudioError:
            self._monitor_stream = None

    def _stop_monitor(self) -> None:
        if self._monitor_stream is not None:
            self._monitor_stream.stop()
            self._monitor_stream.close()
            self._monitor_stream = None
        with self._monitor_lock:
            self._monitor_queue.clear()

    def _monitor_callback(
        self,
        outdata: np.ndarray,
        frames: int,
        time_info,
        status: sd.CallbackFlags,
    ) -> None:
        with self._monitor_lock:
            if self._monitor_queue:
                block = self._monitor_queue.popleft()
            else:
                block = None

        if block is not None and block.shape[0] >= frames:
            outdata[:] = block[:frames]
            if block.shape[0] > frames:
                with self._monitor_lock:
                    self._monitor_queue.appendleft(block[frames:])
        else:
            outdata.fill(0)

    def _callback(
        self,
        indata: np.ndarray,
        outdata: np.ndarray,
        frames: int,
        time_info,
        status: sd.CallbackFlags,
    ) -> None:
        with self._players_lock:
            players = [p for p in self._players.values() if p.is_playing()]

        sound_mix = np.zeros((frames, CHANNELS), dtype=np.float32)
        for player in players:
            sound_mix += player.take_frames(frames) * player.volume * self.sound_gain

        mic_mix = np.zeros((frames, CHANNELS), dtype=np.float32)
        if not self.mic_muted and not players:
            mic = indata[:, :1] if indata.shape[1] > 1 else indata
            mic_mix = mic * self.mic_gain

        app_mix = None
        tap = self._share_tap
        if tap is not None:
            app_mix = tap.read(frames)

        listen_mix = np.zeros((frames, CHANNELS), dtype=np.float32)
        if self.monitor_enabled:
            listen_mix += sound_mix * self.master_volume
        if app_mix is not None and self.share_local_gain:
            listen_mix += app_mix * self.share_local_gain
        listen_peak = float(np.max(np.abs(listen_mix))) if listen_mix.size else 0.0
        if listen_peak > 1.0:
            listen_mix = listen_mix / listen_peak

        mixed = (sound_mix + mic_mix) * self.master_volume
        if app_mix is not None and self.share_send_gain:
            mixed = mixed + app_mix * self.share_send_gain

        # Limit instead of hard-clipping: scale the block down if it exceeds
        # full scale, so high gain settings can't distort the output.
        peak = float(np.max(np.abs(mixed))) if mixed.size else 0.0
        if peak > 1.0:
            mixed /= peak
        outdata[:] = mixed

        if self._monitor_stream is not None:
            with self._monitor_lock:
                self._monitor_queue.append(listen_mix.copy())
