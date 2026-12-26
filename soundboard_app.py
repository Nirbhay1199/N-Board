"""Windows soundboard GUI — mic + sound mixing to virtual cable output."""

from __future__ import annotations

import json
import sys
import threading
import uuid
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer, QSize
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QIcon,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QStyle,
    QStyleOptionButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app_audio import SHARE_ALL_PID, list_playing_apps
from audio_engine import (
    SAMPLE_RATE,
    AudioEngine,
    SoundSource,
    SourceType,
    find_compatible_devices,
    find_listen_device,
    find_vb_cable_output,
    format_timestamp,
    list_input_devices,
    list_output_devices,
    parse_timestamp,
    probe_media_duration,
    resolve_default_devices,
    resolve_saved_device,
    save_wav_mono,
)
from hotkey_listener import HotkeyListener, vk_to_label
from single_instance import enforce_single_instance

BUTTON_SIZE = QSize(132, 132)
TILE_SPACING = 12

THEME = {
    "bg": "#05070a",
    "surface": "#0e141b",
    "surface_alt": "#141c26",
    "surface_hover": "#1b2734",
    "border": "#1e3340",
    "border_bright": "#2e5a68",
    "ink": "#020304",
    "text": "#ffffff",
    "text_muted": "#8aa0b3",
    "accent": "#00e5ff",
    "accent_bright": "#7af6ff",
    "accent_dim": "#067a88",
    "danger": "#ff2d55",
    "danger_hover": "#ff5d79",
    "success": "#00e5ff",
    "success_dim": "#08343c",
    "capture": "#00e5ff",
    "lemon": "#7af6ff",
    "sky": "#00e5ff",
    "mint": "#7af6ff",
}

PAD_COLORS = [
    "#00e5ff",
    "#4de8ff",
    "#00b7d4",
    "#2ec8e0",
    "#7af6ff",
    "#1499b3",
]


def nboard_dir() -> Path:
    path = Path.home() / "Downloads" / "NBoard"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return nboard_dir() / "config.json"


def recordings_dir() -> Path:
    return nboard_dir()


def resource_path(name: str) -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "resources" / name
    return Path(__file__).resolve().parent / "resources" / name


UI_FONT_FAMILY = "Space Grotesk"


def space_grotesk_path() -> Path:
    name = "SpaceGrotesk-VariableFont_wght.ttf"
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "fonts" / name
    return Path(__file__).resolve().parent / "Space_Grotesk" / name


def load_space_grotesk() -> str:
    global UI_FONT_FAMILY
    path = space_grotesk_path()
    if not path.is_file():
        return UI_FONT_FAMILY
    font_id = QFontDatabase.addApplicationFont(str(path))
    if font_id < 0:
        return UI_FONT_FAMILY
    families = QFontDatabase.applicationFontFamilies(font_id)
    if "Space Grotesk" in families:
        UI_FONT_FAMILY = "Space Grotesk"
    elif families:
        UI_FONT_FAMILY = families[0]
    return UI_FONT_FAMILY


def format_time(seconds: float) -> str:
    total = max(0, int(seconds))
    minutes, secs = divmod(total, 60)
    return f"{minutes}:{secs:02d}"


def safe_recording_filename(name: str) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in name).strip()
    return cleaned or "recording"


def load_config() -> dict:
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
    tmp_path = path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    tmp_path.replace(path)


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


class AppFonts:
    def __init__(self) -> None:
        self.display = self._font(40, QFont.Weight.Bold)
        self.title = self._font(16, QFont.Weight.Bold)
        self.body = self._font(10)
        self.body_bold = self._font(10, QFont.Weight.Bold)
        self.small = self._font(8)
        self.mono = self._font(10)
        self.mono_bold = self._font(10, QFont.Weight.Bold)
        self.tile = self._font(10, QFont.Weight.Bold)

    @staticmethod
    def _font(size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
        font = QFont(UI_FONT_FAMILY, size)
        font.setWeight(weight)
        return font


def _paint_tick(widget: QCheckBox | QRadioButton, sub_element: QStyle.SubElement) -> None:
    if not widget.isChecked():
        return
    option = QStyleOptionButton()
    widget.initStyleOption(option)
    box = widget.style().subElementRect(sub_element, option, widget)
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#061018"), 2.2)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    path = QPainterPath()
    path.moveTo(box.x() + box.width() * 0.20, box.y() + box.height() * 0.52)
    path.lineTo(box.x() + box.width() * 0.42, box.y() + box.height() * 0.74)
    path.lineTo(box.x() + box.width() * 0.80, box.y() + box.height() * 0.26)
    painter.drawPath(path)
    painter.end()


class TickCheckBox(QCheckBox):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        _paint_tick(self, QStyle.SubElement.SE_CheckBoxIndicator)


class TickRadioButton(QRadioButton):
    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, event) -> None:  # noqa: N802
        super().paintEvent(event)
        _paint_tick(self, QStyle.SubElement.SE_RadioButtonIndicator)


def build_stylesheet() -> str:
    t = THEME
    return f"""
    QMainWindow, QDialog {{
        background-color: {t['bg']};
        color: {t['text']};
    }}
    QWidget {{
        color: {t['text']};
        font-family: "{UI_FONT_FAMILY}";
        font-size: 10pt;
    }}
    QFrame#panel, QFrame.panel {{
        background-color: {t['surface']};
        border: 1px solid {t['border']};
        border-radius: 14px;
    }}
    QFrame#panelAlt {{
        background-color: {t['surface_alt']};
        border: 1px solid {t['accent_dim']};
        border-radius: 14px;
    }}
    QLabel#heroTitle {{
        color: {t['accent']};
        letter-spacing: 4px;
    }}
    QLabel#sectionTitle {{
        color: {t['sky']};
        font-size: 8pt;
        font-weight: 700;
        letter-spacing: 3px;
    }}
    QLabel#muted {{
        color: {t['text_muted']};
    }}
    QLabel#status {{
        color: {t['text_muted']};
        font-family: "{UI_FONT_FAMILY}";
        font-size: 9pt;
    }}
    QPushButton {{
        background-color: {t['surface_alt']};
        border: 1px solid {t['border_bright']};
        border-radius: 10px;
        color: {t['text']};
        padding: 8px 14px;
        min-height: 22px;
        font-weight: 700;
        letter-spacing: 1px;
    }}
    QPushButton:hover {{
        background-color: {t['surface_hover']};
        border-color: {t['sky']};
    }}
    QPushButton:pressed {{
        background-color: {t['surface']};
    }}
    QPushButton:disabled {{
        color: {t['text_muted']};
        background-color: {t['surface']};
        border-color: {t['border']};
    }}
    QPushButton#accentBtn {{
        background-color: #06343a;
        border: 1px solid {t['accent']};
        color: {t['accent']};
        font-weight: 800;
    }}
    QPushButton#accentBtn:hover {{
        background-color: #0a4d56;
        color: #ffffff;
    }}
    QPushButton#dangerBtn {{
        background-color: #4a101c;
        border: 1px solid {t['danger']};
        color: {t['danger']};
    }}
    QPushButton#dangerBtn:hover {{
        background-color: #6a1828;
        color: #ffffff;
    }}
    QPushButton#ghostBtn {{
        background-color: #0a1218;
        border: 2px solid {t['accent']};
        color: {t['accent']};
        font-size: 11pt;
        font-weight: 700;
        border-radius: 18px;
        letter-spacing: 0px;
    }}
    QPushButton#ghostBtn:hover {{
        border-color: {t['accent_bright']};
        color: {t['accent_bright']};
        background-color: #08343c;
    }}
    QPushButton#captureBtn {{
        background-color: #08343a;
        border: 1px solid {t['capture']};
        color: {t['capture']};
    }}
    QLineEdit, QTextEdit, QComboBox {{
        background-color: {t['ink']};
        border: 1px solid {t['border']};
        border-radius: 8px;
        color: {t['text']};
        padding: 8px 10px;
        selection-background-color: {t['accent_dim']};
        min-height: 22px;
    }}
    QLineEdit:focus, QTextEdit:focus, QComboBox:focus {{
        border-color: {t['sky']};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {t['surface']};
        border: 1px solid {t['border_bright']};
        color: {t['text']};
        selection-background-color: {t['accent_dim']};
    }}
    QSlider::groove:horizontal {{
        background: #1a2a32;
        border: 1px solid {t['border_bright']};
        height: 8px;
        border-radius: 4px;
    }}
    QSlider::handle:horizontal {{
        background: {t['accent']};
        border: 2px solid {t['ink']};
        width: 16px;
        margin: -6px 0;
        border-radius: 8px;
    }}
    QSlider::handle:horizontal:hover {{
        background: {t['accent_bright']};
    }}
    QSlider::sub-page:horizontal {{
        background: {t['sky']};
        border-radius: 4px;
    }}
    QCheckBox, QRadioButton {{
        spacing: 8px;
        color: {t['text']};
        font-weight: 700;
    }}
    QCheckBox::indicator, QRadioButton::indicator {{
        width: 18px;
        height: 18px;
        border: 2px solid {t['border_bright']};
        background: {t['ink']};
    }}
    QCheckBox::indicator {{
        border-radius: 4px;
    }}
    QRadioButton::indicator {{
        border-radius: 9px;
    }}
    QCheckBox::indicator:checked, QRadioButton::indicator:checked {{
        background: {t['accent']};
        border-color: {t['accent']};
    }}
    QScrollArea {{
        border: none;
        background: transparent;
    }}
    QScrollArea#padBay,
    QScrollArea#padBay QWidget {{
        background: transparent;
        border: none;
    }}
    QScrollBar:vertical {{
        background: {t['surface']};
        width: 10px;
        margin: 4px;
        border-radius: 5px;
    }}
    QScrollBar::handle:vertical {{
        background: {t['border_bright']};
        border-radius: 5px;
        min-height: 24px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {t['sky']};
    }}
    QMenu {{
        background-color: {t['surface']};
        border: 1px solid {t['border_bright']};
        border-radius: 10px;
        padding: 6px;
    }}
    QMenu::item {{
        padding: 8px 22px 8px 12px;
        border-radius: 6px;
        font-weight: 700;
    }}
    QMenu::item:selected {{
        background-color: {t['surface_hover']};
        color: {t['accent']};
    }}
    QDialogButtonBox QPushButton {{
        min-width: 96px;
    }}
    """


class ChassisBackdrop(QWidget):
    """Dark arcade chassis with a pad-grid and scanlines."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setGeometry(parent.rect())
        parent.installEventFilter(self)
        self.lower()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self.parent() and event.type() == QEvent.Type.Resize:
            self.setGeometry(watched.rect())
            self.update()
        return super().eventFilter(watched, event)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = self.rect()
        painter.fillRect(rect, QColor(THEME["bg"]))

        painter.setPen(QPen(QColor(44, 53, 72, 90), 1))
        step = 28
        for x in range(0, rect.width(), step):
            painter.drawLine(x, 0, x, rect.height())
        for y in range(0, rect.height(), step):
            painter.drawLine(0, y, rect.width(), y)

        painter.setPen(QPen(QColor(0, 229, 255, 18), 1))
        for y in range(0, rect.height(), 4):
            painter.drawLine(0, y, rect.width(), y)

        glow = QColor(0, 229, 255, 36)
        painter.setPen(QPen(glow, 2))
        inset = 10
        painter.drawRoundedRect(rect.adjusted(inset, inset, -inset, -inset), 18, 18)
        painter.end()


class SoundTile(QFrame):
    def __init__(
        self,
        source: SoundSource,
        fonts: AppFonts,
        on_play,
        on_edit,
        on_delete,
        parent: QWidget | None = None,
        pad_index: int = 0,
    ) -> None:
        super().__init__(parent)
        self.source = source
        self._on_play = on_play
        self._on_edit = on_edit
        self._on_delete = on_delete
        self._playing = False
        self._hover = False
        self._pad_index = pad_index
        self._neon = PAD_COLORS[pad_index % len(PAD_COLORS)]
        self.setFixedSize(BUTTON_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("soundTile")

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(16)
        shadow.setOffset(0, 5)
        shadow.setColor(QColor(0, 0, 0, 160))
        self.setGraphicsEffect(shadow)
        self._shadow = shadow

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(2)

        meta = QHBoxLayout()
        self._indicator = QLabel("●")
        self._indicator.setFont(fonts.mono)
        self._pad_label = QLabel(f"P{pad_index + 1:02d}")
        self._pad_label.setFont(fonts.mono)
        self._pad_label.setStyleSheet(f"color: {THEME['text_muted']}; background: transparent;")
        meta.addWidget(self._indicator)
        meta.addStretch()
        meta.addWidget(self._pad_label)
        layout.addLayout(meta)

        layout.addStretch()
        self._title = QLabel(source.name)
        self._title.setFont(fonts.tile)
        self._title.setWordWrap(True)
        self._title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._title)
        layout.addStretch()

        self._kind = QLabel("")
        self._kind.setFont(fonts.small)
        self._kind.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._kind.setStyleSheet(f"color: {THEME['text_muted']}; background: transparent;")
        layout.addWidget(self._kind)

        self._refresh_title()
        self._refresh_kind()
        self._apply_style()

    def sizeHint(self) -> QSize:
        return BUTTON_SIZE

    def _refresh_title(self) -> None:
        metrics = QFontMetrics(self._title.font())
        elided = metrics.elidedText(self.source.name, Qt.TextElideMode.ElideRight, self.width() - 20)
        self._title.setText(elided)

    def _refresh_kind(self) -> None:
        if self.source.source_type == SourceType.FILE:
            caption = Path(self.source.source).name or self.source.source
        else:
            caption = self.source.source
        metrics = QFontMetrics(self._kind.font())
        elided = metrics.elidedText(caption, Qt.TextElideMode.ElideMiddle, max(40, self.width() - 20))
        self._kind.setText(elided)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refresh_title()
        self._refresh_kind()

    def set_playing(self, playing: bool) -> None:
        self._playing = playing
        self._apply_style()

    def _apply_style(self) -> None:
        neon = self._neon
        if self._playing:
            bg = "#08343c"
            text = "#ffffff"
            led = THEME["accent"]
            glow = QColor(THEME["accent"])
            glow.setAlpha(140)
            self._shadow.setBlurRadius(24)
            self._shadow.setColor(glow)
        elif self._hover:
            bg = "#0a1218"
            text = "#ffffff"
            led = neon
            self._shadow.setBlurRadius(20)
            glow = QColor(neon)
            glow.setAlpha(90)
            self._shadow.setColor(glow)
        else:
            bg = "#0a1218"
            text = "#ffffff"
            led = neon
            self._shadow.setBlurRadius(14)
            self._shadow.setColor(QColor(0, 0, 0, 160))

        self._indicator.setStyleSheet(f"color: {led}; background: transparent; font-size: 11pt;")
        self._title.setStyleSheet(f"background: transparent; color: {text};")
        self._pad_label.setStyleSheet(f"color: {text if self._playing else THEME['text_muted']}; background: transparent;")
        self._kind.setStyleSheet(
            f"color: {THEME['accent'] if self._playing else THEME['text_muted']}; background: transparent;"
        )
        self.setStyleSheet(
            f"""
            QFrame#soundTile {{
                background-color: {bg};
                border: 2px solid {THEME['accent'] if self._playing else neon};
                border-radius: 18px;
            }}
            """
        )

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self._apply_style()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self._apply_style()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_play(self.source)
        super().mousePressEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        menu = QMenu(self)
        edit_action = menu.addAction("Edit")
        delete_action = menu.addAction("Delete")
        chosen = menu.exec(event.globalPos())
        if chosen == edit_action:
            self._on_edit(self.source)
        elif chosen == delete_action:
            self._on_delete(self.source)


class PlusMark(QWidget):
    def __init__(self, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = color
        self.setFixedHeight(72)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(self._color), 7)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        cx = self.width() / 2
        cy = self.height() / 2
        arm = 22
        painter.drawLine(QPoint(int(cx - arm), int(cy)), QPoint(int(cx + arm), int(cy)))
        painter.drawLine(QPoint(int(cx), int(cy - arm)), QPoint(int(cx), int(cy + arm)))
        painter.end()


class AddSoundTile(QFrame):
    def __init__(self, fonts: AppFonts, on_add, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._on_add = on_add
        self._hover = False
        self._neon = THEME["accent"]
        self.setFixedSize(BUTTON_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("soundTile")

        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(16)
        shadow.setOffset(0, 5)
        shadow.setColor(QColor(0, 0, 0, 160))
        self.setGraphicsEffect(shadow)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 12)
        layout.setSpacing(0)
        layout.addStretch()
        self._plus = PlusMark(self._neon)
        layout.addWidget(self._plus)
        caption = QLabel("Add sound")
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption.setFont(fonts.tile)
        caption.setStyleSheet(f"color: {self._neon}; background: transparent;")
        self._caption = caption
        layout.addWidget(caption)
        layout.addStretch()
        self._apply_style()

    def sizeHint(self) -> QSize:
        return BUTTON_SIZE

    def _apply_style(self) -> None:
        neon = THEME["accent_bright"] if self._hover else self._neon
        bg = "#08343c" if self._hover else "#0a1218"
        self._plus.set_color(neon)
        self._caption.setStyleSheet(f"color: {neon}; background: transparent;")
        self.setStyleSheet(
            f"""
            QFrame#soundTile {{
                background-color: {bg};
                border: 2px solid {neon};
                border-radius: 18px;
            }}
            """
        )

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hover = True
        self._apply_style()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hover = False
        self._apply_style()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_add()
        super().mousePressEvent(event)


class SettingsDialog(QDialog):
    def __init__(self, app: "SoundboardApp") -> None:
        super().__init__(app)
        self.app = app
        self.setWindowTitle("Settings")
        self.setModal(True)
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        title = QLabel("AUDIO I/O")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        panel = QFrame()
        panel.setObjectName("panel")
        panel_layout = QVBoxLayout(panel)
        panel_layout.setContentsMargins(18, 18, 18, 18)
        panel_layout.setSpacing(14)

        def add_row(label_text: str, combo: QComboBox) -> None:
            row = QHBoxLayout()
            label = QLabel(label_text)
            label.setFixedWidth(92)
            row.addWidget(label)
            row.addWidget(combo, stretch=1)
            panel_layout.addLayout(row)

        self.mic_menu = QComboBox()
        self.out_menu = QComboBox()
        self.listen_menu = QComboBox()
        add_row("Microphone", self.mic_menu)
        add_row("Output", self.out_menu)
        add_row("Listen on", self.listen_menu)

        app.mic_menu = self.mic_menu
        app.out_menu = self.out_menu
        app.listen_menu = self.listen_menu
        app._populate_device_menus()

        self.mic_menu.currentTextChanged.connect(app._on_mic_changed)
        self.out_menu.currentTextChanged.connect(app._on_output_changed)
        self.listen_menu.currentTextChanged.connect(app._on_listen_changed)

        layout.addWidget(panel)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self._close)
        buttons.accepted.connect(self._close)
        close_btn = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close_btn:
            close_btn.setText("Close")
        layout.addWidget(buttons)

    def _close(self) -> None:
        self.app.mic_menu = None
        self.app.out_menu = None
        self.app.listen_menu = None
        self.reject()


class SaveRecordingDialog(QDialog):
    def __init__(self, parent: QWidget, default_name: str, duration_sec: float) -> None:
        super().__init__(parent)
        self.setWindowTitle("Save Recording")
        self.setModal(True)
        self.result_name: str | None = None
        self.setMinimumWidth(440)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)

        subtitle = QLabel(f"Recorded {format_time(duration_sec)} of audio")
        subtitle.setObjectName("muted")
        layout.addWidget(subtitle)

        layout.addWidget(QLabel("Sound name"))
        self.name_entry = QLineEdit(default_name)
        layout.addWidget(self.name_entry)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn:
            save_btn.setObjectName("accentBtn")
            save_btn.setStyleSheet(build_stylesheet())
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        QTimer.singleShot(100, self.name_entry.setFocus)

    def _save(self) -> None:
        name = self.name_entry.text().strip()
        if not name:
            QMessageBox.warning(self, "Missing name", "Enter a name for the recording.")
            return
        self.result_name = name
        self.accept()


class AddSoundDialog(QDialog):
    def __init__(self, parent: QWidget, source: SoundSource | None = None) -> None:
        super().__init__(parent)
        editing = source is not None
        self.setWindowTitle('Edit Sound' if editing else 'Add Sound')
        self.setModal(True)
        self.result: SoundSource | None = None
        self._file_path = ''
        self._edit_id = source.id if editing and source else None
        self._keep_volume = source.volume if editing and source else 1.0
        self.setMinimumWidth(500)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)

        layout.addWidget(QLabel('Name'))
        self.name_entry = QLineEdit()
        layout.addWidget(self.name_entry)

        self.file_radio = TickRadioButton('Local file')
        self.youtube_radio = TickRadioButton('Video URL')
        self.type_group = QButtonGroup(self)
        self.type_group.addButton(self.file_radio, 0)
        self.type_group.addButton(self.youtube_radio, 1)

        layout.addWidget(QLabel('Source type'))
        if editing:
            type_text = 'Video URL' if source and source.source_type == SourceType.YOUTUBE else 'Local file'
            type_display = QLabel(type_text)
            type_display.setObjectName('muted')
            layout.addWidget(type_display)
        else:
            type_row = QHBoxLayout()
            type_row.addWidget(self.youtube_radio)
            type_row.addWidget(self.file_radio)
            type_row.addStretch()
            layout.addLayout(type_row)

        self.source_label = QLabel('Audio file')
        layout.addWidget(self.source_label)

        self.file_frame = QWidget()
        file_layout = QVBoxLayout(self.file_frame)
        file_layout.setContentsMargins(0, 0, 0, 0)
        self.file_path_label = QLabel('No file selected')
        self.file_path_label.setObjectName('muted')
        self.file_path_label.setWordWrap(True)
        if not editing:
            browse_btn = QPushButton('Browse audio file...')
            browse_btn.clicked.connect(self._browse)
            file_layout.addWidget(browse_btn)
        file_layout.addWidget(self.file_path_label)

        self.youtube_frame = QWidget()
        youtube_layout = QVBoxLayout(self.youtube_frame)
        youtube_layout.setContentsMargins(0, 0, 0, 0)
        self.url_entry = QLineEdit()
        self.url_entry.setPlaceholderText('Paste video URL here')
        if editing:
            self.url_entry.setReadOnly(True)
        else:
            self.url_entry.editingFinished.connect(self._probe_from_url)
        youtube_layout.addWidget(self.url_entry)

        self.content_stack = QWidget()
        self.content_layout = QVBoxLayout(self.content_stack)
        self.content_layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.content_stack)

        self.timestamp_frame = QWidget()
        ts_layout = QVBoxLayout(self.timestamp_frame)
        ts_layout.setContentsMargins(0, 0, 0, 0)
        ts_layout.addWidget(QLabel('Play from (optional)'))
        self.start_time_entry = QLineEdit()
        self.start_time_entry.setPlaceholderText('e.g. 1:30 or 90')
        ts_layout.addWidget(self.start_time_entry)
        ts_layout.addWidget(QLabel('Play until (optional)'))
        self.end_time_entry = QLineEdit()
        self.end_time_entry.setPlaceholderText('e.g. 2:00 or 120')
        ts_layout.addWidget(self.end_time_entry)
        layout.addWidget(self.timestamp_frame)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        save_btn = buttons.button(QDialogButtonBox.StandardButton.Save)
        if save_btn:
            save_btn.setObjectName('accentBtn')
            save_btn.setStyleSheet(build_stylesheet())
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        if editing and source:
            self.name_entry.setText(source.name)
            if source.source_type == SourceType.FILE:
                self.file_radio.setChecked(True)
                self._file_path = source.source
                self.file_path_label.setText(source.source)
            else:
                self.youtube_radio.setChecked(True)
                self.url_entry.setText(source.source)
            if source.start_time is not None:
                self.start_time_entry.setText(format_timestamp(source.start_time))
            if source.end_time is not None:
                self.end_time_entry.setText(format_timestamp(source.end_time))
            if not self.start_time_entry.text().strip() or not self.end_time_entry.text().strip():
                self._probe_timestamps(source.source, source.source_type, force=False)
        else:
            self.youtube_radio.setChecked(True)

        self.file_radio.toggled.connect(self._on_type_changed)
        self.youtube_radio.toggled.connect(self._on_type_changed)
        self._editing = editing
        self._on_type_changed()
        QTimer.singleShot(100, self.name_entry.setFocus)

    def _clear_content(self) -> None:
        while self.content_layout.count():
            item = self.content_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setParent(None)

    def _on_type_changed(self) -> None:
        self._clear_content()
        if self.youtube_radio.isChecked():
            self.source_label.setText('Video URL')
            self.content_layout.addWidget(self.youtube_frame)
        else:
            self.source_label.setText('Location' if self._editing else 'Audio file')
            self.content_layout.addWidget(self.file_frame)

    def _browse(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            'Select audio file',
            '',
            'Audio (*.mp3 *.wav *.ogg *.flac *.m4a *.aac *.wma);;All files (*.*)',
        )
        if path:
            self._file_path = path
            self.file_path_label.setText(path)
            if not self.name_entry.text().strip():
                self.name_entry.setText(Path(path).stem)
            self._probe_timestamps(path, SourceType.FILE, force=True)

    def _probe_from_url(self) -> None:
        url = self.url_entry.text().strip()
        if url:
            self._probe_timestamps(url, SourceType.YOUTUBE, force=True)

    def _probe_timestamps(self, source: str, source_type: SourceType, *, force: bool) -> None:
        def work() -> None:
            duration = probe_media_duration(source, source_type)
            QTimer.singleShot(0, self, lambda: self._apply_probed_duration(duration, force))

        threading.Thread(target=work, daemon=True).start()

    def _apply_probed_duration(self, duration: float | None, force: bool) -> None:
        if duration is None or duration <= 0:
            return
        if force or not self.start_time_entry.text().strip():
            self.start_time_entry.setText("0:00")
        if force or not self.end_time_entry.text().strip():
            self.end_time_entry.setText(format_time(duration))

    def _save(self) -> None:
        name = self.name_entry.text().strip()
        if self.file_radio.isChecked():
            source = self._file_path.strip()
        else:
            source = self.url_entry.text().strip()
        if not name or not source:
            msg = (
                'Name and a selected file are required.'
                if self.file_radio.isChecked()
                else 'Name and video URL are required.'
            )
            QMessageBox.warning(self, 'Missing fields', msg)
            return

        try:
            start_time = parse_timestamp(self.start_time_entry.text())
            end_time = parse_timestamp(self.end_time_entry.text())
        except ValueError as exc:
            QMessageBox.warning(self, 'Invalid timestamp', str(exc))
            return
        if start_time is not None and end_time is not None and end_time <= start_time:
            QMessageBox.warning(self, 'Invalid timestamp', 'End time must be after start time.')
            return

        self.result = SoundSource(
            id=self._edit_id or str(uuid.uuid4())[:8],
            name=name,
            source=source,
            source_type=SourceType.YOUTUBE if self.youtube_radio.isChecked() else SourceType.FILE,
            volume=self._keep_volume,
            start_time=start_time,
            end_time=end_time,
        )
        self.accept()


ONBOARDING_PAGES: list[tuple[str, str]] = [
    (
        "Welcome to N board",
        "N board mixes your microphone and sound clips, then sends the audio to "
        "other apps through VB-Audio Virtual Cable.\n\n"
        "Use it in Discord, Google Meet, games, or anywhere you select "
        "CABLE Output as your microphone.",
    ),
    (
        "Set up audio devices",
        "Open Settings and choose:\n\n"
        "• Microphone — your real mic\n"
        "• Output — CABLE Input (VB-Audio Virtual Cable)\n"
        "• Listen on — your headphones or speakers\n\n"
        "In other apps, set the microphone to CABLE Output so they hear "
        "your mic plus soundboard clips.",
    ),
    (
        "Play sounds",
        "Click the + tile to add a local file or video URL.\n\n"
        "Click a sound tile to play it. Right-click a tile to edit or delete.\n\n"
        "Use Stop sound to stop playback. Only one clip plays at a time.",
    ),
    (
        "Record system audio",
        "Click Record to capture what is playing on your PC — a browser, Meet, "
        "Spotify, and more.\n\n"
        "Click Stop, name the clip, and it is saved to Downloads\\NBoard and "
        "added to your sound list.",
    ),
    (
        "Controls and hotkeys",
        "• Listen locally — hear soundboard clips on your speakers (not your mic)\n"
        "• Play key — global hotkey to play or pause the last sound\n"
        "• Record key — global hotkey to start or stop recording\n"
        "• Mic / Sounds / Master — volume sliders for each source\n"
        "• Mute mic — mute your microphone in the mix",
    ),
    (
        "Share an app",
        "Open Share and choose one app, such as Spotify. "
        "Apps you have open are listed there. A dot means that app is playing audio.\n\n"
        "Turn on Send to cable. That audio is sent out through VB-Cable. "
        "In Discord or another voice chat, set the microphone to CABLE Output.\n\n"
        "Local is how loud you hear it in your headphones. "
        "Sent is how loud other people hear it. "
        "If the app is already playing on your headphones, lower Local so you do not hear it twice.",
    ),
    (
        "You are ready",
        "Open Settings to verify your devices, then add your first sounds.\n\n"
        "Your config and recordings are saved in Downloads\\NBoard.",
    ),
]


class OnboardingDialog(QDialog):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Welcome to N board")
        self.setModal(True)
        self.completed = False
        self._page = 0
        self.setMinimumSize(580, 480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 28, 28, 28)
        layout.setSpacing(12)

        self.title_label = QLabel()
        self.title_label.setFont(parent.fonts.title if hasattr(parent, "fonts") else QFont(UI_FONT_FAMILY, 18, QFont.Weight.Bold))
        layout.addWidget(self.title_label)

        self.progress_label = QLabel()
        self.progress_label.setObjectName("muted")
        layout.addWidget(self.progress_label)

        self.body = QTextEdit()
        self.body.setReadOnly(True)
        self.body.setMinimumHeight(260)
        layout.addWidget(self.body)

        footer = QHBoxLayout()
        self.back_btn = QPushButton("Back")
        self.back_btn.clicked.connect(self._back)
        self.next_btn = QPushButton("Next")
        self.next_btn.setObjectName("accentBtn")
        self.next_btn.setStyleSheet(build_stylesheet())
        self.next_btn.clicked.connect(self._next)
        footer.addWidget(self.back_btn)
        footer.addStretch()
        footer.addWidget(self.next_btn)
        layout.addLayout(footer)

        self._render_page()

    def _render_page(self) -> None:
        title, body = ONBOARDING_PAGES[self._page]
        total = len(ONBOARDING_PAGES)
        self.title_label.setText(title)
        self.progress_label.setText(f"Step {self._page + 1} of {total}")
        self.body.setPlainText(body)
        self.back_btn.setEnabled(self._page > 0)
        self.next_btn.setText("Get started" if self._page == total - 1 else "Next")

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

    def _finish(self) -> None:
        self.completed = True
        self.accept()


class SoundboardApp(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.fonts = AppFonts()
        self.setWindowTitle("N board")
        self.setMinimumSize(620, 560)
        self.resize(780, 680)

        icon_path = resource_path("icon.ico")
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        elif resource_path("icon.png").is_file():
            self.setWindowIcon(QIcon(str(resource_path("icon.png"))))

        self.config_data = load_config()
        sounds = list(self.config_data.get("sounds") or [])
        cleaned = [item for item in sounds if item.get("id") != "demo1"]
        if cleaned != sounds:
            self.config_data["sounds"] = cleaned
            save_config(self.config_data)

        self.sources: list[SoundSource] = config_to_sources(self.config_data)
        needs_id_save = any(not item.get("id") for item in self.config_data.get("sounds", []))
        self.sound_buttons: dict[str, SoundTile] = {}
        self._add_sound_btn: AddSoundTile | None = None
        self._grid_columns = 1

        saved_mic = resolve_saved_device(
            self.config_data.get("mic_device"),
            self.config_data.get("mic_device_name"),
            kind="input",
        )
        saved_out = resolve_saved_device(
            self.config_data.get("output_device"),
            self.config_data.get("output_device_name"),
            kind="output",
        )
        saved_listen = resolve_saved_device(
            self.config_data.get("listen_device"),
            self.config_data.get("listen_device_name"),
            kind="output",
        )
        monitor_enabled = bool(self.config_data.get("monitor_enabled", False))
        self._mic_muted = bool(self.config_data.get("mic_muted", True))
        self._share_enabled_pref = bool(self.config_data.get("share_enabled", False))
        self._share_all_pref = bool(self.config_data.get("share_all", False))
        self._share_restore_pending = self._share_enabled_pref

        if saved_mic is None or saved_out is None:
            saved_mic, saved_out, saved_listen = resolve_default_devices()

        self.engine = AudioEngine(
            output_device=saved_out,
            mic_device=saved_mic,
            master_volume=float(self.config_data.get("master_volume", 1.0)),
            mic_gain=float(self.config_data.get("mic_gain", 1.0)),
            sound_gain=float(self.config_data.get("sound_gain", 0.8)),
            monitor_device=saved_listen or find_listen_device(exclude=saved_out),
            monitor_enabled=monitor_enabled,
            share_local_gain=float(self.config_data.get("share_local_gain", 1.0)),
            share_send_gain=float(self.config_data.get("share_send_gain", 1.0)),
        )
        self.engine.set_mic_muted(self._mic_muted)
        self._preferred_share_name = str(self.config_data.get("share_app_name") or "")
        self._share_held_name = ""
        self._hotkey_vk = int(self.config_data.get("hotkey_vk", 0x56))
        self._record_hotkey_vk = int(self.config_data.get("record_hotkey_vk", 0x78))
        self._hotkey_mode = self.config_data.get("hotkey_mode", "hold")
        if self._hotkey_mode not in ("hold", "press"):
            self._hotkey_mode = "hold"
        if needs_id_save or self.engine.mic_device != saved_mic or self.engine.output_device != saved_out:
            self._persist_settings()

        self.engine.on_slot_finished = lambda sid: QTimer.singleShot(
            0, self, lambda s=sid: self._set_button_playing(s, False)
        )
        self._play_tokens: dict[str, int] = {}
        self._active_slot_id: str | None = None
        self._last_played_slot_id: str | None = None
        self._loading_slot_id: str | None = None
        self._updating_seek = False
        self._hotkey_hold = False
        self._hotkey_loading = False
        self._hotkey_listener = HotkeyListener(
            play_vk=self._hotkey_vk,
            record_vk=self._record_hotkey_vk,
        )
        if self.sources:
            self._last_played_slot_id = self.sources[0].id

        self.mic_menu: QComboBox | None = None
        self.out_menu: QComboBox | None = None
        self.listen_menu: QComboBox | None = None
        self._recording_ui_active = False
        self._updating_device_menus = False

        self._build_ui()
        self._populate_device_menus()
        self._refresh_sound_grid()

        QTimer.singleShot(500, self._start_engine)
        self._hotkey_listener.start()

        QTimer.singleShot(100, self._maybe_show_onboarding)

        self._hotkey_timer = QTimer(self)
        self._hotkey_timer.timeout.connect(self._poll_hotkeys)
        self._hotkey_timer.start(30)

        self._playback_timer = QTimer(self)
        self._playback_timer.timeout.connect(self._poll_playback)
        self._playback_timer.start(200)

        self._share_timer = QTimer(self)
        self._share_timer.timeout.connect(self._refresh_share_apps)
        self._share_timer.start(1000)

    def _maybe_show_onboarding(self) -> None:
        if self.config_data.get("onboarding_complete"):
            return
        dialog = OnboardingDialog(self)
        dialog.exec()
        if dialog.completed:
            self.config_data["onboarding_complete"] = True
            self._persist_settings()
        if not self.engine.is_running:
            self._start_engine()

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(14)

        self._chassis = ChassisBackdrop(central)

        header = QHBoxLayout()
        header.setSpacing(10)
        title_row = QHBoxLayout()
        title_row.setSpacing(16)
        hero = QLabel()
        hero.setObjectName("heroTitle")
        hero.setFont(self.fonts.display)
        hero.setTextFormat(Qt.TextFormat.RichText)
        hero.setText(
            '<span style="color:#00e5ff; font-size:40pt;">N</span>'
            '<span style="color:#ffffff; font-size:40pt;">BOARD</span>'
        )
        tagline = QLabel("HIT A PAD. DROP THE CLIP.")
        tagline.setObjectName("muted")
        tagline.setFont(self.fonts.body)
        title_row.addWidget(hero)
        title_row.addWidget(tagline, alignment=Qt.AlignmentFlag.AlignVCenter)
        title_row.addStretch()
        header.addLayout(title_row, stretch=1)

        self._header_btns = QHBoxLayout()
        self._header_btns.setSpacing(8)
        self.record_btn = QPushButton("REC")
        self.record_btn.setObjectName("accentBtn")
        self.record_btn.clicked.connect(self._toggle_recording)
        settings_btn = QPushButton("Settings")
        settings_btn.clicked.connect(self._open_settings)
        stop_btn = QPushButton("STOP")
        stop_btn.setObjectName("dangerBtn")
        stop_btn.clicked.connect(self._stop_all)
        self._header_btns.addWidget(self.record_btn)
        self._header_btns.addWidget(settings_btn)
        self._header_btns.addWidget(stop_btn)
        header.addLayout(self._header_btns)
        root.addLayout(header)

        controls_panel = QFrame()
        controls_panel.setObjectName("panel")
        controls_layout = QVBoxLayout(controls_panel)
        controls_layout.setContentsMargins(16, 10, 16, 10)
        controls_layout.setSpacing(8)

        section = QLabel("CONTROLS")
        section.setObjectName("sectionTitle")
        controls_layout.addWidget(section)

        columns = QHBoxLayout()
        columns.setSpacing(24)
        columns.setContentsMargins(0, 0, 0, 0)

        left = QVBoxLayout()
        left.setSpacing(8)

        hotkey_row = QHBoxLayout()
        hotkey_row.setSpacing(8)
        hotkey_row.addWidget(self._field_label("Play key"))
        self.hotkey_btn = QPushButton(vk_to_label(self._hotkey_vk))
        self.hotkey_btn.setMinimumWidth(72)
        self.hotkey_btn.setMaximumWidth(110)
        self.hotkey_btn.clicked.connect(self._begin_hotkey_capture)
        hotkey_row.addWidget(self.hotkey_btn)
        hotkey_row.addWidget(self._field_label("Mode"))
        self.hotkey_mode_btn = QPushButton("Hold" if self._hotkey_mode == "hold" else "Press")
        self.hotkey_mode_btn.setMinimumWidth(72)
        self.hotkey_mode_btn.setMaximumWidth(110)
        self.hotkey_mode_btn.clicked.connect(self._toggle_hotkey_mode)
        hotkey_row.addWidget(self.hotkey_mode_btn)
        hotkey_row.addStretch()
        left.addLayout(hotkey_row)

        record_hotkey_row = QHBoxLayout()
        record_hotkey_row.setSpacing(8)
        record_hotkey_row.addWidget(self._field_label("Record key"))
        self.record_hotkey_btn = QPushButton(vk_to_label(self._record_hotkey_vk))
        self.record_hotkey_btn.setMinimumWidth(72)
        self.record_hotkey_btn.setMaximumWidth(110)
        self.record_hotkey_btn.clicked.connect(self._begin_record_hotkey_capture)
        record_hotkey_row.addWidget(self.record_hotkey_btn)
        hint = QLabel("Press to start or stop recording")
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        record_hotkey_row.addWidget(hint, stretch=1)
        left.addLayout(record_hotkey_row)
        left.addStretch()

        self.mic_mute_cb = TickCheckBox("Mute mic")
        self.mic_mute_cb.setChecked(self._mic_muted)
        self.mic_mute_cb.toggled.connect(self._on_mic_mute)
        self.monitor_cb = TickCheckBox("Listen locally")
        self.monitor_cb.setChecked(self.engine.monitor_enabled)
        self.monitor_cb.toggled.connect(self._on_monitor_toggle)
        check_width = max(self.mic_mute_cb.sizeHint().width(), self.monitor_cb.sizeHint().width())
        self.mic_mute_cb.setFixedWidth(check_width)
        self.monitor_cb.setFixedWidth(check_width)
        master_pad = QWidget()
        master_pad.setFixedWidth(check_width)

        right = QVBoxLayout()
        right.setSpacing(8)
        self._fader_mic, self.mic_gain_slider = self._make_fader(
            "Mic",
            float(self.config_data.get("mic_gain", 1.0)),
            self._on_mic_gain,
            extra=self.mic_mute_cb,
        )
        self._fader_sounds, self.sound_gain_slider = self._make_fader(
            "Sounds",
            float(self.config_data.get("sound_gain", 0.8)),
            self._on_sound_gain,
            extra=self.monitor_cb,
        )
        self._fader_master, self.master_slider = self._make_fader(
            "Master",
            float(self.config_data.get("master_volume", 1.0)),
            self._on_master_volume,
            extra=master_pad,
        )
        right.addWidget(self._fader_mic)
        right.addWidget(self._fader_sounds)
        right.addWidget(self._fader_master)
        right.addStretch()

        columns.addLayout(left, stretch=1)
        columns.addLayout(right, stretch=1)
        controls_layout.addLayout(columns)

        seek_row = QHBoxLayout()
        self.now_playing_label = QLabel("")
        self.now_playing_label.setFont(self.fonts.title)
        self.now_playing_label.setWordWrap(False)
        self.now_playing_label.setMaximumWidth(200)
        self.now_playing_label.hide()
        seek_row.addWidget(self.now_playing_label)
        self.play_pause_btn = QPushButton("▶")
        self.play_pause_btn.setFixedSize(46, 46)
        self.play_pause_btn.setObjectName("accentBtn")
        self.play_pause_btn.clicked.connect(self._on_play_pause)
        self.play_pause_btn.setEnabled(False)
        seek_row.addWidget(self.play_pause_btn)
        self.time_current_label = QLabel("0:00")
        self.time_current_label.setFont(self.fonts.mono)
        self.time_current_label.setFixedWidth(44)
        seek_row.addWidget(self.time_current_label)
        self.seek_slider = QSlider(Qt.Orientation.Horizontal)
        self.seek_slider.setRange(0, 1000)
        self.seek_slider.setValue(0)
        self.seek_slider.valueChanged.connect(self._on_seek)
        seek_row.addWidget(self.seek_slider, stretch=1)
        self.time_total_label = QLabel("0:00")
        self.time_total_label.setFont(self.fonts.mono)
        self.time_total_label.setFixedWidth(44)
        seek_row.addWidget(self.time_total_label)
        controls_layout.addLayout(seek_row)

        root.addWidget(controls_panel)

        share_panel = QFrame()
        share_panel.setObjectName("panel")
        share_layout = QVBoxLayout(share_panel)
        share_layout.setContentsMargins(16, 10, 16, 12)
        share_layout.setSpacing(8)
        share_title = QLabel("SHARE")
        share_title.setObjectName("sectionTitle")
        share_layout.addWidget(share_title)

        share_row = QHBoxLayout()
        share_row.setSpacing(8)
        self.share_menu = QComboBox()
        self.share_menu.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.share_menu.currentIndexChanged.connect(self._on_share_app_changed)
        self.share_cb = TickCheckBox("Send to cable")
        self.share_cb.toggled.connect(self._on_share_toggled)
        share_row.addWidget(self.share_menu, stretch=1)
        share_row.addWidget(self.share_cb)
        share_layout.addLayout(share_row)

        share_faders = QHBoxLayout()
        share_faders.setSpacing(18)
        self._fader_local, self.share_local_slider = self._make_fader(
            "Local",
            self.engine.share_local_gain,
            self._on_share_local,
            label_width=52,
        )
        self._fader_sent, self.share_send_slider = self._make_fader(
            "Sent",
            self.engine.share_send_gain,
            self._on_share_send,
            label_width=52,
        )
        share_faders.addWidget(self._fader_local, stretch=1)
        share_faders.addWidget(self._fader_sent, stretch=1)
        share_layout.addLayout(share_faders)

        self.share_hint = QLabel(
            "Choose a specific app, such as Spotify, then send it through VB-Cable. "
            "In Discord, set the microphone to CABLE Output. "
            "Local plays on the Listen device in Settings. Sent is what others hear."
        )
        self.share_hint.setObjectName("muted")
        self.share_hint.setWordWrap(True)
        share_layout.addWidget(self.share_hint)
        root.addWidget(share_panel)
        self._refresh_share_apps()

        sounds_header = QHBoxLayout()
        sounds_title = QLabel("PADS")
        sounds_title.setObjectName("sectionTitle")
        sounds_header.addWidget(sounds_title)
        sounds_header.addStretch()
        root.addLayout(sounds_header)

        self.scroll_area = QScrollArea()
        self.scroll_area.setObjectName("padBay")
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll_area.setAutoFillBackground(False)
        self.scroll_area.viewport().setAutoFillBackground(False)
        self.scroll_area.viewport().setStyleSheet("background: transparent;")
        self.grid_container = QWidget()
        self.grid_container.setAutoFillBackground(False)
        self.grid_container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.grid_container.setStyleSheet("background: transparent;")
        self.grid_layout = QGridLayout(self.grid_container)
        self.grid_layout.setContentsMargins(12, 12, 12, 12)
        self.grid_layout.setHorizontalSpacing(TILE_SPACING)
        self.grid_layout.setVerticalSpacing(TILE_SPACING)
        self.scroll_area.setWidget(self.grid_container)
        root.addWidget(self.scroll_area, stretch=1)

        self.status_label = QLabel("Starting audio engine...")
        self.status_label.setObjectName("status")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        self.hotkey_hint_label = QLabel("")
        self.hotkey_hint_label.setObjectName("muted")
        self.hotkey_hint_label.setFont(self.fonts.small)
        self.hotkey_hint_label.setWordWrap(True)
        root.addWidget(self.hotkey_hint_label)
        self._update_hotkey_hint()
        self._chassis.lower()

    @staticmethod
    def _field_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setMinimumWidth(72)
        label.setMaximumWidth(88)
        return label

    def _make_fader(
        self,
        name: str,
        value: float,
        on_change,
        extra: QWidget | None = None,
        label_width: int = 54,
    ) -> tuple[QWidget, QSlider]:
        box = QWidget()
        row = QHBoxLayout(box)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        label = QLabel(name)
        label.setObjectName("muted")
        label.setFixedWidth(label_width)
        slider = QSlider(Qt.Orientation.Horizontal)
        slider.setRange(0, 200)
        slider.setValue(int(value * 100))
        slider.setMinimumWidth(100)
        slider.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        slider.valueChanged.connect(on_change)
        row.addWidget(label, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(slider, stretch=1)
        if extra is not None:
            row.addWidget(extra, 0, Qt.AlignmentFlag.AlignVCenter)
        return box, slider

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        QTimer.singleShot(80, self._layout_sound_grid)

    def _poll_hotkeys(self) -> None:
        for event in self._hotkey_listener.poll():
            if event == "capture:play:cancel":
                self._reset_hotkey_button()
                continue
            if event.startswith("capture:play:"):
                self._apply_captured_hotkey(int(event.split(":", 2)[2]))
                continue
            if event == "capture:record:cancel":
                self._reset_record_hotkey_button()
                continue
            if event.startswith("capture:record:"):
                self._apply_captured_record_hotkey(int(event.split(":", 2)[2]))
                continue
            if event == "play:press":
                if self._hotkey_mode == "hold":
                    self._hotkey_press()
                else:
                    self._hotkey_toggle()
            elif event == "play:release" and self._hotkey_mode == "hold":
                self._hotkey_release()
            elif event == "record:press":
                self._toggle_recording()

        interval = 30 if self._hotkey_listener.capturing else 80
        if self._hotkey_timer.interval() != interval:
            self._hotkey_timer.setInterval(interval)

    def _reset_hotkey_button(self) -> None:
        self.hotkey_btn.setText(vk_to_label(self._hotkey_vk))
        self.hotkey_btn.setObjectName("")
        self.hotkey_btn.setStyleSheet("")

    def _reset_record_hotkey_button(self) -> None:
        self.record_hotkey_btn.setText(vk_to_label(self._record_hotkey_vk))
        self.record_hotkey_btn.setObjectName("")
        self.record_hotkey_btn.setStyleSheet("")

    def _begin_hotkey_capture(self) -> None:
        if self._hotkey_listener.capturing:
            self._hotkey_listener.cancel_capture()
            self._reset_hotkey_button()
            self._reset_record_hotkey_button()
            return
        self.hotkey_btn.setText("Press a key…")
        self.hotkey_btn.setObjectName("captureBtn")
        self.hotkey_btn.setStyleSheet(build_stylesheet())
        self._hotkey_listener.begin_capture("play")

    def _begin_record_hotkey_capture(self) -> None:
        if self._hotkey_listener.capturing:
            self._hotkey_listener.cancel_capture()
            self._reset_hotkey_button()
            self._reset_record_hotkey_button()
            return
        self.record_hotkey_btn.setText("Press a key…")
        self.record_hotkey_btn.setObjectName("captureBtn")
        self.record_hotkey_btn.setStyleSheet(build_stylesheet())
        self._hotkey_listener.begin_capture("record")

    def _apply_captured_hotkey(self, vk_code: int) -> None:
        if vk_code == self._record_hotkey_vk:
            QMessageBox.warning(
                self,
                "Hotkey conflict",
                "Play key and Record key must be different.",
            )
            self._reset_hotkey_button()
            return
        self._hotkey_vk = vk_code
        self._hotkey_listener.set_vk_code(vk_code)
        self._reset_hotkey_button()
        self._update_hotkey_hint()
        QTimer.singleShot(0, self._persist_settings)

    def _apply_captured_record_hotkey(self, vk_code: int) -> None:
        if vk_code == self._hotkey_vk:
            QMessageBox.warning(
                self,
                "Hotkey conflict",
                "Play key and Record key must be different.",
            )
            self._reset_record_hotkey_button()
            return
        self._record_hotkey_vk = vk_code
        self._hotkey_listener.set_record_vk_code(vk_code)
        self._reset_record_hotkey_button()
        self._update_hotkey_hint()
        QTimer.singleShot(0, self._persist_settings)

    def _update_hotkey_hint(self) -> None:
        play_key = vk_to_label(self._hotkey_vk)
        record_key = vk_to_label(self._record_hotkey_vk)
        if self._hotkey_mode == "hold":
            play_text = f"Hold {play_key} anywhere to play the last sound. Release to pause."
        else:
            play_text = f"Press {play_key} anywhere to toggle the last sound play/pause."
        self.hotkey_hint_label.setText(
            f"{play_text}  Press {record_key} anywhere to start or stop recording."
        )

    def _hotkey_status_text(self) -> str:
        play_key = vk_to_label(self._hotkey_vk)
        record_key = vk_to_label(self._record_hotkey_vk)
        if not self._hotkey_listener.installed:
            return "Hotkeys unavailable"
        if self._hotkey_mode == "hold":
            play_text = f"Hold {play_key} for last sound"
        else:
            play_text = f"Press {play_key} to toggle last sound"
        return f"{play_text} | {record_key} to record"

    def _toggle_hotkey_mode(self) -> None:
        self._hotkey_mode = "press" if self._hotkey_mode == "hold" else "hold"
        self.hotkey_mode_btn.setText("Hold" if self._hotkey_mode == "hold" else "Press")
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

        if not self.engine.is_running:
            try:
                self.engine.start_engine()
            except Exception:
                self._start_engine()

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
                QTimer.singleShot(0, self, lambda s=source.id, n=source.name: self._on_play_started(s, n))
            except Exception as exc:
                QTimer.singleShot(0, self, lambda e=exc, s=source.id: self._on_play_failed(s, e))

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
        self.seek_slider.setValue(0)
        self._updating_seek = False
        self.time_current_label.setText("0:00")
        self.time_total_label.setText("0:00")
        self._set_now_playing("")
        self._update_transport_button(enabled=False)

    def _set_now_playing(self, text: str) -> None:
        self.now_playing_label.setText(text)
        self.now_playing_label.setVisible(bool(text.strip()))

    def _update_transport_button(self, *, playing: bool | None = None, enabled: bool | None = None) -> None:
        if self._loading_slot_id:
            self.play_pause_btn.setEnabled(False)
            self.play_pause_btn.setText("▶")
            return
        if enabled is False or (enabled is None and not self._active_slot_id):
            self.play_pause_btn.setEnabled(False)
            self.play_pause_btn.setText("▶")
            return
        self.play_pause_btn.setEnabled(True)
        if playing is None:
            playing = bool(
                self._active_slot_id and not self.engine.is_slot_paused(self._active_slot_id)
            )
        self.play_pause_btn.setText("⏸" if playing else "▶")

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

    def _on_seek(self, value: int) -> None:
        if self._updating_seek or not self._active_slot_id:
            return
        self.engine.seek_slot(self._active_slot_id, float(value) / 1000.0)

    def _poll_playback(self) -> None:
        if self._recording_ui_active:
            if self.engine.is_recording():
                self._set_status(
                    f"Recording system audio... {format_time(self.engine.recording_duration())}"
                )
            else:
                self._finish_recording()
        elif self._loading_slot_id:
            self._set_now_playing(f"Loading: {self._source_name(self._loading_slot_id)}...")
            self._update_transport_button(enabled=False)
        else:
            info = self.engine.get_playback_info()
            if info:
                self._active_slot_id = info["slot_id"]
                paused = info.get("paused", False)
                title = self._source_name(info["slot_id"])
                self._set_now_playing(f"Paused: {title}" if paused else title)
                self._updating_seek = True
                self.seek_slider.setValue(int(info["ratio"] * 1000))
                self._updating_seek = False
                self.time_current_label.setText(format_time(info["position_sec"]))
                self.time_total_label.setText(format_time(info["duration_sec"]))
                self._update_transport_button(playing=not paused)
            elif not self.engine.get_active_slots():
                self._active_slot_id = None
                self._reset_seekbar()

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

        mic_label = next(
            (label for i, label in zip([i for i, _ in self._input_devices], mic_labels) if i == mic_idx),
            mic_labels[0] if mic_labels else "",
        )
        out_label = next(
            (label for i, label in zip([i for i, _ in self._output_devices], out_labels) if i == out_idx),
            out_labels[0] if out_labels else "",
        )
        listen_label = next(
            (
                label
                for i, label in zip([i for i, _ in self._listen_devices], listen_labels)
                if i == listen_idx
            ),
            listen_labels[0] if listen_labels else "",
        )

        self._updating_device_menus = True
        for combo, labels, selected in (
            (self.mic_menu, mic_labels or ["No inputs found"], mic_label),
            (self.out_menu, out_labels or ["No outputs found"], out_label),
            (self.listen_menu, listen_labels or ["No speakers found"], listen_label),
        ):
            if combo is None:
                continue
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(labels)
            if selected:
                idx = combo.findText(selected)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
            combo.blockSignals(False)
        self._updating_device_menus = False

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self)
        dialog.exec()

    def _device_index_from_label(self, label: str) -> int | None:
        if label.startswith("[") and "]" in label:
            try:
                return int(label[1 : label.index("]")])
            except ValueError:
                pass
        return None

    def _sound_grid_column_count(self) -> int:
        width = self.scroll_area.viewport().width()
        if width <= 1:
            width = max(self.width() - 48, BUTTON_SIZE.width() + TILE_SPACING)
        tile_span = BUTTON_SIZE.width() + TILE_SPACING
        return max(1, width // tile_span)

    def _layout_sound_grid(self) -> None:
        columns = self._sound_grid_column_count()
        self._grid_columns = columns

        if self._add_sound_btn is not None:
            self.grid_layout.addWidget(self._add_sound_btn, 0, 0)

        for idx, source in enumerate(self.sources):
            btn = self.sound_buttons.get(source.id)
            if btn is None:
                continue
            row, col = divmod(idx + 1, columns)
            self.grid_layout.addWidget(btn, row, col)

        for col in range(columns):
            self.grid_layout.setColumnStretch(col, 1)

        for btn in self.sound_buttons.values():
            btn._refresh_title()

    def _refresh_sound_grid(self) -> None:
        while self.grid_layout.count():
            item = self.grid_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.setParent(None)
                widget.deleteLater()
        self.sound_buttons.clear()

        self._add_sound_btn = AddSoundTile(fonts=self.fonts, on_add=self._add_sound)

        for idx, source in enumerate(self.sources):
            btn = SoundTile(
                source=source,
                fonts=self.fonts,
                on_play=self._on_sound_play,
                on_edit=self._edit_sound,
                on_delete=self._delete_sound,
                parent=self.grid_container,
                pad_index=idx,
            )
            self.sound_buttons[source.id] = btn

        self._layout_sound_grid()

    def _apply_default_devices(self) -> bool:
        mic, out, listen = resolve_default_devices()
        changed = (
            self.engine.mic_device != mic
            or self.engine.output_device != out
            or self.engine.monitor_device != listen
        )
        self.engine.mic_device = mic
        self.engine.output_device = out
        self.engine.monitor_device = listen
        if changed:
            self._populate_device_menus()
        return find_vb_cable_output() is not None

    def _start_engine(self, attempt: int = 0) -> None:
        max_attempts = 10
        retry_ms = 1500

        if self.config_data.get("mic_device") is None or self.config_data.get("output_device") is None:
            self._apply_default_devices()

        try:
            if self.engine.is_running:
                self.engine.stop_engine()
            self.engine.start_engine()
            mic = sd_name(self.engine.mic_device)
            out = sd_name(self.engine.output_device)
            hotkey = self._hotkey_status_text()
            self._set_status(f"Ready — Mic: {mic} → Output: {out} | {hotkey}")
            if (
                self.config_data.get("mic_device") is None
                or self.config_data.get("output_device") is None
                or self.config_data.get("listen_device") is None
            ):
                self._persist_settings()
            self._try_restore_share()
        except Exception as exc:
            if attempt + 1 < max_attempts:
                self._apply_default_devices()
                self._set_status(f"Waiting for audio devices... ({attempt + 1}/{max_attempts})")
                QTimer.singleShot(retry_ms, lambda a=attempt + 1: self._start_engine(a))
                return
            self._set_status(f"Engine error: {exc}")

    def _set_status(self, text: str) -> None:
        self.status_label.setText(text)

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
                self.seek_slider.setValue(0)
                self._updating_seek = False
                self.time_total_label.setText(format_time(info["duration_sec"]))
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
        QMessageBox.critical(self, "Playback error", str(exc))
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
            QMessageBox.critical(self, "Record", str(exc))
            return
        self._recording_ui_active = True
        self.record_btn.setText("STOP")
        self.record_btn.setObjectName("dangerBtn")
        self.record_btn.setStyleSheet(build_stylesheet())
        self._set_status("Recording system audio... 0:00")

    def _finish_recording(self) -> None:
        if not self._recording_ui_active:
            return
        self._recording_ui_active = False

        duration = self.engine.recording_duration()
        try:
            samples = self.engine.stop_recording()
        except RuntimeError as exc:
            QMessageBox.critical(self, "Record failed", str(exc))
            self._set_status("Recording failed")
            return

        self.record_btn.setText("REC")
        self.record_btn.setObjectName("accentBtn")
        self.record_btn.setStyleSheet(build_stylesheet())

        min_samples = int(SAMPLE_RATE * 0.1)
        if samples is None or samples.size < min_samples:
            self._set_status("Recording too short — not saved")
            return

        duration_sec = duration or samples.size / SAMPLE_RATE
        default_name = f"Recording {datetime.now().strftime('%H-%M-%S')}"
        dialog = SaveRecordingDialog(self, default_name, duration_sec)
        if dialog.exec() != QDialog.DialogCode.Accepted or not dialog.result_name:
            self._set_status("Recording discarded")
            return

        name = dialog.result_name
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
            QMessageBox.critical(self, "Save failed", str(exc))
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
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result:
            self.sources.insert(0, dialog.result)
            self._persist()
            self._refresh_sound_grid()

    def _edit_sound(self, source: SoundSource) -> None:
        dialog = AddSoundDialog(self, source=source)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.result:
            for i, s in enumerate(self.sources):
                if s.id == source.id:
                    self.sources[i] = dialog.result
                    break
            self._persist()
            self._refresh_sound_grid()

    def _delete_sound(self, source: SoundSource) -> None:
        reply = QMessageBox.question(
            self,
            "Delete sound",
            f"Remove '{source.name}'?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.engine.stop_slot(source.id)
        file_error = try_delete_recording_file(source)
        self.sources = [s for s in self.sources if s.id != source.id]
        self._persist()
        self._refresh_sound_grid()
        if file_error:
            QMessageBox.warning(
                self,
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
        if self._updating_device_menus:
            return
        idx = self._device_index_from_label(label)
        if idx is not None:
            self.engine.set_monitor_device(idx)
            self._persist_settings()

    def _on_monitor_toggle(self, enabled: bool) -> None:
        self.engine.set_monitor_enabled(enabled)
        self._persist_settings()
        if enabled and self.engine.monitor_device is None:
            QMessageBox.warning(
                self,
                "No listen device",
                "Choose speakers or headphones under Listen on.",
            )

    def _on_mic_changed(self, label: str) -> None:
        if self._updating_device_menus:
            return
        idx = self._device_index_from_label(label)
        if idx is not None:
            self._apply_devices(idx, self.engine.output_device)

    def _on_output_changed(self, label: str) -> None:
        if self._updating_device_menus:
            return
        idx = self._device_index_from_label(label)
        if idx is not None:
            self._apply_devices(self.engine.mic_device, idx)

    def _on_mic_mute(self, muted: bool) -> None:
        self._mic_muted = muted
        self.engine.set_mic_muted(muted)
        self._persist_settings()

    def _on_mic_gain(self, value: int) -> None:
        self.engine.mic_gain = value / 100.0
        self._persist_settings()

    def _on_sound_gain(self, value: int) -> None:
        self.engine.sound_gain = value / 100.0
        self._persist_settings()

    def _on_master_volume(self, value: int) -> None:
        self.engine.master_volume = value / 100.0
        self._persist_settings()

    def _share_label(self, name: str, pid: int, *, active: bool, unique: bool) -> str:
        label = name if unique else f"{name} ({pid})"
        if active:
            label = f"● {label}"
        return label

    def _selected_share_pid(self) -> int | None:
        if self.share_menu.count() == 0:
            return None
        pid = self.share_menu.currentData()
        if pid is None:
            return None
        return SHARE_ALL_PID if int(pid) == -1 else int(pid)

    def _share_choice_name(self) -> str:
        text = self.share_menu.currentText().lstrip("● ").strip()
        if " (" in text and text.endswith(")"):
            text = text.rsplit(" (", 1)[0]
        return text

    def _refresh_share_apps(self) -> None:
        notice = self.engine.poll_share()
        if notice:
            self.share_cb.blockSignals(True)
            self.share_cb.setChecked(False)
            self.share_cb.blockSignals(False)
            self._share_held_name = ""
            self._share_restore_pending = False
            self._share_enabled_pref = False
            self._set_status(notice)
            self._set_share_hint()
            self._persist_settings()

        if self.share_menu.view().isVisible():
            return

        try:
            apps = list_playing_apps()
        except Exception:
            apps = []
        grouped: dict[str, list] = {}
        for app in apps:
            grouped.setdefault(app.name, []).append(app)
        entries: list[tuple[int, str]] = [(-1, "Everything else playing")]
        for app in apps:
            entries.append(
                (
                    app.pid,
                    self._share_label(
                        app.name,
                        app.pid,
                        active=app.active,
                        unique=len(grouped[app.name]) == 1,
                    ),
                )
            )

        sharing = self.engine.share_target()
        if sharing not in (None, SHARE_ALL_PID) and all(pid != sharing for pid, _label in entries):
            held = self._share_held_name or f"App {sharing}"
            entries.append((sharing, held))

        current_ids = [self.share_menu.itemData(i) for i in range(self.share_menu.count())]
        current_labels = [self.share_menu.itemText(i) for i in range(self.share_menu.count())]
        new_ids = [pid for pid, _label in entries]
        new_labels = [label for _pid, label in entries]
        if current_ids == new_ids and current_labels == new_labels:
            self._try_restore_share()
            return

        selected = self.share_menu.currentData()
        self.share_menu.blockSignals(True)
        self.share_menu.clear()
        for pid, label in entries:
            self.share_menu.addItem(label, pid)
        restore = sharing if sharing is not None else selected
        if restore == SHARE_ALL_PID:
            restore = -1
        index = self.share_menu.findData(restore) if restore is not None else -1
        if index < 0 and self._preferred_share_name:
            for row in range(self.share_menu.count()):
                if self.share_menu.itemText(row).lstrip("● ").split(" (")[0] == self._preferred_share_name:
                    index = row
                    break
        if index >= 0:
            self.share_menu.setCurrentIndex(index)
        self.share_menu.blockSignals(False)
        self._try_restore_share()

    def _set_share_hint(self) -> None:
        if self.engine.share_target() is None:
            self.share_hint.setText(
                "Choose a specific app, such as Spotify, then send it through VB-Cable. "
                "In Discord, set the microphone to CABLE Output. "
                "Local plays on the Listen device in Settings. Sent is what others hear."
            )
            return
        name = self._share_choice_name()
        self.share_hint.setText(
            f"Sharing {name}. Others hear it on CABLE Output. "
            "Lower Local if this app is already playing in your headphones."
        )

    def _try_restore_share(self) -> None:
        if not self._share_restore_pending or not hasattr(self, "share_cb"):
            return
        if self.share_cb.isChecked():
            self._share_restore_pending = False
            return
        if not self.engine.is_running:
            return

        if self._share_all_pref:
            index = self.share_menu.findData(-1)
        else:
            index = -1
            preferred = self._preferred_share_name
            if preferred:
                for row in range(self.share_menu.count()):
                    label = self.share_menu.itemText(row).lstrip("● ").split(" (")[0]
                    if label == preferred:
                        index = row
                        break
        if index < 0:
            return

        self.share_menu.blockSignals(True)
        self.share_menu.setCurrentIndex(index)
        self.share_menu.blockSignals(False)
        self.share_cb.setChecked(True)
        self._share_restore_pending = False
        if not self.share_cb.isChecked():
            self._share_enabled_pref = False
            self._persist_settings()

    def _on_share_toggled(self, enabled: bool) -> None:
        if not enabled:
            self.engine.set_share_target(None)
            self._share_held_name = ""
            self._share_restore_pending = False
            self._share_enabled_pref = False
            self._set_share_hint()
            self._persist_settings()
            return
        pid = self._selected_share_pid()
        if pid is None:
            self.share_cb.blockSignals(True)
            self.share_cb.setChecked(False)
            self.share_cb.blockSignals(False)
            return
        try:
            self.engine.set_share_target(pid)
        except Exception as exc:
            self.share_cb.blockSignals(True)
            self.share_cb.setChecked(False)
            self.share_cb.blockSignals(False)
            QMessageBox.warning(self, "Share audio", str(exc))
            return
        self._share_held_name = self._share_choice_name()
        self._share_all_pref = self._share_held_name == "Everything else playing"
        self._share_enabled_pref = True
        if self._share_held_name and not self._share_all_pref:
            self._preferred_share_name = self._share_held_name
        self._persist_settings()
        self._set_share_hint()

    def _on_share_app_changed(self, _index: int) -> None:
        if self.share_menu.signalsBlocked():
            return
        name = self._share_choice_name()
        if name == "Everything else playing":
            self._share_all_pref = True
            self._persist_settings()
        elif name:
            self._share_all_pref = False
            self._preferred_share_name = name
            self._persist_settings()
        if not self.share_cb.isChecked():
            return
        pid = self._selected_share_pid()
        if pid is None:
            return
        try:
            self.engine.set_share_target(pid)
        except Exception as exc:
            self.share_cb.blockSignals(True)
            self.share_cb.setChecked(False)
            self.share_cb.blockSignals(False)
            self._share_enabled_pref = False
            self._persist_settings()
            QMessageBox.warning(self, "Share audio", str(exc))
            return
        self._share_held_name = self._share_choice_name()
        self._set_share_hint()

    def _on_share_local(self, value: int) -> None:
        self.engine.set_share_local_gain(value / 100.0)
        self._persist_settings()

    def _on_share_send(self, value: int) -> None:
        self.engine.share_send_gain = value / 100.0
        self._persist_settings()

    def _device_name(self, device_index: int | None) -> str:
        if device_index is None:
            return ""
        try:
            import sounddevice as sd

            return str(sd.query_devices(device_index)["name"])
        except Exception:
            return ""

    def _share_enabled_to_save(self) -> bool:
        if getattr(self, "share_cb", None) is not None and self.share_cb.isChecked():
            return True
        return bool(self._share_restore_pending or self._share_enabled_pref)

    def _window_settings(self) -> dict:
        if not self.isVisible():
            return {
                "window_maximized": bool(self.config_data.get("window_maximized", True)),
                "window_x": int(self.config_data.get("window_x", 80)),
                "window_y": int(self.config_data.get("window_y", 80)),
                "window_w": int(self.config_data.get("window_w", 780)),
                "window_h": int(self.config_data.get("window_h", 680)),
            }
        geo = self.normalGeometry() if self.isMaximized() else self.geometry()
        return {
            "window_maximized": self.isMaximized(),
            "window_x": geo.x(),
            "window_y": geo.y(),
            "window_w": geo.width(),
            "window_h": geo.height(),
        }

    def _persist_settings(self) -> None:
        settings = {
            "mic_device": self.engine.mic_device,
            "output_device": self.engine.output_device,
            "listen_device": self.engine.monitor_device,
            "mic_device_name": self._device_name(self.engine.mic_device),
            "output_device_name": self._device_name(self.engine.output_device),
            "listen_device_name": self._device_name(self.engine.monitor_device),
            "monitor_enabled": self.engine.monitor_enabled,
            "mic_muted": bool(self.engine.mic_muted),
            "mic_gain": self.engine.mic_gain,
            "sound_gain": self.engine.sound_gain,
            "master_volume": self.engine.master_volume,
            "share_local_gain": self.engine.share_local_gain,
            "share_send_gain": self.engine.share_send_gain,
            "share_app_name": self._preferred_share_name,
            "share_enabled": self._share_enabled_to_save(),
            "share_all": bool(self._share_all_pref),
            "hotkey_vk": self._hotkey_vk,
            "record_hotkey_vk": self._record_hotkey_vk,
            "hotkey_mode": self._hotkey_mode,
            "onboarding_complete": bool(self.config_data.get("onboarding_complete", False)),
            **self._window_settings(),
        }
        self.config_data = sources_to_config(self.sources, settings)
        save_config(self.config_data)

    def _persist(self) -> None:
        self._persist_settings()

    def bring_to_front(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def show_saved_or_maximized(self) -> None:
        maximized = bool(self.config_data.get("window_maximized", True))
        width = self.config_data.get("window_w")
        height = self.config_data.get("window_h")
        if not maximized and width and height:
            self.setGeometry(
                int(self.config_data.get("window_x", 80)),
                int(self.config_data.get("window_y", 80)),
                int(width),
                int(height),
            )
            self.show()
            return
        self.showMaximized()

    def closeEvent(self, event) -> None:  # noqa: N802
        try:
            self._hotkey_listener.stop()
            if self.engine.is_recording():
                self.engine.stop_recording()
            self.engine.stop_engine()
        finally:
            self._persist_settings()
            event.accept()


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
            QTimer.singleShot(0, app_ref[0], app_ref[0].bring_to_front)

    qt_app = QApplication(sys.argv)
    load_space_grotesk()
    qt_app.setFont(QFont(UI_FONT_FAMILY, 10))
    qt_app.setStyleSheet(build_stylesheet())
    enforce_single_instance(on_activate)
    window = SoundboardApp()
    app_ref.append(window)
    window.show_saved_or_maximized()
    sys.exit(qt_app.exec())


if __name__ == "__main__":
    main()
