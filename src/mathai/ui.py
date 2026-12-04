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

# Typography: the default look follows a typeset maths book (serif body,
# centred display formulas, generous leading).
AUTO_FONT = "自动（衬线）"
BODY_FONT_CHOICES = (
    AUTO_FONT,
    "微软雅黑 UI",
    "宋体",
    "Noto Serif SC",
    "仿宋",
    "楷体",
    "Times New Roman",
    "Consolas",
)
BODY_FONT_CANDIDATES = (
    "Noto Serif SC",
    "宋体",
    "SimSun",
    "STSong",
    "华文宋体",
    "Songti SC",
    "SimSun-ExtB",
    CJK_FONT,
)
MATH_FONT_CANDIDATES = ("Cambria Math", "STIX Two Math", "Times New Roman")

_FONT_CACHE: dict[str, object] = {}


def available_families() -> set[str]:
    """Lower-cased font family names Tk knows about (cached)."""
    cached = _FONT_CACHE.get("families")
    if isinstance(cached, set):
        return cached
    try:
        import tkinter.font as tkfont

        families = {name.lower() for name in tkfont.families()}
    except Exception:  # noqa: BLE001 - no display / Tk not ready
        families = set()
    _FONT_CACHE["families"] = families
    return families


def pick_font(candidates: Iterable[str], fallback: str = CJK_FONT) -> str:
    """First installed family from ``candidates`` (Tk silently substitutes)."""
    families = available_families()
    for name in candidates:
        if name and name.lower() in families:
            return name
    return fallback


def resolve_body_font(settings) -> tuple[str, str]:
    """(body family, math family) for the transcript / previews."""
    chosen = (getattr(settings, "font_family", "") or "").strip()
    if chosen and chosen != AUTO_FONT:
        family = pick_font([chosen], CJK_FONT)
    else:
        family = pick_font(BODY_FONT_CANDIDATES, CJK_FONT)
    math_chosen = (getattr(settings, "math_family", "") or "").strip()
    if math_chosen and math_chosen != AUTO_FONT:
        math_family = pick_font([math_chosen], family)
    else:
        math_family = pick_font(MATH_FONT_CANDIDATES, family)
    return family, math_family


def configure_body_tags(
    widget: tk.Text,
    *,
    family: str,
    size: int,
    line_spacing: float = 1.6,
    math_family: str = "",
) -> None:
    """Configure every tag the transcript uses, honouring font / leading."""
    size = max(9, int(size))
    gap = max(0, int(round(size * max(0.0, float(line_spacing) - 1.0) * 1.8)))
    math_family = math_family or family
    t = widget
    t.tag_configure("body", font=(family, size), foreground="#1f2329",
                    spacing1=max(1, gap // 2), spacing2=gap, spacing3=max(2, gap))
    t.tag_configure("user_label", font=(family, max(9, size - 2), "bold"),
                    foreground=PRIMARY, spacing1=gap + 6)
    t.tag_configure("user", font=(family, size), foreground="#16233d", background="#e9effc",
                    lmargin1=24, lmargin2=24, rmargin=40,
                    spacing1=2, spacing2=gap, spacing3=2)
    t.tag_configure("ai_label", font=(family, max(9, size - 2), "bold"),
                    foreground="#7c3aed", spacing1=gap + 6)
    t.tag_configure("h1", font=(family, size + 2, "bold"), foreground="#111827",
                    spacing1=gap + 8, spacing3=gap // 2)
    t.tag_configure("h2", font=(family, size + 1, "bold"), foreground="#1b2430",
                    spacing1=gap + 6, spacing3=gap // 2)
    t.tag_configure("h3", font=(family, size, "bold"), foreground="#243040",
                    spacing1=gap + 2, spacing3=gap // 2)
    t.tag_configure("bold", font=(family, size, "bold"), foreground="#111827")
    t.tag_configure("item", lmargin1=12, lmargin2=26)
    t.tag_configure("code", font=(MONO_FONT, max(9, size - 1)),
                    background="#f2f4f8", foreground="#243040")
    t.tag_configure("hr", foreground=BORDER, spacing1=gap + 4, spacing3=gap + 4)
    t.tag_configure("muted", font=(family, max(9, size - 2)), foreground=MUTED,
                    spacing3=max(2, gap))
    t.tag_configure("error", font=(family, max(9, size - 1)), foreground=ERR,
                    spacing3=max(2, gap))
    t.tag_configure("typing", font=(family, max(9, size - 2)), foreground=MUTED)
    t.tag_configure("stream", lmargin1=0, lmargin2=0)
    # Centred display formula, like a book's display equation.
    t.tag_configure("math", font=(math_family, size + 1), foreground="#111827",
                    justify="center", lmargin1=0, lmargin2=0, rmargin=0,
                    spacing1=gap + 4, spacing2=gap, spacing3=gap + 4)
    # The echoed problem statement: quiet box that separates it from the prose.
    t.tag_configure("stmt", font=(family, size), foreground="#1d3557",
                    background="#f2f6fd", lmargin1=14, lmargin2=14, rmargin=14,
                    spacing1=gap + 4, spacing2=gap, spacing3=gap + 4)
    # Transient highlight used by the "题目索引" jump list.
    t.tag_configure("find", background="#fff3bf")


def insert_spans(
    widget: tk.Text,
    spans: Iterable[tuple[str, str]],
    *,
    base: tuple[str, ...] = ("body",),
    index: str = "end",
) -> None:
    """Insert ``(text, style)`` spans, mapping style names to tags.

    ``index`` only positions the *first* span; the rest are appended, so passing
    ``"end-1c"`` (a mark) keeps the natural order.
    """
    first = True
    for chunk, style in spans:
        if not chunk:
            continue
        tags: tuple[str, ...] = base + ((style,) if style else ())
        if first and index != "end":
            widget.insert(index, chunk, tags)
            first = False
        else:
            widget.insert("end", chunk, tags)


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
    # The vista theme gives TButton a "-width -11" minimum, which made every
    # button at least 116 px wide and clipped long labels; size to content.
    style.configure("TButton", padding=(10, 4), width=0)
    style.configure("Primary.TButton", padding=(14, 6), font=(CJK_FONT, 10, "bold"), width=0)
    style.configure("Chip.TButton", padding=(8, 2), font=(CJK_FONT, 9), width=0)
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
        self._wheel_widgets: set[str] = set()
        self._bind_wheel_tree()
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
        self._bind_wheel_tree()

    def _on_canvas(self, event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)

    def _bind_wheel_tree(self) -> None:
        """Bind the wheel on every descendant (no global bind_all hijacking).

        Using ``bind_all`` used to steal the wheel from the chat transcript and
        from other scroll areas, because ``unbind_all`` wipes every global
        handler.  Per-widget bindings keep each scroll area independent.
        """
        stack = [self.canvas, self.inner]
        while stack:
            widget = stack.pop()
            key = str(widget)
            if key not in self._wheel_widgets:
                try:
                    widget.bind("<MouseWheel>", self._on_wheel, add="+")
                    self._wheel_widgets.add(key)
                except tk.TclError:
                    pass
            try:
                stack.extend(widget.winfo_children())
            except tk.TclError:
                pass

    def _on_wheel(self, event) -> str:
        step = int(-event.delta / 120) if event.delta else 0
        if step:
            self.canvas.yview_scroll(step, "units")
        return "break"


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
