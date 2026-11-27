"""Themes, QSS stylesheet, font resolution, and UI settings persistence."""
import os
import sys

from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor, QFont, QFontDatabase, QPalette

from vocapp_core.config import FONT_DIR, SETTINGS_FILE, resolve_setting

THEME_LIGHT = {
    "bg": "#f3f6fa",
    "header": "#13293d",
    "header_text": "#ffffff",
    "header_muted": "#b9c9d8",
    "accent": "#2a9d8f",
    "accent_hover": "#0b5f59",
    "accent_text": "#0b5f59",
    "on_accent": "#ffffff",
    "card": "#ffffff",
    "border": "#d7e0e8",
    "text": "#22313f",
    "muted": "#64798e",
    "stripe": "#f7fafc",
    "heading_text": "#13293d",
    "soft": "#e8eef3",
    "soft_hover": "#d6e1e9",
    "selected": "#d8eeeb",
    "selected_text": "#13293d",
    "danger": "#fbe9e7",
    "danger_text": "#a33a2b",
    "danger_hover": "#f4d5d0",
    "danger_disabled": "#c9b3ae",
    "scroll": "#e8eef3",
    "scroll_handle": "#c2d0db",
    "scroll_handle_hover": "#a9bccb",
    "tooltip_bg": "#13293d",
    "tooltip_text": "#ffffff",
}

THEME_BLACK = {
    "bg": "#0b0b0c",
    "header": "#000000",
    "header_text": "#ffffff",
    "header_muted": "#9aa3ab",
    "accent": "#2a9d8f",
    "accent_hover": "#34b8a7",
    "accent_text": "#6fd8cb",
    "on_accent": "#04110f",
    "card": "#151517",
    "border": "#2a2c30",
    "text": "#e6e8ea",
    "muted": "#9aa3ab",
    "stripe": "#1a1b1e",
    "heading_text": "#f2f4f6",
    "soft": "#232529",
    "soft_hover": "#2e3136",
    "selected": "#1f3d39",
    "selected_text": "#eafaf7",
    "danger": "#3a1c18",
    "danger_text": "#ff9d8c",
    "danger_hover": "#4a2320",
    "danger_disabled": "#7a5a54",
    "scroll": "#1b1d20",
    "scroll_handle": "#3a3e44",
    "scroll_handle_hover": "#4d525a",
    "tooltip_bg": "#202226",
    "tooltip_text": "#f0f2f4",
}

THEMES = {"black": THEME_BLACK, "light": THEME_LIGHT}
DEFAULT_THEME = "black"

MYANMAR_FONT_PRIORITY = (
    "Noto Sans Myanmar",
    "Noto Sans Myanmar UI",
    "Myanmar Text",
    "Padauk",
    "Myanmar3",
    "Pyidaungsu",
)

LATIN_FONT_CANDIDATES = (
    "Segoe UI",
    "Roboto",
    "Noto Sans",
    "Arial",
    "Helvetica",
)

CJK_FONT_CANDIDATES = (
    "Microsoft YaHei UI",
    "Microsoft YaHei",
    "PingFang SC",
    "Noto Sans CJK SC",
    "SimSun",
)


def _find_local_noto_font():
    """Return path to a bundled Noto Sans Myanmar Regular .ttf, searching recursively."""
    font_dir = resolve_setting("FONT_DIR", FONT_DIR)
    if not os.path.isdir(font_dir):
        return None

    def static_ttfs():
        for dirpath, _dirnames, filenames in os.walk(font_dir):
            for filename in sorted(filenames):
                lower = filename.lower()
                if lower.endswith(".ttf") and "variablefont" not in lower:
                    yield os.path.join(dirpath, filename), lower

    for path, lower in static_ttfs():
        if "noto" in lower and (("sans" in lower and "regular" in lower) or "normal" in lower):
            return path
    for path, lower in static_ttfs():
        if "regular" in lower or "normal" in lower:
            return path
    for path, _lower in static_ttfs():
        return path
    return None


def resolve_myanmar_font_family():
    """Pick the best Myanmar-capable font family, registering a bundled font if needed."""
    installed = set(QFontDatabase.families())
    for family in MYANMAR_FONT_PRIORITY:
        if family in installed:
            return family
    font_file = _find_local_noto_font()
    if font_file:
        font_id = QFontDatabase.addApplicationFont(font_file)
        if font_id != -1:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                return families[0]
    return QFont().defaultFamily()


def build_ui_font(myanmar_family):
    """Application font with a Latin -> Myanmar -> CJK fallback chain."""
    installed = set(QFontDatabase.families())
    families = [myanmar_family]
    for candidate in LATIN_FONT_CANDIDATES:
        if candidate in installed and candidate != myanmar_family:
            families.insert(0, candidate)
            break
    for candidate in CJK_FONT_CANDIDATES:
        if candidate in installed and candidate not in families:
            families.append(candidate)
            break
    font = QFont()
    font.setFamilies(families)
    font.setPointSize(11)
    font.setStyleHint(QFont.StyleHint.SansSerif)
    return font


STYLESHEET_TEMPLATE = """
QMainWindow, QDialog, #quizBody { background: %(bg)s; }
QLabel { color: %(text)s; }
QCheckBox { color: %(text)s; spacing: 6px; }

#header { background: %(header)s; }
#header QLabel { background: transparent; color: %(header_text)s; }

#header #titleLabel {
    color: %(header_text)s;
    font-size: 22pt;
    font-weight: bold;
}

#header #subtitleLabel { color: %(header_muted)s; font-size: 10pt; }

#chipLabel {
    background: %(accent)s;
    color: %(on_accent)s;
    font-weight: bold;
    font-size: 10pt;
    border-radius: 10px;
    padding: 4px 14px;
}
#header #chipLabel { background: %(accent)s; color: %(on_accent)s; }

#card {
    background: %(card)s;
    border: 1px solid %(border)s;
    border-radius: 6px;
}

#cardTitle { color: %(heading_text)s; font-weight: bold; font-size: 10pt; }
#sectionLabel { color: %(muted)s; font-weight: bold; font-size: 9pt; }
#hintLabel { color: %(muted)s; font-size: 9pt; }
#mutedLabel { color: %(muted)s; font-size: 10pt; }

QLineEdit {
    background: %(card)s;
    color: %(text)s;
    border: 1px solid %(border)s;
    border-radius: 4px;
    padding: 7px 9px;
    font-size: 11pt;
}
QLineEdit:focus { border: 1px solid %(accent)s; }

QComboBox {
    background: %(card)s;
    color: %(text)s;
    border: 1px solid %(border)s;
    border-radius: 4px;
    padding: 5px 9px;
    font-size: 11pt;
}
QComboBox:focus { border: 1px solid %(accent)s; }
QComboBox QAbstractItemView {
    background: %(card)s;
    color: %(text)s;
    selection-background-color: %(selected)s;
    selection-color: %(selected_text)s;
}

#accentButton {
    background: %(accent)s;
    color: %(on_accent)s;
    border: none;
    border-radius: 4px;
    padding: 9px 16px;
    font-weight: bold;
    font-size: 10pt;
}
#accentButton:hover { background: %(accent_hover)s; }
#accentButton:pressed { background: %(accent_hover)s; }
#accentButton:disabled { background: %(soft)s; color: %(muted)s; }

#softButton {
    background: %(soft)s;
    color: %(heading_text)s;
    border: none;
    border-radius: 4px;
    padding: 9px 12px;
    font-size: 10pt;
}
#softButton:hover { background: %(soft_hover)s; }
#softButton:pressed { background: %(soft_hover)s; }

#dangerButton {
    background: %(danger)s;
    color: %(danger_text)s;
    border: none;
    border-radius: 4px;
    padding: 9px 12px;
    font-size: 10pt;
}
#dangerButton:hover { background: %(danger_hover)s; }
#dangerButton:pressed { background: %(danger_hover)s; }
#dangerButton:disabled { color: %(danger_disabled)s; }

QTreeWidget {
    background: %(card)s;
    color: %(text)s;
    border: 1px solid %(border)s;
    border-radius: 4px;
    alternate-background-color: %(stripe)s;
    font-size: 11pt;
}
QTreeWidget::item { height: 32px; }
QTreeWidget::item:selected {
    background: %(selected)s;
    color: %(selected_text)s;
}
QHeaderView::section {
    background: %(soft)s;
    color: %(heading_text)s;
    border: none;
    border-right: 1px solid %(border)s;
    padding: 7px 6px;
    font-weight: bold;
    font-size: 10pt;
}
QHeaderView::section:hover { background: %(soft_hover)s; }

#statusFrame { background: %(border)s; border: none; }
#statusLabel { background: %(border)s; color: %(muted)s; font-size: 9pt; padding: 6px 24px; }

#breakdownHeader { color: %(heading_text)s; font-size: 16pt; font-weight: bold; }
#wordMeaning { color: %(accent_text)s; font-size: 11pt; font-weight: bold; }
#entryLabel { color: %(muted)s; font-weight: bold; font-size: 10pt; }
#charCard {
    background: %(card)s;
    border: 1px solid %(border)s;
    border-radius: 6px;
}
#charHanzi { color: %(heading_text)s; font-size: 20pt; font-weight: bold; background: transparent; }
#charPinyin { color: %(accent_text)s; font-size: 11pt; background: transparent; }
#charSimplified { color: %(muted)s; font-size: 9pt; background: transparent; }
#charEnglish { color: %(text)s; font-size: 10pt; background: transparent; }
#charMyanmar { color: %(text)s; font-size: 11pt; font-weight: bold; background: transparent; }
#charNote { color: %(muted)s; font-size: 9pt; background: transparent; }
#mutedValue { color: %(muted)s; font-size: 10pt; background: transparent; }
#autoChip {
    background: %(soft)s;
    color: %(muted)s;
    border-radius: 8px;
    padding: 2px 10px;
    font-size: 8pt;
}
#curatedChip {
    background: %(selected)s;
    color: %(accent_text)s;
    border-radius: 8px;
    padding: 2px 10px;
    font-size: 8pt;
}
#blankChip {
    background: transparent;
    color: %(muted)s;
    border: 1px dashed %(border)s;
    border-radius: 8px;
    padding: 2px 10px;
    font-size: 8pt;
}
QScrollArea { background: %(bg)s; border: none; }

QScrollBar:vertical {
    background: %(scroll)s;
    width: 12px;
    margin: 0;
    border: none;
}
QScrollBar::handle:vertical {
    background: %(scroll_handle)s;
    min-height: 28px;
    border-radius: 6px;
}
QScrollBar::handle:vertical:hover { background: %(scroll_handle_hover)s; }
QScrollBar:horizontal {
    background: %(scroll)s;
    height: 12px;
    margin: 0;
    border: none;
}
QScrollBar::handle:horizontal {
    background: %(scroll_handle)s;
    min-width: 28px;
    border-radius: 6px;
}
QScrollBar::handle:horizontal:hover { background: %(scroll_handle_hover)s; }
QScrollBar::add-line, QScrollBar::sub-line { width: 0; height: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: transparent; }

QToolTip {
    background: %(tooltip_bg)s;
    color: %(tooltip_text)s;
    border: 1px solid %(border)s;
    padding: 4px 6px;
}

QMenu {
    background: %(card)s;
    color: %(text)s;
    border: 1px solid %(border)s;
}
QMenu::item:selected { background: %(selected)s; color: %(selected_text)s; }
"""


def build_stylesheet(colors):
    """Render the widget stylesheet for one palette (see THEMES)."""
    return STYLESHEET_TEMPLATE % colors


def build_palette(colors):
    """Native-widget palette so unstyled Qt parts follow the active theme too."""
    role = QPalette.ColorRole
    palette = QPalette()
    palette.setColor(role.Window, QColor(colors["bg"]))
    palette.setColor(role.WindowText, QColor(colors["text"]))
    palette.setColor(role.Base, QColor(colors["card"]))
    palette.setColor(role.AlternateBase, QColor(colors["stripe"]))
    palette.setColor(role.Text, QColor(colors["text"]))
    palette.setColor(role.Button, QColor(colors["soft"]))
    palette.setColor(role.ButtonText, QColor(colors["heading_text"]))
    palette.setColor(role.BrightText, QColor(colors["header_text"]))
    palette.setColor(role.Highlight, QColor(colors["accent"]))
    palette.setColor(role.HighlightedText, QColor(colors["on_accent"]))
    palette.setColor(role.ToolTipBase, QColor(colors["tooltip_bg"]))
    palette.setColor(role.ToolTipText, QColor(colors["tooltip_text"]))
    palette.setColor(role.PlaceholderText, QColor(colors["muted"]))
    palette.setColor(role.Link, QColor(colors["accent_text"]))
    for disabled_role in (role.WindowText, role.Text, role.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, disabled_role, QColor(colors["muted"]))
    return palette


def apply_theme(app, name):
    """Apply a named theme to the whole application and return its name."""
    name = name if name in THEMES else DEFAULT_THEME
    colors = THEMES[name]
    app.setPalette(build_palette(colors))
    app.setStyleSheet(build_stylesheet(colors))
    return name


def _settings_store():
    path = resolve_setting("SETTINGS_FILE", SETTINGS_FILE)
    return QSettings(path, QSettings.Format.IniFormat)


def load_theme_name():
    """Read the saved theme, falling back to the default when unset/garbled."""
    try:
        name = _settings_store().value("ui/theme", DEFAULT_THEME)
        return name if isinstance(name, str) and name in THEMES else DEFAULT_THEME
    except Exception:
        return DEFAULT_THEME


def save_theme_name(name):
    """Persist the theme choice; a read-only data dir only loses the setting."""
    if name not in THEMES:
        return
    try:
        store = _settings_store()
        store.setValue("ui/theme", name)
        store.sync()
        if store.status() != QSettings.Status.NoError:
            print("Could not save the theme preference: %s" % store.status(), file=sys.stderr)
    except OSError as exc:
        print("Could not save the theme preference: %s" % exc, file=sys.stderr)
