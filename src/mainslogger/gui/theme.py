"""Colours and widget styling for light and dark desktops."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication


@dataclass(frozen=True)
class Theme:
    window: str
    surface: str
    side: str
    ink: str
    muted: str
    line: str
    field: str
    accent: str
    accent_ink: str
    band: str
    series: tuple[str, str, str]
    critical: str
    good: str


LIGHT = Theme("#f4f6f8", "#ffffff", "#e9edf1", "#191919", "#5c6670", "#dce1e6", "#ffffff", "#2370cd", "#ffffff",
              "#b6d5f8", ("#257de0", "#f47230", "#00b894"), "#c93233", "#006c10")  # fmt: skip
DARK = Theme("#121416", "#191919", "#0d0f11", "#efefef", "#a3a9af", "#2e3338", "#202428", "#338ced", "#0b0d0f",
             "#1757ac", ("#338ced", "#e76624", "#00a888"), "#f07071", "#0aac23")  # fmt: skip


def current() -> Theme:
    return DARK if QApplication.styleHints().colorScheme() == Qt.ColorScheme.Dark else LIGHT


def apply(app: QApplication) -> Theme:
    t = current()
    app.setStyle("Fusion")
    palette = QPalette()
    roles = QPalette.ColorRole
    for role, colour in {
        roles.Window: t.window, roles.WindowText: t.ink, roles.Base: t.field, roles.AlternateBase: t.window,
        roles.Text: t.ink, roles.Button: t.surface, roles.ButtonText: t.ink, roles.Highlight: t.accent,
        roles.HighlightedText: t.accent_ink, roles.ToolTipBase: t.surface, roles.ToolTipText: t.ink,
        roles.PlaceholderText: t.muted, roles.Link: t.accent, roles.Mid: t.line,
    }.items():  # fmt: skip
        palette.setColor(role, QColor(colour))
    for role in (roles.Text, roles.WindowText, roles.ButtonText):
        palette.setColor(QPalette.ColorGroup.Disabled, role, QColor(t.muted))
    app.setPalette(palette)
    app.setStyleSheet(f"""
        QWidget {{ font-size: 10pt; }}
        QFrame#side {{ background: {t.side}; }}
        QFrame#card, QFrame#plot {{ background: {t.surface}; border: 1px solid {t.line}; border-radius: 8px; }}
        QLabel#title {{ font-size: 18pt; font-weight: 600; }}
        QLabel#heading {{ font-size: 12pt; font-weight: 600; }}
        QLabel#figure {{ font-size: 17pt; font-weight: 600; }}
        QLabel#muted {{ color: {t.muted}; }}
        QLabel#bad {{ color: {t.critical}; font-weight: 600; }}
        QListWidget#nav {{ background: transparent; border: none; outline: none; }}
        QListWidget#nav::item {{ padding: 9px 12px; border-radius: 6px; margin: 1px 8px; color: {t.ink}; }}
        QListWidget#nav::item:hover {{ background: {t.line}; }}
        QListWidget#nav::item:selected {{ background: {t.accent}; color: {t.accent_ink}; }}
        QPushButton {{ padding: 7px 14px; border: 1px solid {t.line}; border-radius: 6px; background: {t.surface}; }}
        QPushButton:hover {{ border-color: {t.muted}; }}
        QPushButton:focus {{ border: 1px solid {t.accent}; }}
        QPushButton:disabled {{ color: {t.muted}; }}
        QPushButton#primary {{ background: {t.accent}; color: {t.accent_ink}; border-color: {t.accent}; }}
        QPushButton#primary:disabled {{ background: {t.line}; color: {t.muted}; border-color: {t.line}; }}
        QPushButton#danger {{ color: {t.critical}; }}
        QTableView {{ background: {t.surface}; border: 1px solid {t.line}; border-radius: 8px;
                      gridline-color: transparent; }}
        QTableView::item {{ padding: 4px 8px; border-bottom: 1px solid {t.line}; }}
        QHeaderView::section {{ background: {t.surface}; color: {t.muted}; border: none;
                                border-bottom: 1px solid {t.line}; padding: 7px 8px; font-weight: 600; }}
        QScrollArea {{ border: none; background: transparent; }}
        QGroupBox {{ font-weight: 600; border: 1px solid {t.line}; border-radius: 8px; margin-top: 12px;
                     padding: 14px 12px 10px 12px; background: {t.surface}; }}
        QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; }}
    """)
    return t
