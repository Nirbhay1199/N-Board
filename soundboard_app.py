"""Windows soundboard GUI — mic + sound mixing to virtual cable output."""

from __future__ import annotations

import json
import os
import sys
import threading
import uuid
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox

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
)
from hotkey_listener import HOTKEY_CHOICES, HotkeyListener, label_to_vk, vk_to_label

CONFIG_DIR = Path(os.environ.get("APPDATA", ".")) / "SoundBoard"
CONFIG_PATH = CONFIG_DIR / "config.json"
COLUMNS = 4
BUTTON_SIZE = (140, 80)


def format_time(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes}:{secs:02d}"


def load_config() -> dict:
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            pass
    return {}


def save_config(data: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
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


class SoundButton(ctk.CTkButton):
    def __init__(self, master, source: SoundSource, on_play, on_edit, on_delete, **kwargs):
        super().__init__(
            master,
            text=source.name,
            width=BUTTON_SIZE[0],
            height=BUTTON_SIZE[1],
            font=ctk.CTkFont(size=14, weight="bold"),
            **kwargs,
        )
        self.source = source
        self._playing = False
        self._on_play = on_play
        self._on_edit = on_edit
        self._on_delete = on_delete

        self.configure(command=self._handle_click)
        self.bind("<Button-3>", self._show_context_menu)

    def _handle_click(self) -> None:
        self._on_play(self.source)

    def _show_context_menu(self, event) -> None:
        menu = tk.Menu(self, tearoff=0)
        menu.add_command(label="Edit", command=lambda: self._on_edit(self.source))
        menu.add_command(label="Delete", command=lambda: self._on_delete(self.source))
        menu.add_separator()
        menu.add_command(label="Stop", command=lambda: self._on_play(self.source, stop_only=True))
        menu.tk_popup(event.x_root, event.y_root)

    def set_playing(self, playing: bool) -> None:
        self._playing = playing
        if playing:
            self.configure(fg_color=("#2ecc71", "#27ae60"), hover_color=("#27ae60", "#1e8449"))
        else:
            self.configure(fg_color=ctk.ThemeManager.theme["CTkButton"]["fg_color"])
            self.configure(hover_color=ctk.ThemeManager.theme["CTkButton"]["hover_color"])


class AddSoundDialog(ctk.CTkToplevel):
    def __init__(self, parent, source: SoundSource | None = None):
        super().__init__(parent)
        self.title("Edit Sound" if source else "Add Sound")
        self.geometry("480x490")
        self.resizable(False, False)
        self.grab_set()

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

        ctk.CTkLabel(content, text="Source path or URL").pack(anchor="w", padx=20)
        source_row = ctk.CTkFrame(content, fg_color="transparent")
        source_row.pack(fill="x", padx=20, pady=(4, 10))
        self.source_entry = ctk.CTkEntry(source_row, width=340)
        self.source_entry.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(source_row, text="Browse", width=80, height=32, command=self._browse).pack(side="left", padx=(8, 0))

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
            self.source_entry.insert(0, source.source)
            self.volume_slider.set(source.volume)
            if source.start_time is not None:
                self.start_time_entry.insert(0, format_timestamp(source.start_time))
            if source.end_time is not None:
                self.end_time_entry.insert(0, format_timestamp(source.end_time))
            self._edit_id = source.id
        else:
            self._edit_id = None

        self._on_type_changed()
        self.after(100, self.name_entry.focus)

    def _on_type_changed(self) -> None:
        if self.type_var.get() == "youtube":
            self.timestamp_frame.pack(fill="x", padx=20, pady=(0, 10), before=self.volume_label)
        else:
            self.timestamp_frame.pack_forget()

    def _browse(self) -> None:
        path = filedialog.askopenfilename(
            title="Select audio file",
            filetypes=[
                ("Audio", "*.mp3 *.wav *.ogg *.flac *.m4a *.aac *.wma"),
                ("All files", "*.*"),
            ],
        )
        if path:
            self.source_entry.delete(0, "end")
            self.source_entry.insert(0, path)
            if not self.name_entry.get().strip():
                self.name_entry.insert(0, Path(path).stem)

    def _save(self) -> None:
        name = self.name_entry.get().strip()
        source = self.source_entry.get().strip()
        if not name or not source:
            messagebox.showwarning("Missing fields", "Name and source are required.", parent=self)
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


class SoundboardApp(ctk.CTk):
    def __init__(self):
        super().__init__()

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        self.title("Sound Board")
        self.geometry("680x700")
        self.minsize(520, 560)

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
            }
            save_config(self.config_data)
        self.sources: list[SoundSource] = config_to_sources(self.config_data)
        needs_id_save = any(not item.get("id") for item in self.config_data.get("sounds", []))
        self.sound_buttons: dict[str, SoundButton] = {}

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

        self._build_ui()
        self._refresh_sound_grid()
        self.after(0, self._start_engine)
        self._hotkey_listener.start()

        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self) -> None:
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=16, pady=(16, 8))

        ctk.CTkLabel(
            header,
            text="Sound Board",
            font=ctk.CTkFont(size=24, weight="bold"),
        ).pack(side="left")

        ctk.CTkButton(
            header,
            text="Stop All Sounds",
            width=120,
            fg_color="#c0392b",
            hover_color="#922b21",
            command=self._stop_all,
        ).pack(side="right")

        settings = ctk.CTkFrame(self)
        settings.pack(fill="x", padx=16, pady=8)

        row1 = ctk.CTkFrame(settings, fg_color="transparent")
        row1.pack(fill="x", padx=12, pady=(12, 6))

        ctk.CTkLabel(row1, text="Microphone:", width=90, anchor="w").pack(side="left")
        self.mic_var = ctk.StringVar()
        self.mic_menu = ctk.CTkOptionMenu(row1, variable=self.mic_var, width=420, command=self._on_mic_changed)
        self.mic_menu.pack(side="left", fill="x", expand=True)

        row2 = ctk.CTkFrame(settings, fg_color="transparent")
        row2.pack(fill="x", padx=12, pady=6)

        ctk.CTkLabel(row2, text="Output:", width=90, anchor="w").pack(side="left")
        self.out_var = ctk.StringVar()
        self.out_menu = ctk.CTkOptionMenu(row2, variable=self.out_var, width=420, command=self._on_output_changed)
        self.out_menu.pack(side="left", fill="x", expand=True)

        row_listen = ctk.CTkFrame(settings, fg_color="transparent")
        row_listen.pack(fill="x", padx=12, pady=6)

        ctk.CTkLabel(row_listen, text="Listen on:", width=90, anchor="w").pack(side="left")
        self.listen_var = ctk.StringVar()
        self.listen_menu = ctk.CTkOptionMenu(
            row_listen,
            variable=self.listen_var,
            width=300,
            command=self._on_listen_changed,
        )
        self.listen_menu.pack(side="left", fill="x", expand=True, padx=(0, 12))

        self.monitor_var = ctk.BooleanVar(value=self.engine.monitor_enabled)
        ctk.CTkCheckBox(
            row_listen,
            text="Listen locally",
            variable=self.monitor_var,
            command=self._on_monitor_toggle,
        ).pack(side="left")

        row_hotkey = ctk.CTkFrame(settings, fg_color="transparent")
        row_hotkey.pack(fill="x", padx=12, pady=6)

        ctk.CTkLabel(row_hotkey, text="Play key:", width=90, anchor="w").pack(side="left")
        self.hotkey_var = ctk.StringVar(value=vk_to_label(self._hotkey_vk))
        self.hotkey_menu = ctk.CTkOptionMenu(
            row_hotkey,
            variable=self.hotkey_var,
            values=[label for label, _ in HOTKEY_CHOICES],
            width=90,
            command=self._on_hotkey_key_changed,
        )
        self.hotkey_menu.pack(side="left", padx=(0, 16))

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
        ctk.CTkCheckBox(row3, text="Mute mic", variable=self.mic_mute_var, command=self._on_mic_mute).pack(side="left", padx=(0, 20))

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

        self._populate_device_menus()

        toolbar = ctk.CTkFrame(self, fg_color="transparent")
        toolbar.pack(fill="x", padx=16, pady=(4, 8))
        ctk.CTkButton(toolbar, text="+ Add Sound", command=self._add_sound).pack(side="left")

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
        self.after(200, self._poll_playback)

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

    def _on_hotkey_key_changed(self, label: str) -> None:
        self._hotkey_vk = label_to_vk(label)
        self._hotkey_listener.set_vk_code(self._hotkey_vk)
        self._update_hotkey_hint()
        self._persist_settings()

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
        for event in self._hotkey_listener.poll():
            if event == "press":
                if self._hotkey_mode == "hold":
                    self._hotkey_press()
                else:
                    self._hotkey_toggle()
            elif event == "release" and self._hotkey_mode == "hold":
                self._hotkey_release()

        if self._loading_slot_id:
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

        self.mic_menu.configure(values=mic_labels or ["No inputs found"])
        self.out_menu.configure(values=out_labels or ["No outputs found"])
        self.listen_menu.configure(values=listen_labels or ["No speakers found"])

        mic_idx = self.engine.mic_device
        out_idx = self.engine.output_device
        listen_idx = self.engine.monitor_device

        mic_label = next((l for i, l in zip([i for i, _ in self._input_devices], mic_labels) if i == mic_idx), mic_labels[0] if mic_labels else "")
        out_label = next((l for i, l in zip([i for i, _ in self._output_devices], out_labels) if i == out_idx), out_labels[0] if out_labels else "")
        listen_label = next(
            (l for i, l in zip([i for i, _ in self._listen_devices], listen_labels) if i == listen_idx),
            listen_labels[0] if listen_labels else "",
        )

        self.mic_var.set(mic_label)
        self.out_var.set(out_label)
        self.listen_var.set(listen_label)

    def _device_index_from_label(self, label: str) -> int | None:
        if label.startswith("[") and "]" in label:
            try:
                return int(label[1 : label.index("]")])
            except ValueError:
                pass
        return None

    def _refresh_sound_grid(self) -> None:
        for widget in self.grid_frame.winfo_children():
            widget.destroy()
        self.sound_buttons.clear()

        for idx, source in enumerate(self.sources):
            row, col = divmod(idx, COLUMNS)
            btn = SoundButton(
                self.grid_frame,
                source=source,
                on_play=self._on_sound_play,
                on_edit=self._edit_sound,
                on_delete=self._delete_sound,
            )
            btn.grid(row=row, column=col, padx=8, pady=8, sticky="nsew")
            self.sound_buttons[source.id] = btn

        for col in range(COLUMNS):
            self.grid_frame.grid_columnconfigure(col, weight=1)

        add_row = (len(self.sources) + COLUMNS - 1) // COLUMNS
        add_col = len(self.sources) % COLUMNS
        ctk.CTkButton(
            self.grid_frame,
            text="+",
            width=BUTTON_SIZE[0],
            height=BUTTON_SIZE[1],
            font=ctk.CTkFont(size=28),
            fg_color="gray30",
            hover_color="gray40",
            command=self._add_sound,
        ).grid(row=add_row, column=add_col, padx=8, pady=8)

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
            self.sources = [s for s in self.sources if s.id != source.id]
            self._persist()
            self._refresh_sound_grid()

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
        }
        save_config(sources_to_config(self.sources, settings))

    def _persist(self) -> None:
        self._persist_settings()

    def _on_close(self) -> None:
        self._hotkey_listener.stop()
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
    app = SoundboardApp()
    app.mainloop()


if __name__ == "__main__":
    main()
