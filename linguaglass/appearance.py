"""Switchable neutral desktop themes; transparent windows stay unstyled."""
from PySide6.QtGui import QPalette, QColor
from .icons import assets_dir


_GLASS_OPT_IN = "ui/glass_opt_in"


def saved_theme(settings) -> str:
    """Use the same preference before the first-run check and in the workspace."""
    value = settings.value("theme", "system", type=str)
    return value if value in ("dark", "light", "system") else "system"


def saved_glass(settings) -> bool:
    """Only an explicit choice in this version enables glass, including on upgrade."""
    # QSettings' bool conversion accepts arbitrary non-empty strings as true.
    # Read only the new key and leave the old ui/glass preference for rollbacks.
    return settings.value(_GLASS_OPT_IN, "false", type=str).casefold() in ("true", "1")


def save_glass(settings, enabled: bool) -> None:
    settings.setValue(_GLASS_OPT_IN, bool(enabled))


def colors(dark: bool = False) -> dict[str, str]:
    """Return a fresh theme map for both widgets and custom-painted content."""
    if dark:
        return {
            "icon": "#e4e4e4", "muted": "#ababab", "foreground": "#f5f5f5",
            "background": "#212121", "preview_background": "#252525",
            "primary_icon": "#242424", "sidebar": "#181818", "composer": "#303030",
            "border": "#414141", "divider": "#343434", "input": "#2b2b2b",
            "hover": "#383838", "pressed": "#444444", "nav_hover": "#292929",
            "nav_selected": "#303030", "primary": "#ececec", "primary_hover": "#d6d6d6",
            "disabled": "#77777d", "disabled_background": "#282828",
            "focus": "#8a8a90", "slider_track": "#484848", "slider_fill": "#bfbfc5",
            "slider_handle": "#ececec", "check_border": "#737379",
            "check_background": "#252525", "checked": "#ececec",
            "selection": "#45454b", "scrollbar": "#56565b",
            "health_ok": "#91d3b0", "health_warning": "#efc07b", "health_error": "#ff9e9e",
        }
    return {
        "icon": "#262626", "muted": "#686868", "foreground": "#171717",
        "background": "#ffffff", "preview_background": "#f7f7f8",
        "primary_icon": "#ffffff", "sidebar": "#f9f9f9", "composer": "#ffffff",
        "border": "#dedee1", "divider": "#eeeeef", "input": "#ffffff",
        "hover": "#f0f0f1", "pressed": "#e6e6e8", "nav_hover": "#ebebed",
        "nav_selected": "#eaeaea", "primary": "#171717", "primary_hover": "#414145",
        "disabled": "#aaaab0", "disabled_background": "#f9f9f9",
        "focus": "#8a8a90", "slider_track": "#dfdfe1", "slider_fill": "#55555b",
        "slider_handle": "#36363b", "check_border": "#b4b4bb",
        "check_background": "#ffffff", "checked": "#303033",
        "selection": "#e3e3e7", "scrollbar": "#d6d6da",
        "health_ok": "#1f714a", "health_warning": "#8c520c", "health_error": "#b03530",
    }


_TEMPLATE = """
QMainWindow, QWidget#root, QDialog#regionEditor, QDialog#groupEditor, QDialog#sceneDialog, QDialog#commandPalette { background: @background; }
QDialog#healthDialog, QTextBrowser#healthDetails { background: @background; border: none; }
QDialog#healthDialog QProgressBar { background: @divider; border: none; border-radius: 3px; }
QDialog#healthDialog QProgressBar::chunk { background: @primary; border-radius: 3px; }
QDialog#regionEditor QSpinBox, QDialog#groupEditor QSpinBox { padding: 7px 4px; background: @input; border: 1px solid @border; border-radius: 8px; min-height: 20px; }
QDialog#regionEditor QSpinBox:focus, QDialog#groupEditor QSpinBox:focus { border-color: @focus; }
QWidget#livePage, QWidget#recordPage, QWidget#packContent, QDialog#termEditor,
QTabWidget#glossaryTabs QScrollArea > QWidget > QWidget { background: @background; }
QTabWidget#glossaryTabs::pane { background: @background; border: none; border-top: 1px solid @divider; }
QTabWidget#glossaryTabs::tab-bar { left: 28px; }
QTabWidget#glossaryTabs QTabBar { background: @background; }
QTabWidget#glossaryTabs QTabBar::tab { background: @background; color: @muted; border: none;
    padding: 10px 5px; margin-right: 22px; border-bottom: 2px solid transparent; }
QTabWidget#glossaryTabs QTabBar::tab:selected { color: @foreground; border-bottom-color: @foreground; font-weight: 600; }
QTabWidget#glossaryTabs QTabBar::tab:hover { color: @foreground; }
QLineEdit#termSearch, QDialog#termEditor QLineEdit, QDialog#sceneDialog QLineEdit { background: @input; border: 1px solid @border;
    border-radius: 8px; padding: 8px 12px; min-height: 20px; selection-background-color: @selection;
    selection-color: @foreground; }
QLineEdit#termSearch:focus, QDialog#termEditor QLineEdit:focus, QDialog#sceneDialog QLineEdit:focus { border-color: @focus; }
QTableView#termTable { background: @background; alternate-background-color: @preview_background;
    border: 1px solid @divider; border-radius: 8px; gridline-color: @divider; outline: 0;
    selection-background-color: @selection; selection-color: @foreground; }
QTableView#termTable::item { padding: 0 7px; border-bottom: 1px solid @divider; }
QTableView#termTable::item:hover { background: @nav_hover; }
QTableView#termTable::item:selected { background: @selection; color: @foreground; }
QTableView#termTable QHeaderView { background: @preview_background; border: none; }
QTableView#termTable QHeaderView::section { color: @muted; padding: 8px; background: @preview_background;
    border: none; border-bottom: 1px solid @divider; font-size: 12px; }
QMenu { color: @foreground; background: @input; border: 1px solid @border; padding: 5px; }
QMenu::item { padding: 6px 20px; border-radius: 5px; }
QMenu::item:selected { background: @selection; }
QMenu::item:disabled { color: @disabled; }
QMenu::separator { height: 1px; background: @divider; margin: 4px 0; }
QWidget { font-family: 'Microsoft YaHei UI'; font-size: 14px; color: @foreground; }
QFrame#sidebar { background: @sidebar; border: none; }
QFrame#composer { background: @composer; border: 1px solid @border; border-radius: 23px; }
QFrame#divider { background: @divider; border: none; }
QLabel#hero { font-size: 29px; font-weight: 600; }
QLabel#brand { font-size: 18px; font-weight: 600; }
QLabel#pageTitle { font-size: 17px; font-weight: 600; }
QLabel#section { font-size: 15px; font-weight: 600; }
QLabel#muted, QLabel#shortcut { color: @muted; font-size: 13px; }
QLabel#status, QLabel#metric { color: @muted; font-size: 12px; }
QPushButton { background: @input; border: 1px solid @border; border-radius: 9px; padding: 8px 14px; color: @foreground; min-height: 20px; }
QPushButton:hover { background: @hover; }
QPushButton:pressed { background: @pressed; }
QPushButton:disabled { color: @disabled; background: @disabled_background; border-color: @divider; }
QPushButton:focus { border-color: @focus; }
QPushButton#groupButton { text-align: left; padding-left: 12px; }
QPushButton#primary { background: @primary; border-color: @primary; color: @primary_icon; border-radius: 18px; }
QPushButton#primary:hover { background: @primary_hover; border-color: @primary_hover; }
QPushButton#primary:pressed { background: @primary_hover; }
QPushButton#primary:disabled { background: @disabled_background; border-color: @divider; color: @disabled; }
QPushButton#quiet { background: transparent; border: 1px solid transparent; padding: 7px 10px; }
QFrame#composer QPushButton#quiet { padding: 7px; }
QPushButton#quiet:hover { background: @nav_hover; }
QPushButton#nav { text-align: left; background: transparent; border: 1px solid transparent;
    padding: 10px 12px; border-radius: 11px; font-size: 14px; }
QPushButton#recent { text-align: left; font-size: 13px; background: transparent;
    border: none; border-radius: 9px; padding: 7px 12px; }
QPushButton#tool { background: transparent; border: 1px solid transparent; padding: 7px 9px; border-radius: 12px; }
QPushButton#chip { background: @background; color: @foreground; border: 1px solid @border;
    padding: 8px 15px; border-radius: 19px; font-size: 13px; }
QPushButton#chip:hover, QPushButton#tool:hover, QPushButton#recent:hover { background: @nav_hover; }
QPushButton#tool:checked, QPushButton#chip:pressed { background: @nav_selected; }
QFrame#composer QPushButton#primary { border-radius: 20px; min-height: 22px; font-weight: 500; }
QFrame#composer QComboBox, QComboBox#themeSelect { border: none; background: transparent; border-radius: 10px; }
QComboBox#themeSelect { padding: 10px 12px; }
QFrame#composer QComboBox:hover, QComboBox#themeSelect:hover { background: @nav_hover; }
QFrame#composer QComboBox#language { font-size: 16px; font-weight: 500; padding: 6px 8px; }
QFrame#composer QComboBox#placement { padding: 5px 10px; color: @muted; }
QFrame#composer QComboBox#source { padding: 6px 4px; font-size: 13px; }
QFrame#composer QComboBox:disabled { background: transparent; color: @muted; }
QPushButton#nav:focus, QPushButton#tool:focus, QPushButton#chip:focus { border-color: @focus; }
QPushButton#nav:hover { background: @nav_hover; }
QPushButton#nav:checked { background: @nav_selected; color: @foreground; }
QComboBox { padding: 8px 12px; background: @input; border: 1px solid @border; border-radius: 8px; min-height: 20px; }
QComboBox#source { background: transparent; border: 1px solid transparent; padding-left: 4px; }
QComboBox#source:hover { background: @nav_hover; }
QComboBox:disabled { color: @disabled; background: @disabled_background; }
QComboBox::drop-down { border: none; background: transparent; width: 28px; }
QComboBox QAbstractItemView { background: @input; color: @foreground; border: 1px solid @border; selection-background-color: @selection; selection-color: @foreground; outline: none; }
QSlider::groove:horizontal { height: 3px; background: @slider_track; border-radius: 1px; }
QSlider::sub-page:horizontal { background: @slider_fill; }
QSlider::handle:horizontal { background: @slider_handle; border: none; width: 15px; height: 15px; margin: -6px 0; border-radius: 7px; }
QSlider::handle:horizontal:disabled { background: @disabled; }
QCheckBox { spacing: 9px; padding: 5px 0; }
QCheckBox:disabled { color: @disabled; }
QCheckBox::indicator { width: 16px; height: 16px; border: 1px solid @check_border; background: @check_background; border-radius: 4px; }
QCheckBox::indicator:hover { border-color: @focus; }
QCheckBox::indicator:checked { background: @checked; border-color: @checked; }
QWidget#recordPage QPlainTextEdit { font-size: 15px; padding: 8px; }
QPlainTextEdit { background: @background; color: @foreground; border: none; padding: 0; selection-background-color: @selection; selection-color: @foreground; }
QScrollArea { border: none; background: transparent; }
QScrollArea#settingsPage, QWidget#settingsViewport, QWidget#settingsContent, QWidget#settingsInner { background: @background; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 0; }
QScrollBar::handle:vertical { background: @scrollbar; min-height: 28px; border-radius: 4px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: none; }
QToolTip { background: @input; color: @foreground; border: 1px solid @border; padding: 5px; }
"""


def stylesheet(dark: bool = False, glass: bool = False) -> str:
    result = _TEMPLATE
    # Longer names first: @primary_icon must not partially match @primary.
    for key, value in sorted(colors(dark).items(), key=lambda item: -len(item[0])):
        result = result.replace("@" + key, value)
    check = assets_dir() / ("check-dark.svg" if dark else "check-white.svg")
    result += "QCheckBox::indicator:checked { image: url('" + check.as_posix() + "'); }"
    arrow = assets_dir() / ("chevron-down-dark.svg" if dark else "chevron_down.svg")
    result += "QComboBox::down-arrow { width: 14px; height: 14px; image: url('" + arrow.as_posix() + "'); }"
    if glass:
        from .glass_controls import popup_styles
        result += popup_styles(dark)
    return result


STYLE = stylesheet(False)


def apply_palette(app, dark: bool = False):
    c = colors(dark)
    palette = QPalette()
    for role, value in {
        QPalette.Window: c["background"], QPalette.WindowText: c["foreground"],
        QPalette.Base: c["input"], QPalette.AlternateBase: c["sidebar"],
        QPalette.Text: c["foreground"], QPalette.Button: c["input"],
        QPalette.ButtonText: c["foreground"], QPalette.Highlight: c["selection"],
        QPalette.HighlightedText: c["foreground"], QPalette.ToolTipBase: c["input"],
        QPalette.ToolTipText: c["foreground"], QPalette.PlaceholderText: c["muted"],
        QPalette.Light: c["hover"], QPalette.Midlight: c["border"],
        QPalette.Mid: c["border"], QPalette.Dark: c["divider"],
        QPalette.Shadow: c["sidebar"], QPalette.Link: c["foreground"],
    }.items():
        palette.setColor(role, QColor(value))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText, QPalette.PlaceholderText):
        palette.setColor(QPalette.Disabled, role, QColor(c["disabled"]))
    app.setPalette(palette)
