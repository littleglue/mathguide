"""Shared Tk theme, helpers and small widgets."""

from __future__ import annotations

import sys
import tkinter as tk
from tkinter import ttk
from typing import Callable, Iterable

PRIMARY = "#2f6fed"
PRIMARY_DARK = "#1f4fb8"
PRIMARY_LIGHT = "#e8effd"
BG = "#f6f7fb"
CARD = "#ffffff"
BORDER = "#e3e6ee"
TEXT = "#1f2329"
MUTED = "#7a8194"
OK = "#1a7f37"
WARN = "#b45309"
ERR = "#c62828"
ACCENT = "#7c3aed"

CJK_FONT = "Microsoft YaHei UI"
MONO_FONT = "Consolas"


def set_theme(root: tk.Tk) -> None:
    """Native-looking theme with a few typographic accents.

    Colours are only applied where ttk supports them; painting ttk buttons on
    the native themes makes their labels disappear, so the "primary" buttons
    are distinguished by a bold font instead of a fill colour.
    """
    style = ttk.Style(root)
    try:
        style.theme_use("vista")
    except tk.TclError:
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
    root.configure(bg=BG)
    style.configure(".", background=BG, foreground=TEXT, font=(CJK_FONT, 10))
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("TLabel", background=BG, foreground=TEXT)
    style.configure("Muted.TLabel", foreground=MUTED)
    style.configure("Card.TLabel", background=CARD)
    style.configure("CardMuted.TLabel", background=CARD, foreground=MUTED)
    style.configure("Title.TLabel", font=(CJK_FONT, 15, "bold"))
    style.configure("H2.TLabel", font=(CJK_FONT, 11, "bold"))
    style.configure("Primary.TButton", padding=(14, 6), font=(CJK_FONT, 10, "bold"))
    style.configure("TButton", padding=(10, 4))
    style.configure("Chip.TButton", padding=(8, 2), font=(CJK_FONT, 9))
    style.configure("TNotebook", background=BG)
    style.configure("TNotebook.Tab", padding=(18, 7), font=(CJK_FONT, 10))
    style.configure("Treeview", rowheight=26, background=CARD, fieldbackground=CARD, borderwidth=0)
    style.configure("Treeview.Heading", font=(CJK_FONT, 9, "bold"))
    style.configure("TEntry", padding=3)
    style.configure("TLabelframe", background=CARD, borderwidth=1, relief="solid")
    style.configure("TLabelframe.Label", background=CARD, foreground=TEXT, font=(CJK_FONT, 10, "bold"))
    style.configure("Horizontal.TProgressbar", background=PRIMARY, troughcolor="#e6e9f2")
    style.configure("TSeparator", background=BORDER)


class ScrollFrame(ttk.Frame):
    """A vertically scrollable frame (canvas + inner frame)."""

    def __init__(self, master: tk.Misc, *, bg: str = CARD, **kw) -> None:
        super().__init__(master, **kw)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        self.scroll = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, style="Card.TFrame")
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scroll.set)
        self.scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner.bind("<Configure>", self._on_configure)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind("<Enter>", lambda _e: self._bind_wheel(True))
        self.canvas.bind("<Leave>", lambda _e: self._bind_wheel(False))
        self.bind("<Configure>", lambda _e: self._sync_width())
        # ScrollFrame is used as a plain frame by the panels; give the inner
        # content frame the available width so half the window is not wasted.
        try:
            self.pack(fill="both", expand=True)
        except tk.TclError:
            pass
        self.after(60, self._sync_width)
        self.after(400, self._sync_width)

    def _sync_width(self) -> None:
        """Stretch canvas + inner frame to the full available width."""
        try:
            width = self.winfo_width()
            if width <= 1:
                return
            bar = 20
            target = max(120, width - bar)
            if self.canvas.winfo_width() != target:
                self.canvas.configure(width=target)
            self.canvas.itemconfigure(self._window, width=target)
        except tk.TclError:
            pass

    def _on_configure(self, _event=None) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)

    def _bind_wheel(self, active: bool) -> None:
        if active:
            self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        else:
            self.canvas.unbind_all("<MouseWheel>")

    def _on_wheel(self, event) -> None:
        self.canvas.yview_scroll(int(-event.delta / 120), "units")


def hline(master: tk.Misc) -> ttk.Separator:
    return ttk.Separator(master, orient="horizontal")


def set_dpi_awareness() -> None:
    """Let Tk manage DPI by itself.

    Tk 8.6.10+ already reads the system DPI (``tk scaling``) and scales fonts
    and geometry. Announcing DPI awareness here made Windows *and* Tk scale at
    the same time (a 1.5x screen produced a 1.5x-too-large window), so the app
    deliberately stays DPI-unaware.
    """
    return


def center_window(win: tk.Misc, width: int, height: int) -> None:
    win.update_idletasks()
    try:
        screen_w = win.winfo_screenwidth()
        screen_h = win.winfo_screenheight()
    except tk.TclError:
        return
    x = max(0, (screen_w - width) // 2)
    y = max(0, (screen_h - height) // 3)
    win.geometry(f"{width}x{height}+{x}+{y}")


def bind_ctrl_enter(widget: tk.Misc, callback: Callable[[], None]) -> None:
    widget.bind("<Control-Return>", lambda _e: (callback(), "break")[1])
    widget.bind("<Control-KP_Enter>", lambda _e: (callback(), "break")[1])


def toast(root: tk.Misc, text: str, ms: int = 2200) -> None:
    """Small transient message near the bottom of the window."""
    top = tk.Toplevel(root)
    top.overrideredirect(True)
    top.attributes("-topmost", True)
    frame = tk.Frame(top, bg="#2b2f38", padx=14, pady=8)
    frame.pack()
    tk.Label(frame, text=text, bg="#2b2f38", fg="white", font=(CJK_FONT, 9)).pack()
    root.update_idletasks()
    try:
        x = root.winfo_rootx() + root.winfo_width() // 2 - 120
        y = root.winfo_rooty() + root.winfo_height() - 90
        top.geometry(f"+{x}+{y}")
    except tk.TclError:
        pass
    top.after(ms, top.destroy)


def make_menu(menu: tk.Menu, items: Iterable[tuple[str, Callable | None]]) -> None:
    for label, command in items:
        if command is None:
            menu.add_separator()
        else:
            menu.add_command(label=label, command=command)
