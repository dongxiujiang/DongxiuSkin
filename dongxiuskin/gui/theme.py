"""dongxiuskin 原生 Windows 主题（默认清爽亮白，支持深色护眼切换）。"""
from __future__ import annotations

import ctypes
import sys

LIGHT_THEME = {
    "name": "light",
    "bg0": "#f4f6f9",
    "bg1": "#ffffff",
    "bg2": "#f8fafc",
    "bg3": "#eef2f7",
    "hover": "#e2e8f0",
    "border": "#cbd5e1",
    "border_accent": "#0284c7",
    "text0": "#0f172a",
    "text1": "#1e293b",
    "text2": "#475569",
    "accent": "#0284c7",
    "accent_hover": "#0369a1",
    "accent_dim": "#e0f2fe",
    "gold": "#b45309",
    "gold_bright": "#92400e",
    "gold_dim": "#fef3c7",
    "teal": "#0d9488",
    "teal_hover": "#0f766e",
    "teal_dim": "#ccfbf1",
    "ok": "#059669",
    "ok_dim": "#d1fae5",
    "warn": "#d97706",
    "warn_dim": "#fef3c7",
    "err": "#dc2626",
    "err_dim": "#fee2e2",
    "term_bg": "#f8fafc",
    "term_fg": "#1e293b",
    "caption_bgr": 0x00FFFFFF,
}

DARK_THEME = {
    "name": "dark",
    "bg0": "#0f141e",
    "bg1": "#161d2b",
    "bg2": "#1c2536",
    "bg3": "#243045",
    "hover": "#2b3952",
    "border": "#334155",
    "border_accent": "#38bdf8",
    "text0": "#f8fafc",
    "text1": "#e2e8f0",
    "text2": "#94a3b8",
    "accent": "#38bdf8",
    "accent_hover": "#0ea5e9",
    "accent_dim": "#102a3a",
    "gold": "#e4c785",
    "gold_bright": "#f3dca6",
    "gold_dim": "#2b2416",
    "teal": "#14b8a6",
    "teal_hover": "#2dd4bf",
    "teal_dim": "#102d2c",
    "ok": "#34d399",
    "ok_dim": "#102d24",
    "warn": "#fbbf24",
    "warn_dim": "#2e2410",
    "err": "#f87171",
    "err_dim": "#33161a",
    "term_bg": "#0b0f17",
    "term_fg": "#e2e8f0",
    "caption_bgr": 0x002B1D16,
}


def get_theme(name: str) -> dict:
    return DARK_THEME if name == "dark" else LIGHT_THEME


def apply_windows_titlebar_theme(hwnd: int, dark: bool = False) -> None:
    """设置 Windows 10/11 原生窗口标题栏深浅色与背景色（DWM API）。"""
    if sys.platform != "win32" or not hwnd:
        return
    try:
        dwmapi = ctypes.windll.dwmapi
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(val),
                ctypes.sizeof(val),
            )
        t = DARK_THEME if dark else LIGHT_THEME
        color = ctypes.c_uint(t["caption_bgr"])
        dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd),
            ctypes.c_uint(35),
            ctypes.byref(color),
            ctypes.sizeof(color),
        )
    except Exception:
        pass


def build_qss(name: str) -> str:
    t = get_theme(name)
    return f"""
    * {{
        font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
        outline: none;
    }}
    QMainWindow, QWidget#RootCanvas, QStackedWidget {{
        background-color: {t["bg0"]};
        color: {t["text1"]};
    }}
    QScrollArea, QScrollArea > QWidget > QWidget {{
        background-color: transparent;
        border: none;
    }}
    QLabel, QCheckBox {{
        color: {t["text1"]};
        background-color: transparent;
    }}
    QFrame#Sidebar {{
        background-color: {t["bg1"]};
        border-right: 1px solid {t["border"]};
    }}
    QFrame#TopBar {{
        background-color: {t["bg1"]};
        border-bottom: 1px solid {t["border"]};
    }}
    QLabel#BrandTitle {{
        color: {t["text0"]};
        font-size: 16px;
        font-weight: 700;
    }}
    QLabel#BrandSub {{
        color: {t["text2"]};
        font-family: "Consolas", monospace;
        font-size: 11px;
    }}
    QLabel#TopTitle {{
        color: {t["text0"]};
        font-size: 15.5px;
        font-weight: 700;
    }}
    QLabel#SectionTitle {{
        color: {t["text0"]};
        font-size: 14px;
        font-weight: 700;
    }}
    QLabel#MutedLabel {{
        color: {t["text2"]};
        font-size: 12px;
    }}
    QLabel#MonoPill {{
        background-color: {t["bg2"]};
        border: 1px solid {t["border"]};
        border-radius: 11px;
        padding: 3px 10px;
        color: {t["text1"]};
        font-family: "Consolas", monospace;
        font-size: 11.5px;
    }}
    QLabel#AccentBadge {{
        background-color: {t["accent_dim"]};
        border: 1px solid {t["border_accent"]};
        border-radius: 11px;
        padding: 3px 10px;
        color: {t["accent"]};
        font-size: 11.5px;
        font-weight: 600;
    }}
    QLabel#OkBadge {{
        background-color: {t["ok_dim"]};
        border: 1px solid {t["ok"]};
        border-radius: 10px;
        padding: 2px 9px;
        color: {t["ok"]};
        font-size: 11px;
        font-weight: 700;
    }}
    QLabel#WarnBadge {{
        background-color: {t["warn_dim"]};
        border: 1px solid {t["warn"]};
        border-radius: 10px;
        padding: 2px 9px;
        color: {t["warn"]};
        font-size: 11px;
        font-weight: 700;
    }}
    QLabel#ErrBadge {{
        background-color: {t["err_dim"]};
        border: 1px solid {t["err"]};
        border-radius: 10px;
        padding: 2px 9px;
        color: {t["err"]};
        font-size: 11px;
        font-weight: 700;
    }}

    /* Sidebar Navigation */
    QPushButton[nav="true"] {{
        background-color: transparent;
        border: 1px solid transparent;
        border-radius: 9px;
        padding: 11px 13px;
        text-align: left;
        color: {t["text2"]};
        font-size: 13.5px;
        font-weight: 600;
    }}
    QPushButton[nav="true"]:hover {{
        background-color: {t["bg2"]};
        color: {t["text0"]};
    }}
    QPushButton[nav="true"][active="true"] {{
        background-color: {t["accent_dim"]};
        border: 1px solid {t["border_accent"]};
        color: {t["accent"]};
    }}

    /* Cards */
    QFrame#Card {{
        background-color: {t["bg1"]};
        border: 1px solid {t["border"]};
        border-radius: 12px;
    }}
    QFrame#HeroCard {{
        background-color: {t["bg1"]};
        border: 1.5px solid {t["border_accent"]};
        border-radius: 14px;
    }}
    QFrame#SubCard {{
        background-color: {t["bg2"]};
        border: 1px solid {t["border"]};
        border-radius: 9px;
    }}
    QFrame#HeroGridCard {{
        background-color: {t["bg2"]};
        border: 1px solid {t["border"]};
        border-radius: 10px;
    }}
    QFrame#HeroGridCard:hover {{
        background-color: {t["accent_dim"]};
        border: 1.5px solid {t["border_accent"]};
    }}
    QFrame#SubCard[state="done"] {{
        background-color: {t["ok_dim"]};
        border: 1px solid {t["ok"]};
    }}
    QFrame#SubCard[state="active"] {{
        background-color: {t["accent_dim"]};
        border: 1.5px solid {t["border_accent"]};
    }}
    QFrame#DefaultBanner {{
        background-color: {t["gold_dim"]};
        border: 1px solid {t["gold"]};
        border-radius: 10px;
    }}

    /* Buttons */
    QPushButton {{
        background-color: {t["bg1"]};
        border: 1px solid {t["border"]};
        border-radius: 8px;
        padding: 8px 14px;
        color: {t["text0"]};
        font-size: 12.5px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        background-color: {t["hover"]};
        border-color: {t["border_accent"]};
    }}
    QPushButton:pressed {{
        background-color: {t["bg3"]};
    }}
    QPushButton#PrimaryBtn {{
        background-color: {t["accent"]};
        border: 1px solid {t["accent"]};
        color: #ffffff;
        padding: 11px 22px;
        font-size: 14px;
        font-weight: 700;
        border-radius: 9px;
    }}
    QPushButton#PrimaryBtn:hover {{
        background-color: {t["accent_hover"]};
    }}
    QPushButton#PrimaryBtn[running="true"] {{
        background-color: {t["err"]};
        border-color: {t["err"]};
        color: #ffffff;
    }}
    QPushButton#GoldBtn {{
        background-color: {t["accent"]};
        border: 1px solid {t["accent"]};
        color: #ffffff;
        font-weight: 700;
    }}
    QPushButton#GoldBtn:hover {{
        background-color: {t["accent_hover"]};
    }}
    QPushButton#DangerBtn {{
        background-color: {t["err_dim"]};
        border: 1px solid {t["err"]};
        color: {t["err"]};
    }}
    QPushButton#DangerBtn:hover {{
        background-color: {t["err"]};
        color: #ffffff;
    }}
    QPushButton#TileBtn {{
        background-color: {t["bg2"]};
        border: 1px solid {t["border"]};
        border-radius: 10px;
        padding: 12px 14px;
        text-align: left;
        color: {t["text0"]};
    }}
    QPushButton#TileBtn:hover {{
        background-color: {t["accent_dim"]};
        border-color: {t["border_accent"]};
    }}

    /* Inputs & Combos */
    QLineEdit, QComboBox {{
        background-color: {t["bg1"]};
        border: 1px solid {t["border"]};
        border-radius: 8px;
        padding: 7px 10px;
        color: {t["text0"]};
        font-size: 12.5px;
        selection-background-color: {t["accent"]};
        selection-color: #ffffff;
    }}
    QLineEdit:focus, QComboBox:focus {{
        border-color: {t["border_accent"]};
    }}
    QComboBox::drop-down {{
        border: none;
        width: 24px;
    }}
    QComboBox QAbstractItemView {{
        background-color: {t["bg1"]};
        border: 1px solid {t["border"]};
        color: {t["text0"]};
        selection-background-color: {t["accent_dim"]};
        selection-color: {t["accent"]};
    }}

    /* TableView */
    QTableView {{
        background-color: {t["bg1"]};
        alternate-background-color: {t["bg2"]};
        border: 1px solid {t["border"]};
        border-radius: 10px;
        gridline-color: {t["border"]};
        color: {t["text0"]};
        font-size: 12.5px;
        selection-background-color: {t["accent_dim"]};
        selection-color: {t["accent"]};
    }}
    QHeaderView::section {{
        background-color: {t["bg2"]};
        color: {t["text1"]};
        border: none;
        border-bottom: 1px solid {t["border"]};
        padding: 8px 10px;
        font-size: 12px;
        font-weight: 700;
    }}

    /* Log Terminal */
    QPlainTextEdit#LogTerminal {{
        background-color: {t["term_bg"]};
        color: {t["term_fg"]};
        border: 1px solid {t["border"]};
        border-radius: 10px;
        padding: 10px;
        font-family: "Consolas", "Cascadia Code", monospace;
        font-size: 12px;
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {t["border"]};
        border-radius: 4px;
        min-height: 28px;
    }}
    QScrollBar::handle:vertical:hover {{
        background: {t["accent"]};
    }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0px;
    }}
    QScrollArea {{
        border: none;
        background: transparent;
    }}
    """
