"""Windows soundboard GUI — mic + sound mixing to virtual cable output."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox

import customtkinter as ctk

from audio_engine import (
    AudioEngine,
    SourceType,
    SoundSource,
    find_compatible_devices,
    find_listen_device,
    format_timestamp,
    list_input_devices,
    list_output_devices,
    parse_timestamp,
    save_wav_mono,
    SAMPLE_RATE,
)
from hotkey_listener import HotkeyListener, vk_to_label
from single_instance import enforce_single_instance

BUTTON_SIZE = (140, 80)
TILE_PADX = 16


def nboard_dir() -> Path:
    path = Path.home() / "Downloads" / "NBoard"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return nboard_dir() / "config.json"


def legacy_config_path() -> Path:
    return Path(os.environ.get("APPDATA", ".")) / "SoundBoard" / "config.json"


def recordings_dir() -> Path:
    return nboard_dir()


def resource_path(name: str) -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "resources" / name
    return Path(__file__).resolve().parent / "resources" / name


def set_window_icon(window) -> None:
    ico = resource_path("icon.ico")
    png = resource_path("icon.png")
    try:
        if sys.platform == "win32" and ico.is_file():
            window.iconbitmap(default=str(ico))
            return
        if png.is_file():
            from tkinter import PhotoImage

            window.iconphoto(True, PhotoImage(file=str(png)))
    except Exception:
        pass


def format_time(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes}:{secs:02d}"


def prepare_modal_dialog(dialog: ctk.CTkToplevel, parent: ctk.CTk) -> None:
    dialog.transient(parent)
    dialog.update_idletasks()
    parent.update_idletasks()
    width = max(dialog.winfo_width(), dialog.winfo_reqwidth())
    height = max(dialog.winfo_height(), dialog.winfo_reqheight())
    x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
    y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
    dialog.geometry(f"{width}x{height}+{x}+{y}")
    dialog.lift(parent)
    dialog.focus_set()
    dialog.grab_set()


def safe_recording_filename(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in name).strip()
    return cleaned or "recording"


def _migrate_legacy_config() -> None:
    target = config_path()
    legacy = legacy_config_path()
    if target.exists() or not legacy.exists():
        return
    try:
        shutil.copy2(legacy, target)
    except OSError:
        pass


def load_config() -> dict:
    _migrate_legacy_config()
    path = config_path()
    if path.exists():
        try:
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_config(data: dict) -> None:
    path = config_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def config_to_sources(config: dict) -> list[SoundSource]:
    sources = []
    for item in config.get("sounds", []):
        source_id = item.get("id") or str(uuid.uuid4())[:8]
        sources.append(
            SoundSource(
                id=source_id,
                name=item.get("name", "Sound"),
                source=item.get("source", ""),
                source_type=SourceType(item.get("source_type", "file")),
                volume=float(item.get("volume", 1.0)),
                start_time=float(item["start_time"]) if item.get("start_time") is not None else None,
                end_time=float(item["end_time"]) if item.get("end_time") is not None else None,
            )
        )
    return sources


def is_managed_recording(path: str) -> bool:
    try:
        resolved = Path(path).expanduser().resolve()
        return recordings_dir().resolve() in resolved.parents
    except OSError:
        return False


def try_delete_recording_file(source: SoundSource) -> str | None:
    if source.source_type != SourceType.FILE or not source.source:
        return None
    if not is_managed_recording(source.source):
        return None
    try:
        path = Path(source.source).expanduser().resolve()
        if path.is_file():
            path.unlink()
        return None
    except OSError as exc:
        return str(exc)


def sources_to_config(sources: list[SoundSource], settings: dict) -> dict:
    return {
        "sounds": [
            {
                "id": s.id,
                "name": s.name,
                "source": s.source,
                "source_type": s.source_type.value,
                "volume": s.volume,
                **({"start_time": s.start_time} if s.start_time is not None else {}),
                **({"end_time": s.end_time} if s.end_time is not None else {}),
            }
            for s in sources
        ],
        **settings,
    }


class SoundContextMenu(ctk.CTkToplevel):
    _instance: SoundContextMenu | None = None

    @classmethod
    def show(cls, parent, x: int, y: int, on_edit, on_delete) -> None:
        if cls._instance is not None:
            cls._instance.close()
        cls(parent, x, y, on_edit, on_delete)

    def __init__(self, parent, x: int, y: int, on_edit, on_delete):
        super().__init__(parent)
        SoundContextMenu._instance = self

        self._on_edit = on_edit
        self._on_delete = on_delete

        self.overrideredirect(True)
        self.attributes("-topmost", True)

        if sys.platform == "win32":
            self.configure(fg_color="#010101")
            self.wm_attributes("-transparentcolor", "#010101")
        else:
            self.configure(fg_color="transparent")

        panel = ctk.CTkFrame(self, corner_radius=12, border_width=1)
        panel.pack()

        ctk.CTkButton(
            panel,
            text="Edit",
            width=130,
            height=32,
            corner_radius=6,
            anchor="w",
            command=self._choose_edit,
        ).pack(padx=4, pady=(4, 2))

        ctk.CTkButton(
            panel,
            text="Delete",
            width=130,
            height=32,
            corner_radius=6,
            anchor="w",
            fg_color="#c0392b",
            hover_color="#922b21",
            command=self._choose_delete,
        ).pack(padx=4, pady=(2, 4))

        self.update_idletasks()
        self.geometry(f"+{x}+{y}")
        self.after(10, self._bind_dismiss)

    def _bind_dismiss(self) -> None:
        self.bind_all("<Button-1>", self._dismiss_on_click, add="+")
        self.bind_all("<Button-3>", self._dismiss_on_click, add="+")
        self.bind("<Escape>", lambda _e: self.close(), add="+")

    def _click_targets_menu_button(self, widget) -> bool:
        current = widget
        while current is not None and current != self:
            if isinstance(current, ctk.CTkButton):
                parent = current.master
                while parent is not None:
                    if parent == self:
                        return True
                    parent = getattr(parent, "master", None)
            current = getattr(current, "master", None)
        return False

    def _dismiss_on_click(self, event) -> None:
        if not self.winfo_exists():
            return
        if self._click_targets_menu_button(event.widget):
            return
        self.close()

    def close(self) -> None:
        try:
            self.unbind_all("<Button-1>")
            self.unbind_all("<Button-3>")
        except Exception:
            pass
        if SoundContextMenu._instance is self:
            SoundContextMenu._instance = None
        if self.winfo_exists():
            self.destroy()

    def _choose_edit(self) -> None:
        self.close()
        self._on_edit()

    def _choose_delete(self) -> None:
        self.close()
        self._on_delete()


class TileTitleLabel(ctk.CTkFrame):
    def __init__(self, master, text: str = "", font=None, text_color=None, **kwargs):
        super().__init__(master, fg_color="transparent", **kwargs)
        self._font = font or ctk.CTkFont(size=14, weight="bold")
        self._full_text = text
        self._tk_font = tkfont.Font(family="Segoe UI", size=14, weight="bold")

        self._label = ctk.CTkLabel(
            self,
            text=text,
            font=self._font,
            fg_color="transparent",
            text_color=text_color,
        )
        self._label.place(relx=0.5, rely=0.5, anchor="center")
        self.bind("<Configure>", lambda _e: self.after_idle(self._sync), add="+")
        self.bind("<Map>", lambda _e: self.after_idle(self._sync), add="+")

    def set_text(self, text: str) -> None:
        self._full_text = text
        self.after_idle(self._sync)

    def set_text_color(self, color) -> None:
        self._label.configure(text_color=color)

    def refresh(self) -> None:
        self.after_idle(self._sync)

    def _measure(self, text: str) -> int:
        return self._tk_font.measure(text)

    def _truncate(self, text: str, max_width: int) -> str:
        if self._measure(text) <= max_width:
            return text
        ellipsis = "..."
        if self._measure(ellipsis) >= max_width:
            return ellipsis
        lo, hi = 0, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            candidate = text[:mid].rstrip() + ellipsis
            if self._measure(candidate) <= max_width:
                lo = mid
            else:
                hi = mid - 1
        return text[:lo].rstrip() + ellipsis if lo > 0 else ellipsis

    def _sync(self) -> None:
        if not self.winfo_exists():
            return
        width = self.winfo_width()
        if width <= 1:
            self.after(150, self._sync)
            return
        display = self._truncate(self._full_text, width - 4)
        self._label.configure(text=display)
        self._label.place(relx=0.5, rely=0.5, anchor="center")


class SoundButton(ctk.CTkFrame):
    def __init__(self, master, source: SoundSource, on_play, on_edit, on_delete, **kwargs):
        super().__init__(
            master,
            width=BUTTON_SIZE[0],
            height=BUTTON_SIZE[1],
            corner_radius=6,
            **kwargs,
        )
        self.grid_propagate(False)
        self.pack_propagate(False)

        self.source = source
        self._playing = False
        self._on_play = on_play
        self._on_edit = on_edit
        self._on_delete = on_delete

        self._normal_fg = ctk.ThemeManager.theme["CTkButton"]["fg_color"]
        self._hover_fg = ctk.ThemeManager.theme["CTkButton"]["hover_color"]
        self._playing_fg = ("#2ecc71", "#27ae60")
        self._playing_hover = ("#27ae60", "#1e8449")
        self.configure(fg_color=self._normal_fg, cursor="hand2")

        self._title = TileTitleLabel(
            self,
            text=source.name,
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self._title.pack(fill="both", expand=True, padx=10, pady=10)

        for widget in (self, self._title, self._title._label):
            widget.bind("<Button-1>", lambda _e: self._handle_click())
            widget.bind("<Button-3>", self._show_context_menu)
            widget.configure(cursor="hand2")
            widget.bind("<Enter>", self._on_enter, add="+")
            widget.bind("<Leave>", self._on_leave, add="+")

        self._title.refresh()

    def _pointer_inside(self) -> bool:
        x, y = self.winfo_pointerxy()
        widget = self.winfo_containing(x, y)
        current = widget
        while current is not None:
            if current == self:
                return True
            current = getattr(current, "master", None)
        return False

    def _handle_click(self) -> None:
        self._on_play(self.source)

    def _show_context_menu(self, event) -> None:
        parent = self.winfo_toplevel()
        SoundContextMenu.show(
            parent,
            event.x_root,
            event.y_root,
            on_edit=lambda: self._on_edit(self.source),
            on_delete=lambda: self._on_delete(self.source),
        )

    def _on_enter(self, _event=None) -> None:
        if not self._playing:
            self.configure(fg_color=self._hover_fg)

    def _on_leave(self, _event=None) -> None:
        if self._pointer_inside():
            return
        if not self._playing:
            self.configure(fg_color=self._normal_fg)

    def set_playing(self, playing: bool) -> None:
        self._playing = playing
        if playing:
            self.configure(fg_color=self._playing_fg)
        else:
            self.configure(fg_color=self._normal_fg)


class SettingsDialog(ctk.CTkToplevel):
    def __init__(self, app: SoundboardApp):
        super().__init__(app)
        self.app = app
        self.title("Settings")
        self.geometry("520x300")
        self.resizable(False, False)

        content = ctk.CTkFrame(self)
        content.pack(fill="both", expand=True, padx=16, pady=(16, 8))

        row1 = ctk.CTkFrame(content, fg_color="transparent")
        row1.pack(fill="x", pady=(8, 10))
        ctk.CTkLabel(row1, text="Microphone:", width=90, anchor="w").pack(side="left")
        self.mic_menu = ctk.CTkOptionMenu(
            row1,
            variable=app.mic_var,
            width=380,
            command=app._on_mic_changed,
        )
        self.mic_menu.pack(side="left", fill="x", expand=True)

        row2 = ctk.CTkFrame(content, fg_color="transparent")
        row2.pack(fill="x", pady=10)
        ctk.CTkLabel(row2, text="Output:", width=90, anchor="w").pack(side="left")
        self.out_menu = ctk.CTkOptionMenu(
            row2,
            variable=app.out_var,
            width=380,
            command=app._on_output_changed,
        )
        self.out_menu.pack(side="left", fill="x", expand=True)

        row_listen = ctk.CTkFrame(content, fg_color="transparent")
        row_listen.pack(fill="x", pady=10)
        ctk.CTkLabel(row_listen, text="Listen on:", width=90, anchor="w").pack(side="left")
        self.listen_menu = ctk.CTkOptionMenu(
            row_listen,
            variable=app.listen_var,
            width=380,
            command=app._on_listen_changed,
        )
        self.listen_menu.pack(side="left", fill="x", expand=True)

        app.mic_menu = self.mic_menu
        app.out_menu = self.out_menu
        app.listen_menu = self.listen_menu
        app._populate_device_menus()

        ctk.CTkButton(self, text="Close", width=120, height=36, command=self._close).pack(pady=(8, 16))
        self.protocol("WM_DELETE_WINDOW", self._close)
        prepare_modal_dialog(self, app)

    def _close(self) -> None:
        self.app.mic_menu = None
        self.app.out_menu = None
        self.app.listen_menu = None
        self.grab_release()
        self.destroy()


class SaveRecordingDialog(ctk.CTkToplevel):
    def __init__(self, parent, default_name: str, duration_sec: float):
        super().__init__(parent)
        self.title("Save Recording")
        self.geometry("420x220")
        self.resizable(False, False)
        self.result: str | None = None
        self._duration_sec = duration_sec

        content = ctk.CTkFrame(self, fg_color="transparent")
        content.pack(fill="both", expand=True, padx=20, pady=20)

        ctk.CTkLabel(
            content,
            text=f"Recorded {format_time(duration_sec)} of audio",
            text_color="gray70",
        ).pack(anchor="w", pady=(0, 12))

        ctk.CTkLabel(content, text="Sound name").pack(anchor="w")
        self.name_entry = ctk.CTkEntry(content, width=360)
        self.name_entry.pack(fill="x", pady=(4, 16))
        self.name_entry.insert(0, default_name)

        btn_row = ctk.CTkFrame(content, fg_color="transparent")
        btn_row.pack(fill="x")
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            width=120,
            fg_color="gray",
            command=self.destroy,
        ).pack(side="right", padx=(8, 0))
        ctk.CTkButton(btn_row, text="Save", width=120, command=self._save).pack(side="right")
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        prepare_modal_dialog(self, parent)
        self.after(100, self.name_entry.focus)

    def _save(self) -> None:
        name = self.name_entry.get().strip()
        if not name:
            messagebox.showwarning("Missing name", "Enter a name for the recording.", parent=self)
            return
        self.result = name
        self.grab_release()
        self.destroy()


class AddSoundDialog(ctk.CTkToplevel):
    def __init__(self, parent, source: SoundSource | None = None):
        super().__init__(parent)
        self.title("Edit Sound" if source else "Add Sound")
        self.geometry("480x490")
        self.resizable(False, False)

        self.result: SoundSource | None = None
        editing = source is not None

        btn_row = ctk.CTkFrame(self, fg_color="transparent", height=56)
        btn_row.pack(side="bottom", fill="x", pady=(0, 20))
        btn_row.pack_propagate(False)

        ctk.CTkButton(
            btn_row,
            text="Cancel",
            width=120,
            height=40,
            corner_radius=10,
            font=ctk.CTkFont(size=14, weight="bold"),
            fg_color="gray",
            command=self.destroy,
        ).place(relx=0.5, rely=0.5, anchor="e", x=-8)
        ctk.CTkButton(
            btn_row,
            text="Save",
            width=120,
            height=40,
            corner_radius=10,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._save,
        ).place(relx=0.5, rely=0.5, anchor="w", x=8)

        content = ctk.CTkFrame(self, fg_color="transparent")
        content.pack(fill="both", expand=True)

        ctk.CTkLabel(content, text="Name").pack(anchor="w", padx=20, pady=(20, 0))
        self.name_entry = ctk.CTkEntry(content, width=440)
        self.name_entry.pack(padx=20, pady=(4, 10))

        ctk.CTkLabel(content, text="Source type").pack(anchor="w", padx=20)
        self.type_var = ctk.StringVar(value="file")
        type_frame = ctk.CTkFrame(content, fg_color="transparent")
        type_frame.pack(anchor="w", padx=20, pady=(4, 10))
        ctk.CTkRadioButton(type_frame, text="Local file", variable=self.type_var, value="file", command=self._on_type_changed).pack(side="left", padx=(0, 16))
        ctk.CTkRadioButton(type_frame, text="YouTube URL", variable=self.type_var, value="youtube", command=self._on_type_changed).pack(side="left")

        self.source_label = ctk.CTkLabel(content, text="Audio file")
        self.source_label.pack(anchor="w", padx=20)

        self.file_frame = ctk.CTkFrame(content, fg_color="transparent")
        ctk.CTkButton(
            self.file_frame,
            text="Browse",
            width=440,
            height=36,
            command=self._browse,
        ).pack(fill="x")
        self.file_path_label = ctk.CTkLabel(
            self.file_frame,
            text="No file selected",
            anchor="w",
            text_color="gray70",
            wraplength=420,
        )
        self.file_path_label.pack(fill="x", pady=(6, 0))
        self._file_path = ""

        self.youtube_frame = ctk.CTkFrame(content, fg_color="transparent")
        self.url_entry = ctk.CTkEntry(
            self.youtube_frame,
            width=440,
            placeholder_text="Paste YouTube URL here",
        )
        self.url_entry.pack(fill="x")

        self.timestamp_frame = ctk.CTkFrame(content, fg_color="transparent")

        ctk.CTkLabel(self.timestamp_frame, text="Clip start (optional)").pack(anchor="w")
        self.start_time_entry = ctk.CTkEntry(
            self.timestamp_frame,
            width=440,
            placeholder_text="e.g. 1:30 or 90",
        )
        self.start_time_entry.pack(fill="x", pady=(4, 8))

        ctk.CTkLabel(self.timestamp_frame, text="Clip end (optional)").pack(anchor="w")
        self.end_time_entry = ctk.CTkEntry(
            self.timestamp_frame,
            width=440,
            placeholder_text="e.g. 2:00 or 120",
        )
        self.end_time_entry.pack(fill="x", pady=(4, 0))

        self.volume_label = ctk.CTkLabel(content, text="Volume")
        self.volume_label.pack(anchor="w", padx=20)
        self.volume_slider = ctk.CTkSlider(content, from_=0, to=2, number_of_steps=40, width=440)
        self.volume_slider.set(1.0)
        self.volume_slider.pack(padx=20, pady=(4, 10))

        if editing and source:
            self.name_entry.insert(0, source.name)
            self.type_var.set(source.source_type.value)
            if source.source_type == SourceType.FILE:
                self._file_path = source.source
                self.file_path_label.configure(text=source.source)
            else:
                self.url_entry.insert(0, source.source)
            self.volume_slider.set(source.volume)
            if source.start_time is not None:
                self.start_time_entry.insert(0, format_timestamp(source.start_time))
            if source.end_time is not None:
                self.end_time_entry.insert(0, format_timestamp(source.end_time))
            self._edit_id = source.id
        else:
            self._edit_id = None

        self._on_type_changed()
        prepare_modal_dialog(self, parent)
        self.after(100, self.name_entry.focus)

    def _on_type_changed(self) -> None:
        if self.type_var.get() == "youtube":
            self.source_label.configure(text="YouTube URL")
            self.file_frame.pack_forget()
            self.youtube_frame.pack(fill="x", padx=20, pady=(4, 10), before=self.volume_label)
            self.timestamp_frame.pack(fill="x", padx=20, pady=(0, 10), before=self.volume_label)
        else:
            self.source_label.configure(text="Audio file")
            self.youtube_frame.pack_forget()
            self.file_frame.pack(fill="x", padx=20, pady=(4, 10), before=self.volume_label)
            self.timestamp_frame.pack_forget()

    def _browse(self) -> None:
        self.grab_release()
        path = filedialog.askopenfilename(
            title="Select audio file",
            filetypes=[
                ("Audio", "*.mp3 *.wav *.ogg *.flac *.m4a *.aac *.wma"),
                ("All files", "*.*"),
            ],
            parent=self,
        )
        if self.winfo_exists():
            prepare_modal_dialog(self, self.master)
        if path:
            self._file_path = path
            self.file_path_label.configure(text=path, text_color=("gray10", "gray90"))
            if not self.name_entry.get().strip():
                self.name_entry.insert(0, Path(path).stem)

    def _save(self) -> None:
        name = self.name_entry.get().strip()
        if self.type_var.get() == "file":
            source = self._file_path.strip()
        else:
            source = self.url_entry.get().strip()
        if not name or not source:
            messagebox.showwarning(
                "Missing fields",
                "Name and a selected file are required." if self.type_var.get() == "file" else "Name and YouTube URL are required.",
                parent=self,
            )
            return

        start_time: float | None = None
        end_time: float | None = None
        if self.type_var.get() == "youtube":
            try:
                start_time = parse_timestamp(self.start_time_entry.get())
                end_time = parse_timestamp(self.end_time_entry.get())
            except ValueError as exc:
                messagebox.showwarning("Invalid timestamp", str(exc), parent=self)
                return
            if start_time is not None and end_time is not None and end_time <= start_time:
                messagebox.showwarning("Invalid timestamp", "End time must be after start time.", parent=self)
                return

        self.result = SoundSource(
            id=self._edit_id or str(uuid.uuid4())[:8],
            name=name,
            source=source,
            source_type=SourceType(self.type_var.get()),
            volume=float(self.volume_slider.get()),
            start_time=start_time,
            end_time=end_time,
        )
        self.destroy()


ONBOARDING_PAGES: list[tuple[str, str]] = [
    (
        "Welcome to N board",
        "N board mixes your microphone and sound clips, then sends the audio to "
        "other apps through VB-Audio Virtual Cable.\n\n"
        "Use it in Discord, Google Meet, games, or anywhere you select "
        "CABLE Input as your microphone.",
    ),
    (
        "Set up audio devices",
        "Open Settings and choose:\n\n"
        "• Microphone — your real mic\n"
        "• Output — CABLE Input (VB-Audio Virtual Cable)\n"
        "• Listen on — your headphones or speakers\n\n"
        "In other apps, set the microphone to CABLE Input so they hear "
        "your mic plus soundboard clips.",
    ),
    (
        "Play sounds",
        "Click the + tile to add a local file or YouTube clip.\n\n"
        "Click a sound tile to play it. Right-click a tile to edit or delete.\n\n"
        "Use Stop sound to stop playback. Only one clip plays at a time.",
    ),
    (
        "Record system audio",
        "Click Record to capture what is playing on your PC — YouTube, Meet, "
        "Spotify, and more.\n\n"
        "Click Stop, name the clip, and it is saved to Downloads\\NBoard and "
        "added to your sound list.",
    ),
    (
        "Controls and hotkeys",
        "• Listen locally — hear soundboard clips on your speakers (not your mic)\n"
        "• Play key — global hotkey to play or pause the last sound\n"
        "• Mic / Sounds / Master — volume sliders for each source\n"
        "• Mute mic — mute your microphone in the mix",
    ),
    (
        "You are ready",
        "Open Settings to verify your devices, then add your first sounds.\n\n"
        "Your config and recordings are saved in Downloads\\NBoard.",
    ),
]


class OnboardingDialog(ctk.CTkToplevel):
    def __init__(self, parent: ctk.CTk):
        super().__init__(parent)
        self.title("Welcome to N board")
        self.geometry("560x460")
        self.resizable(False, False)
        self.completed = False
        self._page = 0

        self.title_label = ctk.CTkLabel(
            self,
            text="",
            font=ctk.CTkFont(size=22, weight="bold"),
            anchor="w",
        )
        self.title_label.pack(fill="x", padx=24, pady=(24, 8))

        self.progress_label = ctk.CTkLabel(
            self,
            text="",
            text_color="gray70",
            anchor="w",
        )
        self.progress_label.pack(fill="x", padx=24, pady=(0, 8))

        self.body = ctk.CTkTextbox(self, height=240, wrap="word", activate_scrollbars=True)
        self.body.pack(fill="both", expand=True, padx=24, pady=(0, 16))
        self.body.configure(state="disabled")

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=24, pady=(0, 24))

        self.back_btn = ctk.CTkButton(
            footer,
            text="Back",
            width=100,
            fg_color="gray",
            command=self._back,
        )
        self.back_btn.pack(side="left")

        self.next_btn = ctk.CTkButton(
            footer,
            text="Next",
            width=120,
            command=self._next,
        )
        self.next_btn.pack(side="right")

        self.protocol("WM_DELETE_WINDOW", self._skip)
        self._render_page()
        prepare_modal_dialog(self, parent)

    def _render_page(self) -> None:
        title, body = ONBOARDING_PAGES[self._page]
        total = len(ONBOARDING_PAGES)
        self.title_label.configure(text=title)
        self.progress_label.configure(text=f"Step {self._page + 1} of {total}")
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        self.body.insert("1.0", body)
        self.body.configure(state="disabled")
        self.back_btn.configure(state="normal" if self._page > 0 else "disabled")
        self.next_btn.configure(text="Get started" if self._page == total - 1 else "Next")

    def _back(self) -> None:
        if self._page > 0:
            self._page -= 1
            self._render_page()

    def _next(self) -> None:
        if self._page < len(ONBOARDING_PAGES) - 1:
            self._page += 1
            self._render_page()
            return
        self._finish()

    def _skip(self) -> None:
        self._finish()

    def _finish(self) -> None:
        self.completed = True
        self.grab_release()
        self.destroy()


class SoundboardApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("N board")
        set_window_icon(self)
        self.geometry("680x580")
        self.minsize(520, 480)

        self.config_data = load_config()
        if not self.config_data.get("sounds"):
            self.config_data = {
                "sounds": [
                    {
                        "id": "demo1",
                        "name": "Demo Clip",
                        "source": "https://youtu.be/JGwWNGJdvx8?si=fIrSt23Ug-M6hUi1",
                        "source_type": "youtube",
                        "volume": 1.0,
                    }
                ],
                "mic_gain": 1.0,
                "sound_gain": 0.8,
                "master_volume": 1.0,
                "onboarding_complete": False,
            }
            save_config(self.config_data)
        self.sources: list[SoundSource] = config_to_sources(self.config_data)
        needs_id_save = any(not item.get("id") for item in self.config_data.get("sounds", []))
        self.sound_buttons: dict[str, SoundButton] = {}
        self._add_sound_btn: ctk.CTkButton | None = None
        self._grid_columns = 1
        self._grid_layout_job: str | None = None

        saved_mic = self.config_data.get("mic_device")
        saved_out = self.config_data.get("output_device")
        saved_listen = self.config_data.get("listen_device")
        monitor_enabled = bool(self.config_data.get("monitor_enabled", False))

        self.engine = AudioEngine(
            output_device=saved_out,
            mic_device=saved_mic,
            master_volume=float(self.config_data.get("master_volume", 1.0)),
            mic_gain=float(self.config_data.get("mic_gain", 1.0)),
            sound_gain=float(self.config_data.get("sound_gain", 0.8)),
            monitor_device=saved_listen or find_listen_device(exclude=saved_out),
            monitor_enabled=monitor_enabled,
        )
        if needs_id_save or self.engine.mic_device != saved_mic or self.engine.output_device != saved_out:
            self._persist_settings()
        self.engine.on_slot_finished = lambda sid: self.after(
            0, lambda s=sid: self._set_button_playing(s, False)
        )
        self._hotkey_vk = int(self.config_data.get("hotkey_vk", 0x56))
        self._hotkey_mode = self.config_data.get("hotkey_mode", "hold")
        if self._hotkey_mode not in ("hold", "press"):
            self._hotkey_mode = "hold"

        self._play_tokens: dict[str, int] = {}
        self._active_slot_id: str | None = None
        self._last_played_slot_id: str | None = None
        self._loading_slot_id: str | None = None
        self._updating_seek = False
        self._hotkey_hold = False
        self._hotkey_loading = False
        self._hotkey_listener = HotkeyListener(vk_code=self._hotkey_vk)
        if self.sources:
            self._last_played_slot_id = self.sources[0].id

        self.mic_var = ctk.StringVar()
        self.out_var = ctk.StringVar()
        self.listen_var = ctk.StringVar()
        self.monitor_var = ctk.BooleanVar(value=self.engine.monitor_enabled)
        self.mic_menu = None
        self.out_menu = None
        self.listen_menu = None
        self._recording_ui_active = False

        self._build_ui()
        self._populate_device_menus()
        self._refresh_sound_grid()
        self.after(0, self._start_engine)
        self._hotkey_listener.start()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._maybe_show_onboarding)

    def _maybe_show_onboarding(self) -> None:
        if self.config_data.get("onboarding_complete"):
            return
        dialog = OnboardingDialog(self)
        self.wait_window(dialog)
        if dialog.completed:
            self.config_data["onboarding_complete"] = True
            self._persist_settings()

    def _build_ui(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(16, 8))

        ctk.CTkLabel(
            header,
            text="N board",
            font=ctk.CTkFont(size=24, weight="bold"),
        ).pack(side="left")

        btn_frame = ctk.CTkFrame(header, fg_color="transparent")
        btn_frame.pack(side="right")

        self.record_btn = ctk.CTkButton(
            btn_frame,
            text="Record",
            width=90,
            command=self._toggle_recording,
        )
        self.record_btn.pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_frame,
            text="Settings",
            width=90,
            command=self._open_settings,
        ).pack(side="left", padx=(0, 8))

        ctk.CTkButton(
            btn_frame,
            text="Stop sound",
            width=120,
            fg_color="#c0392b",
            hover_color="#922b21",
            command=self._stop_all,
        ).pack(side="left")

        settings = ctk.CTkFrame(self)
        settings.pack(fill="x", padx=16, pady=8)

        row_hotkey = ctk.CTkFrame(settings, fg_color="transparent")
        row_hotkey.pack(fill="x", padx=12, pady=(12, 6))

        ctk.CTkLabel(row_hotkey, text="Play key:", width=90, anchor="w").pack(side="left")
        self.hotkey_btn = ctk.CTkButton(
            row_hotkey,
            text=vk_to_label(self._hotkey_vk),
            width=120,
            command=self._begin_hotkey_capture,
        )
        self.hotkey_btn.pack(side="left", padx=(0, 16))

        ctk.CTkLabel(row_hotkey, text="Mode:", anchor="w").pack(side="left")
        self.hotkey_mode_var = ctk.StringVar(value="Hold" if self._hotkey_mode == "hold" else "Press")
        self.hotkey_mode_menu = ctk.CTkOptionMenu(
            row_hotkey,
            variable=self.hotkey_mode_var,
            values=["Hold", "Press"],
            width=120,
            command=self._on_hotkey_mode_changed,
        )
        self.hotkey_mode_menu.pack(side="left")

        row3 = ctk.CTkFrame(settings, fg_color="transparent")
        row3.pack(fill="x", padx=12, pady=(6, 12))

        self.mic_mute_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(row3, text="Mute mic", variable=self.mic_mute_var, command=self._on_mic_mute).pack(side="left", padx=(0, 16))
        ctk.CTkCheckBox(
            row3,
            text="Listen locally",
            variable=self.monitor_var,
            command=self._on_monitor_toggle,
        ).pack(side="left", padx=(0, 20))

        ctk.CTkLabel(row3, text="Mic").pack(side="left")
        self.mic_gain_slider = ctk.CTkSlider(row3, from_=0, to=2, number_of_steps=40, width=120, command=self._on_mic_gain)
        self.mic_gain_slider.set(float(self.config_data.get("mic_gain", 1.0)))
        self.mic_gain_slider.pack(side="left", padx=8)

        ctk.CTkLabel(row3, text="Sounds").pack(side="left", padx=(12, 0))
        self.sound_gain_slider = ctk.CTkSlider(row3, from_=0, to=2, number_of_steps=40, width=120, command=self._on_sound_gain)
        self.sound_gain_slider.set(float(self.config_data.get("sound_gain", 0.8)))
        self.sound_gain_slider.pack(side="left", padx=8)

        ctk.CTkLabel(row3, text="Master").pack(side="left", padx=(12, 0))
        self.master_slider = ctk.CTkSlider(row3, from_=0, to=2, number_of_steps=40, width=120, command=self._on_master_volume)
        self.master_slider.set(float(self.config_data.get("master_volume", 1.0)))
        self.master_slider.pack(side="left", padx=8)

        self.player_frame = ctk.CTkFrame(self)
        self.player_frame.pack(fill="x", padx=16, pady=(0, 8))

        self.now_playing_label = ctk.CTkLabel(
            self.player_frame,
            text="No sound playing",
            anchor="w",
            font=ctk.CTkFont(size=13, weight="bold"),
        )
        self.now_playing_label.pack(fill="x", padx=12, pady=(10, 4))

        seek_row = ctk.CTkFrame(self.player_frame, fg_color="transparent")
        seek_row.pack(fill="x", padx=12, pady=(0, 10))

        self.play_pause_btn = ctk.CTkButton(
            seek_row,
            text="▶",
            width=36,
            height=28,
            font=ctk.CTkFont(size=16),
            command=self._on_play_pause,
            state="disabled",
        )
        self.play_pause_btn.pack(side="left", padx=(0, 6))

        self.time_current_label = ctk.CTkLabel(seek_row, text="0:00", width=42)
        self.time_current_label.pack(side="left")

        self.seek_slider = ctk.CTkSlider(
            seek_row,
            from_=0,
            to=1000,
            number_of_steps=1000,
            command=self._on_seek,
        )
        self.seek_slider.set(0)
        self.seek_slider.pack(side="left", fill="x", expand=True, padx=8)

        self.time_total_label = ctk.CTkLabel(seek_row, text="0:00", width=42)
        self.time_total_label.pack(side="left")

        self.grid_frame = ctk.CTkScrollableFrame(self, label_text="Sounds")
        self.grid_frame.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        self.grid_frame.bind("<Configure>", self._schedule_sound_grid_layout, add="+")

        self.status_label = ctk.CTkLabel(self, text="Starting audio engine...", anchor="w")
        self.status_label.pack(fill="x", padx=16, pady=(0, 12))
        self.hotkey_hint_label = ctk.CTkLabel(
            self,
            text="",
            anchor="w",
            text_color="gray70",
            font=ctk.CTkFont(size=12),
        )
        self.hotkey_hint_label.pack(fill="x", padx=16, pady=(0, 12))
        self._update_hotkey_hint()
        self.after(30, self._poll_hotkeys)
        self.after(200, self._poll_playback)

    def _poll_hotkeys(self) -> None:
        for event in self._hotkey_listener.poll():
            if event == "capture:cancel":
                self._reset_hotkey_button()
                continue
            if event.startswith("capture:"):
                self._apply_captured_hotkey(int(event.split(":", 1)[1]))
                continue
            if event == "press":
                if self._hotkey_mode == "hold":
                    self._hotkey_press()
                else:
                    self._hotkey_toggle()
            elif event == "release" and self._hotkey_mode == "hold":
                self._hotkey_release()
        interval = 30 if self._hotkey_listener.capturing else 80
        self.after(interval, self._poll_hotkeys)

    def _reset_hotkey_button(self) -> None:
        self.hotkey_btn.configure(
            text=vk_to_label(self._hotkey_vk),
            fg_color=ctk.ThemeManager.theme["CTkButton"]["fg_color"],
        )

    def _begin_hotkey_capture(self) -> None:
        if self._hotkey_listener.capturing:
            self._hotkey_listener.cancel_capture()
            self._reset_hotkey_button()
            return
        self.hotkey_btn.configure(text="Press a key...", fg_color="#2980b9")
        self._hotkey_listener.begin_capture()

    def _apply_captured_hotkey(self, vk_code: int) -> None:
        self._hotkey_vk = vk_code
        self._hotkey_listener.set_vk_code(vk_code)
        self._reset_hotkey_button()
        self._update_hotkey_hint()
        self.after(0, self._persist_settings)

    def _update_hotkey_hint(self) -> None:
        key = vk_to_label(self._hotkey_vk)
        if self._hotkey_mode == "hold":
            text = f"Hold {key} anywhere to play the last sound. Release to pause."
        else:
            text = f"Press {key} anywhere to toggle the last sound play/pause."
        self.hotkey_hint_label.configure(text=text)

    def _hotkey_status_text(self) -> str:
        key = vk_to_label(self._hotkey_vk)
        if not self._hotkey_listener.installed:
            return "Hotkey unavailable"
        if self._hotkey_mode == "hold":
            return f"Hold {key} for last sound"
        return f"Press {key} to toggle last sound"

    def _on_hotkey_mode_changed(self, label: str) -> None:
        self._hotkey_mode = "hold" if label == "Hold" else "press"
        self._hotkey_hold = False
        self._update_hotkey_hint()
        self._persist_settings()

    def _hotkey_toggle(self) -> None:
        source = self._find_source(self._last_played_slot_id)
        if source is None:
            return

        slot_id = source.id
        if slot_id in self.engine.get_active_slots() and not self.engine.is_slot_paused(slot_id):
            self._hotkey_release()
        else:
            self._hotkey_press()

    def _find_source(self, slot_id: str | None) -> SoundSource | None:
        if not slot_id:
            return None
        for source in self.sources:
            if source.id == slot_id:
                return source
        return None

    def _begin_play(self, source: SoundSource, *, from_hotkey: bool = False) -> None:
        self._hotkey_loading = from_hotkey
        self._stop_other_sounds(except_slot=source.id)

        token = self._play_tokens.get(source.id, 0) + 1
        self._play_tokens[source.id] = token
        self._loading_slot_id = source.id
        self._active_slot_id = source.id
        self._set_button_playing(source.id, True)
        for sid, btn in self.sound_buttons.items():
            if sid != source.id:
                btn.set_playing(False)
        if not from_hotkey:
            self._set_status(f"Loading: {source.name}...")

        def work() -> None:
            try:
                if self._play_tokens.get(source.id) != token:
                    return
                self.engine.play_slot(
                    source.id,
                    source.source,
                    source.source_type,
                    volume=source.volume,
                    start_time=source.start_time,
                    end_time=source.end_time,
                )
                if self._play_tokens.get(source.id) != token:
                    self.engine.stop_slot(source.id)
                    return
                self.after(0, lambda s=source.id, n=source.name: self._on_play_started(s, n))
            except Exception as exc:
                self.after(0, lambda e=exc, s=source.id: self._on_play_failed(s, e))

        threading.Thread(target=work, daemon=True).start()

    def _hotkey_press(self) -> None:
        self._hotkey_hold = self._hotkey_mode == "hold"
        source = self._find_source(self._last_played_slot_id)
        if source is None:
            return

        slot_id = source.id
        if slot_id in self.engine.get_active_slots():
            if self.engine.is_slot_paused(slot_id):
                self.engine.resume_slot(slot_id)
                self._active_slot_id = slot_id
                self._set_button_playing(slot_id, True)
                self._update_transport_button(playing=True)
                self._set_status(f"Playing: {source.name}")
            return

        if self._loading_slot_id == slot_id:
            return

        self._begin_play(source, from_hotkey=True)

    def _hotkey_release(self) -> None:
        self._hotkey_hold = False
        slot_id = self._last_played_slot_id
        if not slot_id:
            return
        if slot_id not in self.engine.get_active_slots():
            return
        if self.engine.is_slot_paused(slot_id):
            return

        self.engine.pause_slot(slot_id)
        self._active_slot_id = slot_id
        self._set_button_playing(slot_id, True)
        self._update_transport_button(playing=False)
        self._set_status(f"Paused: {self._source_name(slot_id)}")

    def _source_name(self, slot_id: str | None) -> str:
        if not slot_id:
            return "No sound playing"
        for source in self.sources:
            if source.id == slot_id:
                return source.name
        return "Playing"

    def _reset_seekbar(self) -> None:
        self._updating_seek = True
        self.seek_slider.set(0)
        self._updating_seek = False
        self.time_current_label.configure(text="0:00")
        self.time_total_label.configure(text="0:00")
        self.now_playing_label.configure(text="No sound playing")
        self._update_transport_button(enabled=False)

    def _update_transport_button(self, *, playing: bool | None = None, enabled: bool | None = None) -> None:
        if self._loading_slot_id:
            self.play_pause_btn.configure(state="disabled", text="▶")
            return
        if enabled is False or (enabled is None and not self._active_slot_id):
            self.play_pause_btn.configure(state="disabled", text="▶")
            return
        self.play_pause_btn.configure(state="normal")
        if playing is None:
            playing = bool(
                self._active_slot_id and not self.engine.is_slot_paused(self._active_slot_id)
            )
        self.play_pause_btn.configure(text="⏸" if playing else "▶")

    def _on_play_pause(self) -> None:
        if not self._active_slot_id:
            return
        name = self._source_name(self._active_slot_id)
        if self.engine.is_slot_paused(self._active_slot_id):
            self.engine.resume_slot(self._active_slot_id)
            self._update_transport_button(playing=True)
            self._set_status(f"Playing: {name}")
        else:
            self.engine.pause_slot(self._active_slot_id)
            self._update_transport_button(playing=False)
            self._set_status(f"Paused: {name}")

    def _on_seek(self, value: float) -> None:
        if self._updating_seek or not self._active_slot_id:
            return
        self.engine.seek_slot(self._active_slot_id, float(value) / 1000.0)

    def _poll_playback(self) -> None:
        if self._recording_ui_active:
            if self.engine.is_recording():
                self._set_status(f"Recording system audio... {format_time(self.engine.recording_duration())}")
            else:
                self._finish_recording()
        elif self._loading_slot_id:
            self.now_playing_label.configure(text=f"Loading: {self._source_name(self._loading_slot_id)}...")
            self._update_transport_button(enabled=False)
        else:
            info = self.engine.get_playback_info()
            if info:
                self._active_slot_id = info["slot_id"]
                paused = info.get("paused", False)
                title = self._source_name(info["slot_id"])
                self.now_playing_label.configure(text=f"Paused: {title}" if paused else title)
                self._updating_seek = True
                self.seek_slider.set(info["ratio"] * 1000)
                self._updating_seek = False
                self.time_current_label.configure(text=format_time(info["position_sec"]))
                self.time_total_label.configure(text=format_time(info["duration_sec"]))
                self._update_transport_button(playing=not paused)
            elif not self.engine.get_active_slots():
                self._active_slot_id = None
                self._reset_seekbar()
        self.after(200, self._poll_playback)

    def _stop_other_sounds(self, except_slot: str | None = None) -> None:
        for slot_id in list(self.engine.get_active_slots()):
            if slot_id == except_slot:
                continue
            self._play_tokens[slot_id] = self._play_tokens.get(slot_id, 0) + 1
            self._set_button_playing(slot_id, False)
            self.engine.stop_slot(slot_id)

    def _populate_device_menus(self) -> None:
        self._input_devices = list_input_devices()
        self._output_devices = list_output_devices()
        self._listen_devices = [
            (i, name)
            for i, name in self._output_devices
            if "cable" not in name.lower() and "vb-audio" not in name.lower()
        ]

        mic_labels = [f"[{i}] {name}" for i, name in self._input_devices]
        out_labels = [f"[{i}] {name}" for i, name in self._output_devices]
        listen_labels = [f"[{i}] {name}" for i, name in self._listen_devices]

        mic_idx = self.engine.mic_device
        out_idx = self.engine.output_device
        listen_idx = self.engine.monitor_device

        mic_label = next((l for i, l in zip([i for i, _ in self._input_devices], mic_labels) if i == mic_idx), mic_labels[0] if mic_labels else "")
        out_label = next((l for i, l in zip([i for i, _ in self._output_devices], out_labels) if i == out_idx), out_labels[0] if out_labels else "")
        listen_label = next(
            (l for i, l in zip([i for i, _ in self._listen_devices], listen_labels) if i == listen_idx),
            listen_labels[0] if listen_labels else "",
        )

        if self.mic_menu is not None:
            self.mic_menu.configure(values=mic_labels or ["No inputs found"])
        if self.out_menu is not None:
            self.out_menu.configure(values=out_labels or ["No outputs found"])
        if self.listen_menu is not None:
            self.listen_menu.configure(values=listen_labels or ["No speakers found"])

        self.mic_var.set(mic_label)
        self.out_var.set(out_label)
        self.listen_var.set(listen_label)

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self)
        self.wait_window(dialog)

    def _device_index_from_label(self, label: str) -> int | None:
        if label.startswith("[") and "]" in label:
            try:
                return int(label[1 : label.index("]")])
            except ValueError:
                pass
        return None

    def _sound_grid_column_count(self) -> int:
        self.grid_frame.update_idletasks()
        width = self.grid_frame.winfo_width()
        if width <= 1:
            width = max(self.winfo_width() - 32, BUTTON_SIZE[0] + TILE_PADX)
        tile_span = BUTTON_SIZE[0] + TILE_PADX
        return max(1, width // tile_span)

    def _schedule_sound_grid_layout(self, _event=None) -> None:
        if self._grid_layout_job is not None:
            self.after_cancel(self._grid_layout_job)
        self._grid_layout_job = self.after(80, self._layout_sound_grid)

    def _layout_sound_grid(self) -> None:
        self._grid_layout_job = None
        if not self.grid_frame.winfo_exists():
            return

        columns = self._sound_grid_column_count()
        self._grid_columns = columns

        if self._add_sound_btn is not None and self._add_sound_btn.winfo_exists():
            self._add_sound_btn.grid(row=0, column=0, padx=8, pady=8)

        for idx, source in enumerate(self.sources):
            btn = self.sound_buttons.get(source.id)
            if btn is None or not btn.winfo_exists():
                continue
            row, col = divmod(idx + 1, columns)
            btn.grid(row=row, column=col, padx=8, pady=8)

        for col in range(max(columns, 12)):
            if col < columns:
                self.grid_frame.grid_columnconfigure(col, weight=1, uniform="sound_col")
            else:
                self.grid_frame.grid_columnconfigure(col, weight=0, uniform="")

        for btn in self.sound_buttons.values():
            btn._title.refresh()

    def _refresh_sound_grid(self) -> None:
        for widget in self.grid_frame.winfo_children():
            widget.destroy()
        self.sound_buttons.clear()

        self._add_sound_btn = ctk.CTkButton(
            self.grid_frame,
            text="+",
            width=BUTTON_SIZE[0],
            height=BUTTON_SIZE[1],
            font=ctk.CTkFont(size=28),
            fg_color="gray30",
            hover_color="gray40",
            command=self._add_sound,
        )

        for source in self.sources:
            btn = SoundButton(
                self.grid_frame,
                source=source,
                on_play=self._on_sound_play,
                on_edit=self._edit_sound,
                on_delete=self._delete_sound,
            )
            self.sound_buttons[source.id] = btn

        self._layout_sound_grid()

    def _start_engine(self) -> None:
        try:
            self.engine.start_engine()
            mic = sd_name(self.engine.mic_device)
            out = sd_name(self.engine.output_device)
            hotkey = self._hotkey_status_text()
            self._set_status(f"Ready — Mic: {mic} → Output: {out} | {hotkey}")
        except Exception as exc:
            self._set_status(f"Engine error: {exc}")

    def _set_status(self, text: str) -> None:
        self.status_label.configure(text=text)

    def _on_sound_play(self, source: SoundSource, stop_only: bool = False) -> None:
        if not stop_only and self._loading_slot_id == source.id:
            return

        if stop_only or source.id in self.engine.get_active_slots():
            self._play_tokens[source.id] = self._play_tokens.get(source.id, 0) + 1
            self._loading_slot_id = None
            self._active_slot_id = None
            self._set_button_playing(source.id, False)
            self._set_status("Ready")
            self._reset_seekbar()
            threading.Thread(
                target=lambda sid=source.id: self.engine.stop_slot(sid),
                daemon=True,
            ).start()
            return

        self._begin_play(source)

    def _on_play_started(self, slot_id: str, name: str) -> None:
        self._loading_slot_id = None
        self._last_played_slot_id = slot_id
        if slot_id in self.engine.get_active_slots():
            self._active_slot_id = slot_id
            self._set_button_playing(slot_id, True)
            info = self.engine.get_playback_info(slot_id)
            if info:
                self._updating_seek = True
                self.seek_slider.set(0)
                self._updating_seek = False
                self.time_total_label.configure(text=format_time(info["duration_sec"]))
            if self._hotkey_loading and self._hotkey_mode == "hold" and not self._hotkey_hold:
                self.engine.pause_slot(slot_id)
                self._update_transport_button(playing=False)
                self._set_status(f"Paused: {name}")
            else:
                self._update_transport_button(playing=True)
                self._set_status(f"Playing: {name}")
            self._hotkey_loading = False
        else:
            self._set_button_playing(slot_id, False)
            self._hotkey_loading = False

    def _on_play_failed(self, slot_id: str, exc: Exception) -> None:
        self._loading_slot_id = None
        self._active_slot_id = None
        self._set_button_playing(slot_id, False)
        self._reset_seekbar()
        messagebox.showerror("Playback error", str(exc))
        self._set_status("Ready")

    def _set_button_playing(self, slot_id: str, playing: bool) -> None:
        btn = self.sound_buttons.get(slot_id)
        if btn:
            btn.set_playing(playing)
        if not playing and slot_id == self._active_slot_id and not self.engine.get_active_slots():
            self._active_slot_id = None
            self._reset_seekbar()
        if not playing and not self.engine.get_active_slots():
            self._set_status("Ready")
            self._update_transport_button(enabled=False)

    def _stop_all(self) -> None:
        for slot_id in list(self._play_tokens):
            self._play_tokens[slot_id] = self._play_tokens.get(slot_id, 0) + 1
        self._loading_slot_id = None
        self._active_slot_id = None
        for btn in self.sound_buttons.values():
            btn.set_playing(False)
        self._reset_seekbar()
        self._set_status("Stopped all sounds — mic still live")
        threading.Thread(target=self.engine.stop_all, daemon=True).start()

    def _toggle_recording(self) -> None:
        if self.engine.is_recording():
            self._finish_recording()
            return
        try:
            self.engine.start_recording()
        except RuntimeError as exc:
            messagebox.showerror("Record", str(exc), parent=self)
            return
        self._recording_ui_active = True
        self.record_btn.configure(text="Stop", fg_color="#c0392b", hover_color="#922b21")
        self._set_status("Recording system audio... 0:00")

    def _finish_recording(self) -> None:
        if not self._recording_ui_active:
            return
        self._recording_ui_active = False

        duration = self.engine.recording_duration()
        try:
            samples = self.engine.stop_recording()
        except RuntimeError as exc:
            messagebox.showerror("Record failed", str(exc), parent=self)
            self._set_status("Recording failed")
            return
        self.record_btn.configure(
            text="Record",
            fg_color=ctk.ThemeManager.theme["CTkButton"]["fg_color"],
            hover_color=ctk.ThemeManager.theme["CTkButton"]["hover_color"],
        )

        min_samples = int(SAMPLE_RATE * 0.1)
        if samples is None or samples.size < min_samples:
            self._set_status("Recording too short — not saved")
            return

        duration_sec = duration or samples.size / SAMPLE_RATE
        default_name = f"Recording {datetime.now().strftime('%H-%M-%S')}"
        dialog = SaveRecordingDialog(self, default_name, duration_sec)
        self.wait_window(dialog)
        if not dialog.result:
            self._set_status("Recording discarded")
            return

        name = dialog.result
        base = safe_recording_filename(name)
        folder = recordings_dir()
        path = folder / f"{base}.wav"
        counter = 1
        while path.exists():
            path = folder / f"{base}_{counter}.wav"
            counter += 1

        try:
            save_wav_mono(path, samples)
        except OSError as exc:
            messagebox.showerror("Save failed", str(exc), parent=self)
            self._set_status("Could not save recording")
            return

        source = SoundSource(
            id=str(uuid.uuid4())[:8],
            name=name,
            source=str(path),
            source_type=SourceType.FILE,
            volume=1.0,
        )
        self.sources.insert(0, source)
        self._persist()
        self._refresh_sound_grid()
        self._set_status(f"Saved: {name} → {path}")

    def _add_sound(self) -> None:
        dialog = AddSoundDialog(self)
        self.wait_window(dialog)
        if dialog.result:
            self.sources.append(dialog.result)
            self._persist()
            self._refresh_sound_grid()

    def _edit_sound(self, source: SoundSource) -> None:
        dialog = AddSoundDialog(self, source=source)
        self.wait_window(dialog)
        if dialog.result:
            for i, s in enumerate(self.sources):
                if s.id == source.id:
                    self.sources[i] = dialog.result
                    break
            self._persist()
            self._refresh_sound_grid()

    def _delete_sound(self, source: SoundSource) -> None:
        if messagebox.askyesno("Delete sound", f"Remove '{source.name}'?"):
            self.engine.stop_slot(source.id)
            file_error = try_delete_recording_file(source)
            self.sources = [s for s in self.sources if s.id != source.id]
            self._persist()
            self._refresh_sound_grid()
            if file_error:
                messagebox.showwarning(
                    "Delete file",
                    f"Removed from N board, but the file could not be deleted:\n{file_error}",
                )

    def _restart_engine(self) -> None:
        was_running = self.engine.is_running
        self.engine.stop_engine()
        if was_running:
            try:
                self.engine.start_engine()
                self._set_status("Devices updated")
            except Exception as exc:
                self._set_status(f"Engine error: {exc}")

    def _apply_devices(self, mic_idx: int | None, out_idx: int | None) -> None:
        mic, out = find_compatible_devices(mic_idx, out_idx)
        self.engine.mic_device = mic
        self.engine.output_device = out
        if self.engine.monitor_device == out or self.engine.monitor_device is None:
            self.engine.monitor_device = find_listen_device(exclude=out)
        self._populate_device_menus()
        self._persist_settings()
        self._restart_engine()

    def _on_listen_changed(self, label: str) -> None:
        idx = self._device_index_from_label(label)
        if idx is not None:
            self.engine.set_monitor_device(idx)
            self._persist_settings()

    def _on_monitor_toggle(self) -> None:
        enabled = self.monitor_var.get()
        self.engine.set_monitor_enabled(enabled)
        self._persist_settings()
        if enabled and self.engine.monitor_device is None:
            messagebox.showwarning(
                "No listen device",
                "Choose speakers or headphones under Listen on.",
            )

    def _on_mic_changed(self, label: str) -> None:
        idx = self._device_index_from_label(label)
        if idx is not None:
            self._apply_devices(idx, self.engine.output_device)

    def _on_output_changed(self, label: str) -> None:
        idx = self._device_index_from_label(label)
        if idx is not None:
            self._apply_devices(self.engine.mic_device, idx)

    def _on_mic_mute(self) -> None:
        self.engine.set_mic_muted(self.mic_mute_var.get())

    def _on_mic_gain(self, value: float) -> None:
        self.engine.mic_gain = value
        self._persist_settings()

    def _on_sound_gain(self, value: float) -> None:
        self.engine.sound_gain = value
        self._persist_settings()

    def _on_master_volume(self, value: float) -> None:
        self.engine.master_volume = value
        self._persist_settings()

    def _persist_settings(self) -> None:
        settings = {
            "mic_device": self.engine.mic_device,
            "output_device": self.engine.output_device,
            "listen_device": self.engine.monitor_device,
            "monitor_enabled": self.engine.monitor_enabled,
            "mic_gain": self.engine.mic_gain,
            "sound_gain": self.engine.sound_gain,
            "master_volume": self.engine.master_volume,
            "hotkey_vk": self._hotkey_vk,
            "hotkey_mode": self._hotkey_mode,
            "onboarding_complete": bool(self.config_data.get("onboarding_complete", False)),
        }
        save_config(sources_to_config(self.sources, settings))

    def _persist(self) -> None:
        self._persist_settings()

    def bring_to_front(self) -> None:
        if self.state() == "iconic":
            self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.after(50, lambda: self.attributes("-topmost", False))
        self.focus_force()

    def _on_close(self) -> None:
        self._hotkey_listener.stop()
        if self.engine.is_recording():
            self.engine.stop_recording()
        self.engine.stop_engine()
        self._persist_settings()
        self.destroy()


def sd_name(device_index: int | None) -> str:
    import sounddevice as sd

    if device_index is None:
        return "None"
    try:
        return sd.query_devices(device_index)["name"]
    except Exception:
        return str(device_index)


def main() -> None:
    app_ref: list[SoundboardApp] = []

    def on_activate() -> None:
        if app_ref:
            app_ref[0].after(0, app_ref[0].bring_to_front)

    enforce_single_instance(on_activate)
    app = SoundboardApp()
    app_ref.append(app)
    app.mainloop()


if __name__ == "__main__":
    main()
