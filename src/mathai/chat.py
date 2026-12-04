"""The conversation panel: guided tutoring, streaming, citations."""

from __future__ import annotations

import base64
import json
import queue
import re
import threading
import time
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

from . import prompts
from .api import ApiError, complete, ocr_image
from .attachments import (Attachment, describe_attachment, is_image_path, is_text_path,
                          load_image, read_clipboard_image, read_text_attachment)
from .config import Settings
from .render import fix_tk_text, markdown_to_spans, strip_for_title
from .retrieval import Hit, Retriever, format_context, sources_payload
from .statements import is_placeholder, parse_exercises, problem_fingerprint, statement_from
from .storage import MODE_LABELS, Message, Store
from .ui import (BORDER, CARD, CJK_FONT, ERR, MONO_FONT, MUTED, PRIMARY, PRIMARY_DARK,
                 ScrollFrame, bind_ctrl_enter, configure_body_tags, insert_spans,
                 resolve_body_font, toast)

try:  # optional drag & drop
    from tkinterdnd2 import DND_FILES

    HAS_DND = True
except Exception:  # noqa: BLE001
    DND_FILES = None
    HAS_DND = False

APP_AI = "助手"
MODE_ORDER = ["approach", "solve", "extend", "quiz", "chat"]
MODE_DESC = {
    "approach": "先给思路",
    "solve": "完整解答",
    "extend": "拓展知识",
    "quiz": "举一反三",
    "chat": "自由问答",
}
QUICK_CHIPS = [
    ("继续深入 →", "请继续深入讲解这道题的关键步骤（仍然不要直接给出完整答案）。"),
    ("完整解答", "请给出这道题的完整解答。"),
    ("拓展知识", "请针对这道题做知识拓展：相关定理、一般化、常见变式，并提炼可迁移的方法。"),
    ("举一反三", "请围绕这道题出几道举一反三的练习题，先不给答案。"),
]
MATH_SYMBOLS = ["∫", "∑", "∏", "√", "∞", "∂", "∇", "≤", "≥", "≠", "≈", "∈", "∉", "⊂", "∪", "∩",
                "→", "⇒", "⇔", "∀", "∃", "α", "β", "γ", "θ", "λ", "μ", "π", "σ", "ω", "Δ", "矩阵", "极限", "导数", "积分"]

# A short message that asks about the *current* problem instead of posing a new
# one; it must not overwrite the remembered statement.
_FOLLOWUP_RE = re.compile(
    r"^\s*(?:\*\*)?(?:请|麻烦|帮我)?\s*(?:继续|完整|详细|解答|答案|步骤|给出|针对|围绕|"
    r"拓展|扩展|延伸|举一反三|再来|出题|谢谢|好的|可以|嗯|why|为什么|怎么想到|"
    r"这道题|这个题|上一题|第\s*\d+\s*步)"
)


class ChatView(ttk.Frame):
    """Scrolling transcript with styled tags + right-hand source panel."""

    def __init__(self, master: tk.Misc, settings_provider: Callable[[], Settings]) -> None:
        super().__init__(master, style="Card.TFrame")
        self.settings_provider = settings_provider
        self._build()

    def _build(self) -> None:
        self.paned = paned = ttk.Panedwindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True)

        left = ttk.Frame(paned, style="Card.TFrame")
        right = ttk.Frame(paned, style="Card.TFrame", padding=(8, 6))
        paned.add(left, weight=4)
        paned.add(right, weight=1)

        text_wrap = ttk.Frame(left, style="Card.TFrame", height=460)
        text_wrap.pack(fill="both", expand=True)
        text_wrap.pack_propagate(False)
        self.text = tk.Text(
            text_wrap,
            wrap="word",
            bg="white",
            fg="#1f2329",
            relief="flat",
            borderwidth=0,
            padx=18,
            pady=14,
            insertwidth=0,
            spacing1=1,
            spacing3=2,
            font=(CJK_FONT, 11),
            cursor="arrow",
        )
        self.scroll = ttk.Scrollbar(text_wrap, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=self.scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        self.scroll.pack(side="right", fill="y")
        self._configure_tags()
        self._last_text_width = 0
        self._pending_top: str | None = None
        self._sash_value = 0
        self.text.bind("<Configure>", self._on_text_configure, add="+")
        paned.bind("<ButtonRelease-1>", self._on_sash_release, add="+")
        self.after(120, self._restore_sash)

        header = ttk.Frame(right, style="Card.TFrame")
        header.pack(fill="x")
        ttk.Label(header, text="参考资料", style="H2.TLabel").pack(side="left")
        self.source_hint = ttk.Label(header, text="", style="CardMuted.TLabel")
        self.source_hint.pack(side="right")
        self.sources_box = ScrollFrame(right)
        self.sources_box.pack(fill="both", expand=True, pady=(6, 0))
        self._render_sources([])

    def _configure_tags(self) -> None:
        settings = self.settings_provider() if self.settings_provider else None
        family, math_family = (
            resolve_body_font(settings) if settings is not None else (CJK_FONT, CJK_FONT)
        )
        size = int(getattr(settings, "font_size", 11) or 11)
        spacing = float(getattr(settings, "line_spacing", 1.6) or 1.6)
        configure_body_tags(
            self.text, family=family, size=size, line_spacing=spacing, math_family=math_family
        )
        self.text.configure(font=(family, size))

    def refresh_fonts(self) -> None:
        self._configure_tags()

    # ------------------------------------------------------- pane / reflow
    def _on_sash_release(self, _event=None) -> None:
        try:
            self._sash_value = int(self.paned.sashpos(0))
        except tk.TclError:
            pass

    def _restore_sash(self) -> None:
        settings = self.settings_provider() if self.settings_provider else None
        value = int(getattr(settings, "chat_sash", 0) or 0)
        try:
            width = self.paned.winfo_width()
        except tk.TclError:
            return
        if width <= 200:
            # The paned window is not mapped yet; try again shortly.
            if getattr(self, "_sash_attempts", 0) < 20:
                self._sash_attempts = getattr(self, "_sash_attempts", 0) + 1
                self.after(120, self._restore_sash)
            return
        if not 120 < value < width - 120:
            value = int(width * 0.72)  # transcript first, sources on the right
        try:
            self.paned.sashpos(0, value)
            self._sash_value = value
        except tk.TclError:
            pass

    def sash_position(self) -> int:
        try:
            return int(self.paned.sashpos(0))
        except tk.TclError:
            return self._sash_value

    def _on_text_configure(self, _event=None) -> None:
        """Keep the reading position when the pane width changes.

        Dragging the left/right divider re-wraps every paragraph, which changes
        the scrollbar range and used to jump the transcript around.  Remembering
        the top line index and restoring it keeps the view stable.
        """
        try:
            width = self.text.winfo_width()
        except tk.TclError:
            return
        if width == self._last_text_width:
            return
        self._last_text_width = width
        if width <= 1 or self._at_end():
            self._pending_top = None
            return
        try:
            self._pending_top = self.text.index("@0,0")
        except tk.TclError:
            return
        self.after(40, self._restore_top)

    def _restore_top(self) -> None:
        index, self._pending_top = self._pending_top, None
        if not index:
            return
        try:
            self.text.yview(index)
        except tk.TclError:
            pass

    # ---------------------------------------------------------- transcript
    def clear(self) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")
        self._render_sources([])

    def _at_end(self) -> bool:
        try:
            return self.text.yview()[1] > 0.995
        except tk.TclError:
            return True

    def _scroll_end(self, force: bool = False) -> None:
        if force or self._at_end():
            self.text.see("end")

    def _append(self, text: str, tags: tuple[str, ...] = ("body",)) -> None:
        self.text.configure(state="normal")
        self.text.insert("end", text, tags)
        self.text.configure(state="disabled")

    def add_user(self, text: str, index: int | None = None) -> None:
        label = f"问题 {index} · 你" if index else "你"
        self._append(f"\n{label}\n", ("user_label",))
        self._append(fix_tk_text(text).strip() + "\n", ("user",))
        self._scroll_end(force=True)

    def add_statement(self, text: str, label: str = "题面（图片识别）") -> None:
        """Show the statement recognised from an image (or restated by the model)."""
        text = fix_tk_text(text or "").strip()
        if not text:
            return
        self._append(f"\n{label}\n", ("muted",))
        self._append(text + "\n", ("stmt",))
        self._scroll_end(force=True)

    def jump_to(self, marker: str) -> None:
        """Scroll to a saved turn marker and flash it."""
        try:
            start = self.text.index(marker + "_start")
            self.text.see(start)
            self.text.tag_add("find", start, marker + "_end")
            self.text.after(1600, lambda: self.text.tag_remove("find", "1.0", "end"))
        except tk.TclError:
            pass

    def add_assistant(self, text: str, *, mode: str = "", sources: list[dict] | None = None) -> str:
        marker = f"asst_{time.time_ns()}"
        self.text.configure(state="normal")
        self.text.insert("end", f"\n{APP_AI} · {MODE_LABELS.get(mode, mode)}\n", ("ai_label", marker))
        self.text.mark_set(marker + "_start", "end-1c")
        self.text.mark_gravity(marker + "_start", "left")
        self.text.mark_set(marker + "_end", "end-1c")
        self.text.mark_gravity(marker + "_end", "right")
        self.text.configure(state="disabled")
        self._render_body(marker, text)
        self._render_sources(sources or [])
        self._scroll_end(force=True)
        return marker

    def _render_body(self, marker: str, text: str) -> None:
        t = self.text
        t.configure(state="normal")
        start = marker + "_start"
        end = marker + "_end"
        try:
            # Delete only what this message already owns.  Deleting up to "end"
            # would swallow the label's line break (Tk keeps the last newline),
            # which glued the body onto the "助手 · 模式" caption.
            try:
                t.delete(start, end)
            except tk.TclError:
                pass
            insert_spans(t, markdown_to_spans(text), index=start)
            t.mark_set(end, "end-1c")
            t.mark_gravity(end, "right")
        finally:
            t.configure(state="disabled")

    def update_stream(self, marker: str, text: str) -> None:
        self._render_body(marker, text)
        self._scroll_end()

    def add_typing(self, text: str = "思考中…") -> str:
        marker = f"typing_{time.time_ns()}"
        self.text.configure(state="normal")
        self.text.insert("end", "\n" + text, ("typing", marker))
        self.text.configure(state="disabled")
        self._scroll_end(force=True)
        return marker

    def remove_marker(self, marker: str) -> None:
        """Delete every range tagged with ``marker`` (the typing indicator)."""
        t = self.text
        try:
            ranges = t.tag_ranges(marker)
            if not ranges:
                return
            t.configure(state="normal")
            for start, end in reversed(list(zip(ranges[::2], ranges[1::2]))):
                t.delete(start, end)
            t.configure(state="disabled")
        except tk.TclError:
            pass

    def add_notice(self, text: str) -> None:
        self._append("\n" + text + "\n", ("muted",))
        self._scroll_end(force=True)

    def add_error(self, text: str) -> None:
        self._append("\n⚠ " + text + "\n", ("error",))
        self._scroll_end(force=True)

    # ------------------------------------------------------------- sources
    def _render_sources(self, sources: list[dict]) -> None:
        for child in self.sources_box.inner.winfo_children():
            child.destroy()
        if not sources:
            ttk.Label(
                self.sources_box.inner,
                text="导入的图书会在回答问题时被检索，\n命中的原文片段会显示在这里。\n"
                     "双击片段可查看原文。",
                style="CardMuted.TLabel",
                wraplength=230,
                justify="left",
            ).pack(anchor="w", padx=6, pady=8)
            self.source_hint.configure(text="")
            return
        self.source_hint.configure(text=f"{len(sources)} 条")
        for item in sources:
            card = tk.Frame(self.sources_box.inner, bg="#fbfcfe", highlightbackground=BORDER,
                            highlightthickness=1, padx=8, pady=7, cursor="hand2")
            card.pack(fill="x", padx=2, pady=4)
            title = f"[{item.get('n')}] 《{item.get('book', '')}》"
            if item.get("page"):
                title += f" 第{item['page']}页"
            head = tk.Label(card, text=title, bg="#fbfcfe", fg=PRIMARY_DARK,
                            font=(CJK_FONT, 9, "bold"), anchor="w", justify="left", wraplength=220)
            head.pack(fill="x")
            if item.get("heading"):
                tk.Label(card, text=item["heading"][:40], bg="#fbfcfe", fg=MUTED,
                         font=(CJK_FONT, 8), anchor="w").pack(fill="x")
            excerpt = (item.get("excerpt") or "").strip()
            body = tk.Label(card, text=excerpt[:150] + ("…" if len(excerpt) > 150 else ""),
                            bg="#fbfcfe", fg="#3b4252", font=(CJK_FONT, 9), anchor="w",
                            justify="left", wraplength=220)
            body.pack(fill="x", pady=(3, 0))
            for widget in (card, head, body):
                widget.bind("<Double-Button-1>", lambda _e, it=item: self._show_source(it))

    def _show_source(self, item: dict) -> None:
        top = tk.Toplevel(self)
        top.title("原文片段")
        top.geometry("640x460")
        top.configure(bg=CARD)
        head = f"[{item.get('n')}] 《{item.get('book', '')}》"
        if item.get("page"):
            head += f" 第{item['page']}页"
        ttk.Label(top, text=head, font=(CJK_FONT, 11, "bold"), padding=10).pack(anchor="w")
        text = tk.Text(top, wrap="word", bg="white", relief="flat", padx=14, pady=10,
                       font=(CJK_FONT, 11))
        text.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        text.insert("1.0", fix_tk_text(item.get("excerpt") or ""))
        text.configure(state="disabled")

    def get_selected_text(self) -> str:
        try:
            return self.text.get("sel.first", "sel.last")
        except tk.TclError:
            return ""


class TutorPanel(ttk.Frame):
    """Session list + composer + the tutor state machine."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        store: Store,
        settings_provider: Callable[[], Settings],
        on_problem_saved: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master, style="Card.TFrame")
        self.store = store
        self.settings_provider = settings_provider
        self.on_problem_saved = on_problem_saved
        self.session_id: int | None = None
        self.busy = False
        self.events: "queue.Queue[dict]" = queue.Queue()
        self._cancel = threading.Event()
        self.mode_var = tk.StringVar(value="approach")
        self._session_map: list[int] = []
        self._last_question = ""
        self._last_assistant = ""
        self._last_mode = ""
        self._stream_marker: str | None = None
        self._stream_text = ""
        self._pending_user_text = ""
        self._typing_marker: str | None = None
        self._retrieval_hits: list[Hit] = []
        self._pending_attachments: list[tuple[int, list[Attachment]]] = []
        # --- problem statement (v1.2.0) ----------------------------------
        self._problem_statement = ""
        self._problem_message_id: int | None = None
        self._problem_saved_id: int | None = None
        self._problem_number = 0
        self._index_entries: list[dict] = []
        self._search_var = tk.StringVar()
        self._filter_job: str | None = None
        self._build()
        self._setup_dnd()
        self._load_sessions()
        self._restore_or_create_session()
        self.after(120, self._poll)

    def _setup_dnd(self) -> None:
        """Register drag & drop and context menus once every widget exists."""
        try:
            for widget in (self.input, self.view.text):
                widget.bind("<Button-3>", self._show_input_menu)
        except Exception:  # noqa: BLE001
            pass
        if not HAS_DND:
            return
        for widget in (self, self.input, self.view.text, self.attach_frame):
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self._on_drop)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        outer = ttk.Frame(self, style="Card.TFrame")
        outer.pack(fill="both", expand=True)

        side = ttk.Frame(outer, style="Card.TFrame", padding=(0, 0, 8, 0))
        side.pack(side="left", fill="y")
        side.configure(width=210)
        side.pack_propagate(False)

        top = ttk.Frame(side, style="Card.TFrame")
        top.pack(fill="x", pady=(0, 6))
        ttk.Button(top, text="＋ 新对话", style="Primary.TButton", command=self.new_session).pack(fill="x")
        row = ttk.Frame(top, style="Card.TFrame")
        row.pack(fill="x", pady=(6, 0))
        ttk.Button(row, text="删除选中", command=self.delete_selected_session).pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(row, text="清空", command=self.clear_all_sessions).pack(
            side="left", padx=(4, 0)
        )

        ttk.Label(side, text="历史对话（索引）", style="CardMuted.TLabel").pack(anchor="w", pady=(8, 2))
        search_row = ttk.Frame(side, style="Card.TFrame")
        search_row.pack(fill="x", pady=(0, 4))
        self.search_entry = ttk.Entry(search_row, textvariable=self._search_var)
        self.search_entry.pack(side="left", fill="x", expand=True)
        self.search_entry.bind("<Return>", lambda _e: self._load_sessions())
        self._search_var.trace_add("write", lambda *_args: self._queue_filter())
        ttk.Button(search_row, text="✕", width=2, command=self._clear_search).pack(
            side="left", padx=(2, 0)
        )
        list_wrap = ttk.Frame(side, style="Card.TFrame")
        list_wrap.pack(fill="both", expand=True)
        self.session_list = tk.Listbox(
            list_wrap, activestyle="none", relief="flat", borderwidth=0,
            bg="#fbfcfe", fg="#2b3242", selectbackground="#dbe6ff", selectforeground="#142a5c",
            font=(CJK_FONT, 9), highlightthickness=0, height=20,
        )
        self.session_list.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(list_wrap, orient="vertical", command=self.session_list.yview)
        sb.pack(side="right", fill="y")
        self.session_list.configure(yscrollcommand=sb.set)
        self.session_list.bind("<<ListboxSelect>>", self._on_session_select)
        self.session_list.bind("<Double-Button-1>", self._rename_session)
        self.session_list.bind("<Button-3>", self._session_menu)
        self._session_menu_obj = tk.Menu(self, tearoff=0)
        self._session_menu_obj.add_command(label="重命名…", command=self._rename_session)
        self._session_menu_obj.add_command(label="删除此对话", command=self.delete_selected_session)

        main = ttk.Frame(outer, style="Card.TFrame")
        main.pack(side="left", fill="both", expand=True)

        # toolbar
        bar = ttk.Frame(main, style="Card.TFrame")
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="深色", style="CardMuted.TLabel").pack(side="left")
        self.mode_box = ttk.Combobox(
            bar, state="readonly", width=11,
            values=[f"{MODE_DESC[m]}" for m in MODE_ORDER],
        )
        self.mode_box.set(MODE_DESC["approach"])
        self.mode_box.pack(side="left", padx=(4, 10))
        ttk.Label(bar, text="提示：首次提问默认只给思路，追问后再给完整解答", style="CardMuted.TLabel").pack(side="left")
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(bar, textvariable=self.status_var, style="CardMuted.TLabel").pack(side="right")

        # Bottom widgets are packed first so the transcript can never push them out.
        bottom = ttk.Frame(main, style="Card.TFrame")
        bottom.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Label(bottom, text="Enter 换行，Ctrl+Enter 发送", style="CardMuted.TLabel").pack(side="left")

        sym_menu = tk.Menu(self, tearoff=0)
        for sym in MATH_SYMBOLS:
            sym_menu.add_command(label=sym, command=lambda s=sym: self._insert_symbol(s))
        self.sym_btn = ttk.Menubutton(bottom, text="数学符号 ▾")
        self.sym_btn["menu"] = sym_menu
        self.sym_btn.pack(side="left", padx=(12, 0))
        ttk.Button(bottom, text="复制回答", command=self.copy_last).pack(side="left", padx=(8, 0))
        ttk.Button(bottom, text="清空显示", command=self._clear_view_only).pack(side="left", padx=(8, 0))
        self.send_btn = ttk.Button(bottom, text="发送", style="Primary.TButton", command=self.on_send)
        self.send_btn.pack(side="right")
        self.cancel_btn = ttk.Button(bottom, text="停止", command=self.cancel, state="disabled")
        self.cancel_btn.pack(side="right", padx=(0, 8))

        # image / file attachment controls
        self.attach_btn = ttk.Button(bottom, text="＋ 图片/文件", command=self.pick_files)
        self.attach_btn.pack(side="left", padx=(8, 0))
        self._attachments: list[Attachment] = []

        # Right-click menu on the composer (keeps the bottom bar compact).
        self._input_menu = tk.Menu(self, tearoff=0)
        self._input_menu.add_command(label="粘贴图片（剪贴板）", command=self.paste_image)
        self._input_menu.add_command(label="选择图片/文件…", command=self.pick_files)
        self._input_menu.add_separator()
        self._input_menu.add_command(label="粘贴文字", command=self._paste_text)
        self._input_menu.add_command(label="清空输入框", command=lambda: self.input.delete("1.0", "end"))

        composer = tk.Frame(main, bg="white", highlightbackground=BORDER, highlightthickness=1)
        composer.pack(side="bottom", fill="x", pady=(4, 0))

        # Attachment strip (hidden until something is attached).
        self.attach_frame = tk.Frame(composer, bg="white")
        self._attach_chips: list[tk.Widget] = []

        self.input = tk.Text(
            composer, height=2, wrap="word", relief="flat", borderwidth=0,
            padx=10, pady=8, font=(CJK_FONT, 11), bg="white", fg="#1f2329",
            undo=True,
        )
        self.input.pack(fill="x")
        bind_ctrl_enter(self.input, self.on_send)
        self.input.bind("<Return>", self._on_return)
        self.input.bind("<Control-v>", self._on_paste)
        self.input.bind_class("MathGuideTextPaste", "<<Paste>>", self._on_paste_event)
        self.input.bindtags(("MathGuideTextPaste",) + self.input.bindtags())

        chips = ttk.Frame(main, style="Card.TFrame")
        chips.pack(side="bottom", fill="x", pady=(6, 0))
        ttk.Label(chips, text="快捷追问：", style="CardMuted.TLabel").pack(side="left")
        for label, text in QUICK_CHIPS:
            ttk.Button(chips, text=label, style="Chip.TButton",
                       command=lambda t=text: self.send_text(t, mode=self._quick_mode(t))).pack(side="left", padx=2)
        self.save_btn = ttk.Button(chips, text="存入题库", style="Chip.TButton",
                                   command=self.save_last_problem)
        self.save_btn.pack(side="right")
        self.index_btn = ttk.Menubutton(chips, text="题目索引 ▾")
        self._index_menu = tk.Menu(self, tearoff=0)
        self.index_btn["menu"] = self._index_menu
        self.index_btn.pack(side="right", padx=(0, 6))
        self.quiz_btn = ttk.Button(chips, text="练习存入题库", style="Chip.TButton",
                                   command=self.save_exercises)
        self.quiz_btn.pack(side="right", padx=(0, 6))
        self.quiz_btn.pack_forget()

        self.view = ChatView(main, self.settings_provider)
        self.view.pack(fill="both", expand=True, pady=(0, 4))

    def _on_return(self, event) -> str:
        if not event.state & 0x0004:  # Ctrl
            self.input.insert("insert", "\n")
            return "break"
        self.on_send()
        return "break"

    def _insert_symbol(self, symbol: str) -> None:
        try:
            self.input.insert("insert", symbol)
            self.input.focus_set()
        except tk.TclError:
            pass

    def _quick_mode(self, text: str) -> str:
        if "完整解答" in text:
            return "solve"
        if "拓展" in text:
            return "extend"
        if "举一反三" in text:
            return "quiz"
        return "approach"

    # --------------------------------------------------------- attachments
    def pick_files(self) -> None:
        from tkinter import filedialog

        paths = filedialog.askopenfilenames(
            title="选择题目图片或题目文件",
            filetypes=[
                ("图片", "*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.gif;*.tif;*.tiff"),
                ("文本 / 讲义", "*.txt;*.md;*.markdown;*.tex;*.csv;*.json;*.log"),
                ("所有文件", "*.*"),
            ],
            parent=self,
        )
        if paths:
            self.add_paths(list(paths))

    def paste_image(self) -> None:
        att = read_clipboard_image(self)
        if att is None:
            toast(self.winfo_toplevel(), "剪贴板里没有图片（可先截图或复制图片再试）")
            return
        self._add_attachment(att)

    def _paste_text(self) -> None:
        try:
            text = self.clipboard_get()
        except tk.TclError:
            return
        self.input.insert("insert", text)

    def _show_input_menu(self, event) -> None:  # noqa: ANN001
        try:
            self._input_menu.tk_popup(event.x_root, event.y_root)
        except tk.TclError:
            pass

    def _on_paste(self, event) -> str | None:
        # Ctrl+V: prefer an image from the clipboard, else normal text paste.
        att = read_clipboard_image(self)
        if att is not None:
            self._add_attachment(att)
            return "break"
        return None

    def _on_paste_event(self, _event) -> None:
        # Virtual event fallback (right-click paste / Shift+Insert).
        att = read_clipboard_image(self)
        if att is not None:
            self._add_attachment(att)

    def _on_drop(self, event) -> None:  # noqa: ANN001
        try:
            paths = list(self.tk.splitlist(event.data))
        except Exception:  # noqa: BLE001
            paths = [event.data]
        self.add_paths(paths)

    def add_paths(self, paths: list[str]) -> None:
        added = 0
        for raw in paths:
            raw = str(raw).strip().strip("{}")
            path = Path(raw)
            if not path.is_file():
                continue
            if is_image_path(path):
                self._add_attachment(load_image(path))
                added += 1
            elif is_text_path(path):
                text = read_text_attachment(path)
                self.input.insert("end", text)
                self._add_attachment(
                    Attachment(path=str(path), kind="file", name=path.name, text=text)
                )
                added += 1
            else:
                toast(self.winfo_toplevel(), f"暂不支持该文件类型：{path.suffix or path.name}")
        if added:
            self.input.focus_set()

    def _add_attachment(self, att: Attachment) -> None:
        if att.error:
            toast(self.winfo_toplevel(), att.error)
            return
        for existing in self._attachments:
            if att.path and existing.path == att.path:
                return
            if not att.path and existing.data_url == att.data_url:
                return
        if len(self._attachments) >= 6:
            toast(self.winfo_toplevel(), "一次最多附 6 张图片")
            return
        self._attachments.append(att)
        self._render_attachments()

    def remove_attachment(self, index: int) -> None:
        if 0 <= index < len(self._attachments):
            self._attachments.pop(index)
            self._render_attachments()

    def _render_attachments(self) -> None:
        for child in list(self._attach_chips):
            child.destroy()
        self._attach_chips = []
        if not self._attachments:
            self.attach_frame.pack_forget()
            return
        self.attach_frame.pack(fill="x", padx=8, pady=(6, 0), before=self.input)
        tk.Label(self.attach_frame, text=f"已附加 {len(self._attachments)} 个：",
                 bg="white", fg=MUTED, font=(CJK_FONT, 9)).pack(side="left")
        for index, att in enumerate(self._attachments):
            chip = tk.Frame(self.attach_frame, bg="#eef3fd", padx=8, pady=3)
            chip.pack(side="left", padx=(0, 6))
            dims = f" {att.width}×{att.height}" if att.width else ""
            text = (f"图片{dims}" if att.is_image else att.name) or "附件"
            tk.Label(chip, text=text[:28], bg="#eef3fd", fg=PRIMARY_DARK,
                     font=(CJK_FONT, 9)).pack(side="left")
            close = tk.Label(chip, text=" ×", bg="#eef3fd", fg=MUTED,
                             font=(CJK_FONT, 9, "bold"), cursor="hand2")
            close.pack(side="left")
            close.bind("<Button-1>", lambda _e, i=index: self.remove_attachment(i))
            self._attach_chips.append(chip)

    # -------------------------------------------------------------- sessions
    def _restore_or_create_session(self) -> None:
        """Reopen the last conversation, dropping leftover empty sessions.

        Every launch used to create a fresh empty "新对话", which made deleting
        a conversation look ineffective: several blank entries stayed behind.
        """
        keep = int(self.settings_provider().last_session_id or 0) or None
        try:
            self.store.purge_empty_sessions(keep=keep)
        except Exception:  # noqa: BLE001
            pass
        session = self.store.get_session(keep) if keep else None
        if session is not None:
            self.load_session(session.id)
        else:
            self.new_session()

    def _remember_session(self) -> None:
        target = self.settings_provider()
        try:
            if target.last_session_id != int(self.session_id or 0):
                # Persist immediately: settings_provider() may hand back a
                # snapshot, so changing it in memory alone would be lost.
                from dataclasses import replace

                from .config import save_settings

                save_settings(replace(target, last_session_id=int(self.session_id or 0)))
                target.last_session_id = int(self.session_id or 0)
        except Exception:  # noqa: BLE001
            pass

    def _load_sessions(self) -> None:
        self.session_list.delete(0, "end")
        self._session_map = []
        keyword = self._search_var.get().strip()
        try:
            rows = self.store.search_sessions(keyword, 200)
        except Exception:  # noqa: BLE001
            rows = [(session, 0) for session in self.store.list_sessions(200)]
        for number, (session, hits) in enumerate(rows, start=1):
            label = session.title[:16] or "新对话"
            suffix = f" · 命中{hits}" if keyword and hits else ""
            self.session_list.insert("end", f"{number:02d} {label}{suffix}")
            self._session_map.append(session.id)
        if self.session_id in self._session_map:
            index = self._session_map.index(self.session_id)
            self.session_list.selection_clear(0, "end")
            self.session_list.selection_set(index)
            self.session_list.see(index)

    def _queue_filter(self) -> None:
        """Debounce the conversation search box (no query per keystroke)."""
        if self._filter_job is not None:
            try:
                self.after_cancel(self._filter_job)
            except tk.TclError:
                pass
        self._filter_job = self.after(220, self._apply_filter)

    def _apply_filter(self) -> None:
        self._filter_job = None
        self._load_sessions()

    def _clear_search(self) -> None:
        if self._search_var.get():
            self._search_var.set("")
        self._load_sessions()

    def _rebuild_index(self) -> None:
        """Fill the 「题目索引」 menu with this conversation's problems."""
        menu = self._index_menu
        try:
            menu.delete(0, "end")
        except tk.TclError:
            return
        if not self._index_entries:
            menu.add_command(label="（本对话还没有题目）", state="disabled")
            return
        for entry in self._index_entries[-40:]:
            label = f"{entry['n']}. {entry['title']}"
            menu.add_command(
                label=label[:46],
                command=lambda marker=entry["marker"]: self.view.jump_to(marker),
            )

    def _on_session_select(self, _event=None) -> None:
        sel = self.session_list.curselection()
        if not sel:
            return
        index = sel[0]
        if index >= len(self._session_map):
            return
        sid = self._session_map[index]
        if sid == self.session_id:
            return
        self.load_session(sid)

    def new_session(self) -> None:
        # Reuse an existing empty conversation instead of piling up blanks.
        for session in self.store.list_sessions(50):
            if session.message_count == 0:
                self.session_id = session.id
                self.view.clear()
                self._reset_turn_state()
                self._load_sessions()
                self._welcome()
                self._remember_session()
                return
        session = self.store.create_session("新对话")
        self.session_id = session.id
        self.view.clear()
        self._reset_turn_state()
        self._load_sessions()
        self._welcome()
        self._remember_session()

    def _reset_turn_state(self) -> None:
        self._last_question = ""
        self._last_assistant = ""
        self._last_mode = ""
        self._retrieval_hits = []
        self._problem_statement = ""
        self._problem_message_id = None
        self._problem_saved_id = None
        self._problem_number = 0
        self._index_entries = []
        self._rebuild_index()

    def load_session(self, session_id: int) -> None:
        session = self.store.get_session(session_id)
        if session is None:
            return
        self.session_id = session_id
        self.view.clear()
        messages = self.store.list_messages(session_id)
        self._reset_turn_state()
        if not messages:
            self._welcome()
            self._remember_session()
            return
        for message in messages:
            if message.role == "user":
                meta = message.meta or {}
                if not self._is_followup_text(message.content) or not self._problem_number:
                    self._problem_number += 1
                    self._problem_message_id = message.id
                statement = str(meta.get("statement") or "")
                if statement:
                    self._problem_statement = statement
                self.view.add_user(message.content, index=self._problem_number)
                for att in meta.get("attachments") or []:
                    label = att.get("name") or "附件"
                    self.view.add_notice("  ↳ " + str(label))
            else:
                marker = self.view.add_assistant(
                    message.content, mode=message.mode, sources=message.sources
                )
                self._last_assistant = message.content
                self._last_mode = message.mode
                statement = statement_from(message.content) or str(
                    (message.meta or {}).get("statement") or ""
                )
                if statement:
                    self._problem_statement = statement
                    self._index_entries.append(
                        {
                            "n": self._problem_number or len(self._index_entries) + 1,
                            "title": strip_for_title(statement, 22),
                            "marker": marker,
                        }
                    )
        self._rebuild_index()
        self._load_sessions()
        self._remember_session()

    def delete_current_session(self, session_id: int | None = None) -> None:
        """Delete the selected (or current) conversation, then start cleanly.

        The old flow created a brand-new empty session each time, so the list
        kept showing several identical "新对话" entries and the deletion looked
        like it had not happened.
        """
        target = session_id if session_id is not None else self.session_id
        if target is None:
            return
        _trace_step("delete: start")
        session = self.store.get_session(target)
        if session is None:
            self._load_sessions()
            return
        if not messagebox.askyesno(
            "删除对话",
            f"删除对话「{session.title}」及其全部消息？\n（题库中已保存的题目不受影响）",
            parent=self,
        ):
            return
        _trace_step("delete: confirmed")
        was_current = target == self.session_id
        self.store.delete_session(target)
        _trace_step("delete: removed from db")
        # Clean up other blank leftovers so the list never shows several
        # indistinguishable "新对话" rows.
        self.store.purge_empty_sessions(keep=None)
        _trace_step("delete: purged empties")
        if was_current:
            sessions = self.store.list_sessions(1)
            if sessions:
                self.load_session(sessions[0].id)
            else:
                self.session_id = None
                self._reset_turn_state()
                self.view.clear()
                self._welcome()
                self._remember_session()
        _trace_step("delete: current switched")
        self._load_sessions()
        _trace_step("delete: list refreshed")
        toast(self.winfo_toplevel(), "对话已删除")

    def clear_all_sessions(self) -> None:
        if not messagebox.askyesno(
            "清空全部对话", "删除所有历史对话与消息？题库与资料库不受影响。", parent=self
        ):
            return
        try:
            ids = [s.id for s in self.store.list_sessions(100000)]
            self.store.delete_sessions(ids)
        finally:
            self.session_id = None
            self._reset_turn_state()
            self.view.clear()
            self.new_session()

    def delete_selected_session(self) -> None:
        sel = self.session_list.curselection()
        if sel and sel[0] < len(self._session_map):
            self.delete_current_session(self._session_map[sel[0]])
        else:
            self.delete_current_session()

    def _rename_session(self, _event=None) -> None:
        sel = self.session_list.curselection()
        if not sel or sel[0] >= len(self._session_map):
            return
        sid = self._session_map[sel[0]]
        session = self.store.get_session(sid)
        if not session:
            return
        from tkinter import simpledialog

        title = simpledialog.askstring("重命名对话", "新的标题：", initialvalue=session.title, parent=self)
        if title:
            self.store.rename_session(sid, title)
            self._load_sessions()

    def _session_menu(self, event) -> None:
        index = self.session_list.nearest(event.y)
        if 0 <= index < len(self._session_map):
            self.session_list.selection_clear(0, "end")
            self.session_list.selection_set(index)
            self._session_menu_obj.tk_popup(event.x_root, event.y_root)

    def _welcome(self) -> None:
        self.view.clear()
        self.view.add_notice(
            "把数学题（文字、公式、截图或拍照）发给我：我会先用一行「题面：…」把题目完整复述一遍，"
            "再带你理清思路、指出考查的方法与易错点，不会一上来就给答案。\n"
            "• 回复「继续」或点击「完整解答」→ 分步详细推导\n"
            "• 点击「拓展知识」→ 相关知识地图与一般化\n"
            "• 点击「举一反三」→ 同型巩固与变式练习（可一键拆进题库）\n"
            "• 已导入的图书会自动参与检索，回答里会标出 [1][2] 出处\n"
            "• 图片：点「＋ 图片/文件」、Ctrl+V 粘贴截图，或把图片/题目文件直接拖进窗口\n"
            "• 左侧历史对话支持搜索（标题与正文）；「题目索引 ▾」可跳回本对话任一题"
        )

    # ------------------------------------------------------------- sending
    def on_send(self) -> None:
        text = self.input.get("1.0", "end").strip()
        if not text and not self._attachments:
            return
        if self.busy:
            toast(self.winfo_toplevel(), "上一条还在生成中，请稍候或点击「停止」")
            return
        mode = {v: k for k, v in MODE_DESC.items()}.get(self.mode_box.get(), "approach")
        self.input.delete("1.0", "end")
        self.send_text(text, mode=mode)

    def send_text(self, text: str, *, mode: str = "") -> None:
        if self.busy:
            toast(self.winfo_toplevel(), "上一条还在生成中，请稍候")
            return
        text = (text or "").strip()
        attachments = list(self._attachments)
        if not text and not attachments:
            return
        if not mode:
            mode = self._infer_mode(text)
        settings = self.settings_provider()
        if not settings.api_key:
            if messagebox.askyesno("需要 API Key", "还没有配置 DeepSeek API Key。现在去设置吗？"):
                self._ask_settings()
            return
        if self.session_id is None:
            self.new_session()
        # A new problem resets the statement; a follow-up keeps the previous one.
        follow_up = self._is_followup_text(text)
        new_problem = bool(text or attachments) and not follow_up
        if new_problem:
            self._problem_number += 1
            self._problem_statement = text
            self._problem_saved_id = None
        # Persist the question; placeholder text for image-only questions.
        stored_text = text or "（图片题目）"
        if self._is_first_message():
            title = strip_for_title(text) if text else f"图片题目 {time.strftime('%m-%d %H:%M')}"
            self.store.rename_session(self.session_id, title)
        user_message = self.store.add_message(
            self.session_id, "user", stored_text,
            meta={"attachments": [a.to_meta() for a in attachments]} if attachments else None,
        )
        if new_problem:
            self._problem_message_id = user_message.id
        self._pending_attachments = [(user_message.id, attachments)] if attachments else []
        self._last_question = stored_text
        self._pending_user_text = stored_text
        self.view.add_user(stored_text, index=self._problem_number or None)
        for att in attachments:
            self.view.add_notice("  ↳ " + describe_attachment(att))
        self._attachments = []
        self._render_attachments()

        self.busy = True
        self.send_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        if attachments:
            self.status_var.set("正在识别图片…")
        else:
            self.status_var.set("正在检索资料库…" if settings.retrieve_enabled else "正在生成…")
        self.mode_var.set(mode)
        self._typing_marker = self.view.add_typing("思考中…")
        self._cancel.clear()
        thread = threading.Thread(
            target=self._work, args=(stored_text, mode, attachments), name="tutor", daemon=True
        )
        thread.start()
        self._refresh_pending = True

    def _is_first_message(self) -> bool:
        return not self.store.list_messages(self.session_id or 0, limit=2)

    def _is_followup_text(self, text: str) -> bool:
        value = (text or "").strip()
        if not value:
            return False
        if len(value) > 60:
            return False
        return bool(_FOLLOWUP_RE.match(value))

    def _infer_mode(self, text: str) -> str:
        if re_search(r"(完整|详细|解答|答案|解一下|继续|步骤|过程|求解)", text):
            return "solve"
        if re_search(r"(拓展|扩展|延伸|一般化|变式|知识地图|推广)", text):
            return "extend"
        if re_search(r"(举一反三|出题|练习题|再来几道|同型)", text):
            return "quiz"
        if re_search(r"(解题技巧|方法总结|怎么想到|思路|引导|提示)", text):
            return "approach"
        if self._last_mode in ("approach", "chat") and self._last_question:
            # A follow-up in an ongoing problem naturally proceeds to the solution.
            if len(text) <= 200 and not re_search(r"^[。？!，]", text):
                return "solve"
        return "approach"

    def _work(self, question: str, mode: str, attachments: list[Attachment] | None = None) -> None:
        attachments = attachments or []
        try:
            settings = self.settings_provider()
            hits: list[Hit] = []
            if settings.retrieve_enabled and self.store.count_chunks() > 0:
                try:
                    retriever = Retriever(self.store)
                    hits = retriever.search_merged(
                        question,
                        top_k=settings.retrieve_top_k,
                        max_chars=settings.retrieve_max_chars,
                    )
                except Exception:  # noqa: BLE001
                    hits = []
            context = format_context(hits) if hits else ""
            has_images = any(att.is_image for att in attachments)
            if has_images:
                self._run_ocr(settings, attachments)
                ocr_text = "\n\n".join(
                    att.ocr_text.strip()
                    for att in attachments
                    if att.is_image and att.ocr_text.strip()
                )
                if ocr_text:
                    # Show the recognised statement right under the image.
                    self.events.put({"kind": "statement_image", "text": ocr_text})
            if has_images:
                # Compact prompt + generous budget: the vision model's internal
                # reasoning counts towards max_tokens, and a long system prompt
                # could otherwise leave an empty final answer.
                system = prompts.build_vision_system_prompt(
                    mode=mode, difficulty=settings.difficulty, context=context
                )
                system += "\n\n" + prompts.image_prompt_hint(len(attachments))
            else:
                system = prompts.build_system_prompt(
                    mode=mode, context=context, difficulty=settings.difficulty
                )
            messages = self._build_messages(system, question, mode, attachments, settings)
            self.events.put(
                {
                    "kind": "started",
                    "hits": sources_payload(hits) if settings.show_source else [],
                }
            )

            started = time.time()
            delta_cb = None
            if settings.stream:
                def emit_delta(piece: str) -> None:
                    self.events.put({"kind": "delta", "text": piece})

                delta_cb = emit_delta

            model = settings.vision_model if has_images else settings.model
            max_tokens = max(settings.max_tokens, 8192) if has_images else settings.max_tokens
            try:
                text, usage = complete(
                    api_key=settings.api_key,
                    base_url=settings.base_url,
                    model=model,
                    messages=messages,
                    temperature=settings.temperature,
                    max_tokens=max_tokens,
                    timeout=settings.timeout,
                    stream=settings.stream,
                    on_delta=delta_cb,
                    retries=2,
                )
            except ApiError as exc:
                # The vision model can spend the whole token budget on internal
                # reasoning. Fall back to a text-only pass over the OCR result.
                has_ocr = any(att.ocr_text.strip() for att in attachments if att.is_image)
                if not (has_images and has_ocr and "空内容" in str(exc)):
                    raise
                self.events.put({"kind": "notice", "message": "识图模型未返回内容，已改用图片文字识别结果继续。"})
                fallback_system = prompts.build_system_prompt(
                    mode=mode, context=context, difficulty=settings.difficulty
                )
                ocr_text = "\n\n".join(
                    f"【图片文字识别】\n{att.ocr_text.strip()}"
                    for att in attachments if att.is_image and att.ocr_text.strip()
                )
                messages = self._build_messages(
                    fallback_system, question, mode, [], settings, extra_context=ocr_text
                )
                text, usage = complete(
                    api_key=settings.api_key,
                    base_url=settings.base_url,
                    model=settings.model,
                    messages=messages,
                    temperature=settings.temperature,
                    max_tokens=settings.max_tokens,
                    timeout=settings.timeout,
                    stream=settings.stream,
                    on_delta=delta_cb,
                    retries=2,
                )
            self.events.put(
                {
                    "kind": "done",
                    "text": text,
                    "mode": mode,
                    "sources": sources_payload(hits) if settings.show_source else [],
                    "elapsed": time.time() - started,
                    "usage": usage.total_tokens,
                }
            )
        except ApiError as exc:
            self.events.put({"kind": "error", "message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            self.events.put(
                {"kind": "error", "message": f"{exc}\n{traceback.format_exc(limit=2)}"}
            )

    def _run_ocr(self, settings: Settings, attachments: list[Attachment]) -> None:
        """OCR every image attachment (LaTeX-aware) before prompting."""
        if not settings.image_ocr:
            return
        for att in attachments:
            if not att.is_image or att.ocr_text:
                continue
            payload = att.data_url.split(",", 1)[1] if "," in att.data_url else ""
            if not payload:
                continue
            try:
                att.ocr_text = ocr_image(
                    base64.b64decode(payload),
                    api_key=settings.api_key,
                    base_url=settings.base_url,
                    timeout=120.0,
                )
            except Exception as exc:  # noqa: BLE001 - fall back to the vision model
                att.ocr_text = ""
                att.error = str(exc)

    def _build_messages(
        self,
        system: str,
        question: str,
        mode: str,
        attachments: list[Attachment] | None = None,
        settings: Settings | None = None,
        extra_context: str = "",
    ) -> list[dict]:
        attachments = attachments or []
        settings = settings or self.settings_provider()
        messages: list[dict] = [{"role": "system", "content": system}]
        history = self.store.list_messages(self.session_id or 0, limit=40)
        # Drop the message we just stored (it is appended again below).
        if history and history[-1].role == "user" and history[-1].content.strip() == question.strip():
            history = history[:-1]
        for message in history[-14:]:
            role = "assistant" if message.role == "assistant" else "user"
            content = message.content
            if role == "assistant" and len(content) > 12000:
                content = content[:12000] + "\n…（后文略）"
            messages.append({"role": role, "content": content})

        # ---- final user turn -------------------------------------------
        if attachments:
            messages.append(
                {
                    "role": "user",
                    "content": self._build_multimodal_content(
                        question, attachments, mode, settings
                    ),
                }
            )
        else:
            prompt_text = prompts.build_user_prompt(question, mode=mode)
            if extra_context.strip():
                prompt_text += "\n\n" + extra_context
            messages.append({"role": "user", "content": prompt_text})
        return messages

    def _build_multimodal_content(
        self,
        question: str,
        attachments: list[Attachment],
        mode: str,
        settings: Settings,
    ) -> list[dict]:
        """OpenAI-style multimodal content: text part + image_url parts."""
        text_parts: list[str] = []
        base_prompt = prompts.build_user_prompt(question, mode=mode)
        if not question.strip() or question.strip() in ("（图片题目）",):
            base_prompt = prompts.build_user_prompt(
                "（题面见图片，请先准确读出题目再作答）", mode=mode
            )
        text_parts.append(base_prompt)
        ocr_blocks: list[str] = []
        for index, att in enumerate(attachments, start=1):
            if att.is_image:
                if att.ocr_text.strip():
                    ocr_blocks.append(
                        f"【图片文字识别 #{index}】\n{att.ocr_text.strip()}"
                    )
            elif att.text:
                ocr_blocks.append(f"【随附文件 #{index}：{att.name}】\n{att.text[:8000]}")
        if ocr_blocks:
            text_parts.append("\n\n" + "\n\n".join(ocr_blocks))
        if any(att.error for att in attachments):
            errs = "；".join(a.error for a in attachments if a.error)
            text_parts.append(f"\n\n（注意：部分图片识别失败：{errs}。请直接看图作答。）")

        content: list[dict] = [{"type": "text", "text": "\n".join(text_parts)}]
        for att in attachments:
            if att.is_image and att.data_url:
                content.append(
                    {"type": "image_url", "image_url": {"url": att.data_url, "detail": "auto"}}
                )
        return content

    # --------------------------------------------------------------- polling
    def _poll(self) -> None:
        try:
            self._drain()
        finally:
            self.after(120, self._poll)

    def _drain(self) -> None:
        started = False
        while True:
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            kind = event.get("kind")
            if kind == "started":
                started = True
                self._remove_typing()
                self._retrieval_hits = []
                self._stream_text = ""
                self._stream_marker = self.view.add_assistant(
                    "", mode=self.mode_var.get(), sources=event.get("hits") or []
                )
                self.status_var.set("生成中…")
                self._show_quiz_button(False)
            elif kind == "statement_image":
                self._handle_image_statement(event.get("text") or "")
            elif kind == "delta":
                if not self._stream_marker:
                    self._remove_typing()
                    self._stream_marker = self.view.add_assistant("", mode=self.mode_var.get())
                self._stream_text += event.get("text", "")
                if not event.get("quiet"):
                    self.view.update_stream(self._stream_marker, self._stream_text)
            elif kind == "done":
                self._remove_typing()
                text = event.get("text") or self._stream_text
                sources = event.get("sources") or []
                if not self._stream_marker:
                    self._stream_marker = self.view.add_assistant("", mode=event.get("mode", ""))
                self.view.update_stream(self._stream_marker, text)
                self.view._render_sources(sources)
                self._last_assistant = text
                self._last_mode = event.get("mode", "")
                statement = statement_from(text)
                if statement:
                    if statement != self._problem_statement:
                        self._problem_saved_id = None
                    self._problem_statement = statement
                    self._index_entries.append(
                        {
                            "n": self._problem_number or len(self._index_entries) + 1,
                            "title": strip_for_title(statement, 22),
                            "marker": self._stream_marker,
                        }
                    )
                    self._rebuild_index()
                self._persist_attachment_meta()
                meta = {
                    "elapsed": round(event.get("elapsed", 0), 1),
                    "tokens": event.get("usage", 0),
                }
                if statement:
                    meta["statement"] = statement
                self.store.add_message(
                    self.session_id or 0,
                    "assistant",
                    text,
                    mode=event.get("mode", ""),
                    sources=sources,
                    meta=meta,
                )
                self._finish_busy(
                    f"完成 · {event.get('elapsed', 0):.1f}s · 约 {event.get('usage', 0)} tokens"
                )
                self._refresh_sessions_after_turn()
                self._show_quiz_button(event.get("mode") == "quiz")
                if (
                    self.settings_provider().auto_save_problems
                    and event.get("mode") in ("approach", "solve")
                    and self._problem_statement
                    and not is_placeholder(self._problem_statement)
                ):
                    self._auto_save_problem(text)
            elif kind == "notice":
                self.view.add_notice("（" + str(event.get("message") or "") + "）")
            elif kind == "classified":
                if self.on_problem_saved:
                    self.on_problem_saved()
                self.view.add_notice(
                    "（题库元数据已自动标注；可在「题库」页继续完善题型、笔记与掌握度）"
                )
            elif kind == "error":
                self._remove_typing()
                self._finish_busy("出错")
                self.view.add_error(event.get("message") or "未知错误")
        if not started and self.busy and self._stream_marker is None and self._typing_marker is None:
            self._typing_marker = self.view.add_typing("思考中…")

    def _handle_image_statement(self, text: str) -> None:
        """Show the OCR statement under the picture and remember it."""
        text = (text or "").strip()
        if not text:
            return
        if not self._problem_statement or is_placeholder(self._problem_statement):
            self._problem_statement = text
            self._problem_saved_id = None
        self.view.add_statement(text, label="题面（图片识别）")
        attachments = [att for _mid, items in self._pending_attachments for att in items]
        meta: dict = {"statement": text}
        if attachments:
            meta["attachments"] = [att.to_meta() for att in attachments]
        try:
            if self._problem_message_id:
                self.store.update_message_meta(self._problem_message_id, meta)
        except Exception:  # noqa: BLE001
            pass

    def _persist_attachment_meta(self) -> None:
        """Store the OCR result (and the statement) alongside the user message."""
        pending = getattr(self, "_pending_attachments", None) or []
        statement = (
            "" if not self._problem_statement or is_placeholder(self._problem_statement)
            else self._problem_statement
        )
        for message_id, attachments in pending:
            if not attachments:
                continue
            if not statement and not any(att.ocr_text or att.error for att in attachments):
                continue
            meta: dict = {"attachments": [att.to_meta() for att in attachments]}
            if statement:
                meta["statement"] = statement
            try:
                self.store.update_message_meta(message_id, meta)
            except Exception:  # noqa: BLE001
                pass
        self._pending_attachments = []

    def _show_quiz_button(self, visible: bool) -> None:
        try:
            if visible:
                self.quiz_btn.pack(side="right", padx=(0, 6))
            else:
                self.quiz_btn.pack_forget()
        except tk.TclError:
            pass

    def _remove_typing(self) -> None:
        if self._typing_marker:
            self.view.remove_marker(self._typing_marker)
            self._typing_marker = None

    def _finish_busy(self, status: str) -> None:
        self.busy = False
        self.send_btn.configure(state="normal")
        self.cancel_btn.configure(state="disabled")
        self.status_var.set(status)
        self._stream_marker = None
        self._stream_text = ""
        # The session list is only refreshed when a title changed (see below);
        # rebuilding it on every reply would reset the listbox selection.

    def _refresh_sessions_after_turn(self) -> None:
        if getattr(self, "_refresh_pending", False):
            self._refresh_pending = False
            self._load_sessions()

    def cancel(self) -> None:
        self._cancel.set()
        self.status_var.set("已请求停止（当前请求会尽快结束）")

    # ----------------------------------------------------------- problems
    def _difficulty_value(self) -> str:
        difficulty = self.settings_provider().difficulty
        return difficulty if difficulty in ("基础", "进阶", "竞赛", "考研") else "进阶"

    def _origin_label(self) -> str:
        return f"对话 #{self.session_id}" if self.session_id else "对话"

    def _save_problem(
        self,
        *,
        statement: str,
        solution: str = "",
        kind: str = "原题",
        parent_id: int | None = None,
        answer: str = "",
        title: str = "",
        remember: bool = True,
    ) -> tuple[int | None, bool]:
        """Upsert into the problem bank; returns ``(id, created)``."""
        statement = (statement or "").strip()
        if not statement:
            return None, False
        try:
            pid, created = self.store.upsert_problem(
                title=title or strip_for_title(statement, 40),
                statement=statement,
                solution=solution or "",
                answer=answer or "",
                source="对话",
                origin=self._origin_label(),
                session_id=self.session_id,
                message_id=self._problem_message_id,
                kind=kind,
                parent_id=parent_id,
                difficulty=self._difficulty_value(),
            )
        except Exception as exc:  # noqa: BLE001
            self.view.add_error(f"存入题库失败：{exc}")
            return None, False
        if remember:
            self._problem_saved_id = pid
        if self.on_problem_saved:
            self.on_problem_saved()
        return pid, created

    def save_last_problem(self) -> None:
        if not self._last_assistant:
            toast(self.winfo_toplevel(), "还没有可保存的解答")
            return
        statement = self._problem_statement or self._last_question
        if not statement or is_placeholder(statement):
            if not messagebox.askyesno(
                "题面缺失",
                "这道题没有识别到题面（可能是纯图片题）。\n用解答的第一行作为题面保存吗？",
                parent=self,
            ):
                return
            statement = strip_for_title(self._last_assistant, 80)
            self._problem_statement = statement
        pid, created = self._save_problem(statement=statement, solution=self._last_assistant)
        if pid is None:
            toast(self.winfo_toplevel(), "保存失败：请查看对话里的错误提示")
            return
        toast(
            self.winfo_toplevel(),
            "已存入题库（可在「题库」页补全题型与笔记）" if created
            else "已更新题库中的同一道题（未重复录入）",
        )
        if created:
            self.describe_problem_async(pid)

    def _auto_save_problem(self, answer: str) -> None:
        statement = self._problem_statement
        if not statement or is_placeholder(statement):
            return
        pid, created = self._save_problem(statement=statement, solution=answer)
        if pid is None:
            return
        if created:
            self.describe_problem_async(pid)
            self.view.add_notice("（本题已自动存入题库，可在「题库」页完善题型标签）")

    def save_exercises(self) -> None:
        """Split a 举一反三 answer into separate bank entries (v1.2.0)."""
        items = parse_exercises(self._last_assistant or "")
        if not items:
            toast(self.winfo_toplevel(), "没有找到可拆分的练习题（先点「举一反三」生成）")
            return
        parent = self._problem_saved_id
        if parent is None and self._problem_statement:
            existing = self.store.find_problem_by_fingerprint(
                problem_fingerprint(self._problem_statement)
            )
            parent = existing.id if existing else None
        added = existing = 0
        for item in items:
            pid, created = self._save_problem(
                statement=item["statement"],
                solution=item.get("answer", ""),
                answer=item.get("answer", ""),
                kind="练习",
                parent_id=parent,
                title=strip_for_title(item["statement"], 40),
                remember=False,
            )
            if pid is None:
                continue
            if created:
                added += 1
            else:
                existing += 1
        toast(
            self.winfo_toplevel(),
            f"已存入题库：新增 {added} 道练习" + (f"（已存在 {existing} 道）" if existing else ""),
        )

    def describe_problem_async(self, problem_id: int) -> None:
        settings = self.settings_provider()
        if not settings.api_key:
            return
        problem = self.store.get_problem(problem_id)
        if problem is None:
            return
        taxonomy = self.store.list_types()

        def work() -> None:
            try:
                raw, _ = complete(
                    api_key=settings.api_key,
                    base_url=settings.base_url,
                    model=settings.model,
                    messages=[
                        {"role": "system", "content": "你只输出 JSON，不要输出其它内容。"},
                        {"role": "user", "content": prompts.classify_prompt(problem.statement or problem.title, taxonomy)},
                    ],
                    temperature=0.1,
                    max_tokens=600,
                    timeout=60,
                    stream=False,
                    retries=1,
                )
                data = _parse_json(raw)
                if not data:
                    return
                allowed = ("title", "category", "ptype", "difficulty", "method", "note")
                fields = {k: data[k] for k in allowed if isinstance(data.get(k), str) and data.get(k).strip()}
                if isinstance(data.get("tags"), list):
                    fields["tags"] = [str(t)[:20] for t in data["tags"]][:8]
                if fields.get("difficulty") not in ("基础", "进阶", "竞赛", "考研"):
                    fields.pop("difficulty", None)
                category = fields.pop("category", "")
                ptype = fields.pop("ptype", "")
                if category:
                    fields["category"] = category
                    if ptype:
                        self.store.add_type(category, ptype)
                        fields["ptype"] = ptype
                self.store.update_problem(problem_id, **fields)
                self.events.put({"kind": "classified", "problem_id": problem_id})
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, name="classify", daemon=True).start()

    def copy_last(self) -> None:
        if not self._last_assistant:
            toast(self.winfo_toplevel(), "没有可复制的内容")
            return
        self.clipboard_clear()
        self.clipboard_append(self._last_assistant)
        toast(self.winfo_toplevel(), "已复制最近一次回答（含 LaTeX 原文）")

    def _clear_view_only(self) -> None:
        self.view.clear()
        self._welcome()

    def _ask_settings(self) -> None:
        top = self.winfo_toplevel()
        if hasattr(top, "open_settings"):
            top.open_settings()


def re_search(pattern: str, text: str) -> bool:
    import re

    return re.search(pattern, text or "") is not None


def _trace_step(message: str) -> None:
    """Optional debugging breadcrumb (enabled with MATHGUIDE_DEBUG=1)."""
    import os

    if not os.environ.get("MATHGUIDE_DEBUG"):
        return
    try:
        with open(os.path.join(os.environ.get("TEMP", "."), "mathguide-trace.txt"), "a", encoding="utf-8") as fh:
            fh.write(message + "\n")
    except OSError:
        pass


def _parse_json(raw: str) -> dict | None:
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        obj = json.loads(raw[start : end + 1])
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None
