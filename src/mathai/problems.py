"""Problem bank tab: 题库 with taxonomy, mastery, AI help, imports and sources."""

from __future__ import annotations

import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Callable

from . import prompts
from .api import ApiError, complete
from .config import Settings
from .render import markdown_to_spans, strip_for_title
from .statements import (parse_json_array, parse_json_object, split_problem_blocks,
                         statement_from)
from .storage import DIFFICULTIES, MASTERIES, MASTERY_LABELS, Problem, Store
from .ui import (BORDER, CARD, CJK_FONT, MUTED, PRIMARY, configure_body_tags,
                 insert_spans, resolve_body_font, toast)

KINDS = ("原题", "变式", "练习")
SOURCES = ("对话", "手动", "导入", "AI")
KIND_FILTERS = ("全部类型", *KINDS)
SOURCE_FILTERS = ("全部来源", *SOURCES)


class ProblemsPanel(ttk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        store: Store,
        settings_provider: Callable[[], Settings],
        ask_tutor: Callable[[str, str], None] | None = None,
        on_open_session: Callable[[int], None] | None = None,
    ) -> None:
        super().__init__(master, style="Card.TFrame", padding=12)
        self.store = store
        self.settings_provider = settings_provider
        self.ask_tutor = ask_tutor
        self.on_open_session = on_open_session
        self.current: Problem | None = None
        self._row_ids: list[int] = []
        self._loading = False
        self._ai_busy = False
        self._build()
        self.refresh_types()
        self.refresh()
        self.refresh_fonts()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        header = ttk.Frame(self, style="Card.TFrame")
        header.pack(fill="x")
        # Buttons first: they must never be squeezed out by the long stats line.
        ttk.Button(header, text="导出 JSON", command=lambda: self.export("json")).pack(side="right")
        ttk.Button(header, text="导出 Markdown",
                   command=lambda: self.export("md")).pack(side="right", padx=(0, 6))
        ttk.Button(header, text="合并重复题目",
                   command=self.merge_duplicates).pack(side="right", padx=(0, 6))
        ttk.Button(header, text="＋ 导入题目…", style="Primary.TButton",
                   command=self.open_import).pack(side="right", padx=(0, 6))
        ttk.Label(header, text="我的题库", style="Title.TLabel").pack(side="left")
        self.stats_var = tk.StringVar()
        ttk.Label(header, textvariable=self.stats_var, style="CardMuted.TLabel").pack(
            side="left", padx=12, pady=(6, 0)
        )

        split = ttk.Panedwindow(self, orient="vertical")
        split.pack(fill="both", expand=True, pady=(4, 0))

        top = ttk.Frame(split, style="Card.TFrame")
        split.add(top, weight=2)

        # -------- filters -------------------------------------------------
        filt = ttk.Frame(top, style="Card.TFrame")
        filt.pack(fill="x", pady=(0, 4))
        self.keyword_var = tk.StringVar()
        entry = ttk.Entry(filt, textvariable=self.keyword_var, width=22)
        entry.pack(side="left")
        entry.bind("<Return>", lambda _e: self.refresh())
        ttk.Button(filt, text="搜索", command=self.refresh).pack(side="left", padx=(4, 10))

        self.cat_var = tk.StringVar(value="全部分类")
        self.cat_box = ttk.Combobox(filt, textvariable=self.cat_var, state="readonly", width=12)
        self.cat_box.pack(side="left")
        self.cat_box.bind("<<ComboboxSelected>>", lambda _e: self._on_cat_change())

        self.type_var = tk.StringVar(value="全部题型")
        self.type_box = ttk.Combobox(filt, textvariable=self.type_var, state="readonly", width=14)
        self.type_box.pack(side="left", padx=(4, 0))

        self.diff_var = tk.StringVar(value="全部难度")
        ttk.Combobox(filt, textvariable=self.diff_var, state="readonly", width=8,
                     values=["全部难度", *DIFFICULTIES]).pack(side="left", padx=(4, 0))
        self.mastery_var = tk.StringVar(value="全部掌握度")
        ttk.Combobox(filt, textvariable=self.mastery_var, state="readonly", width=10,
                     values=["全部掌握度", *MASTERIES]).pack(side="left", padx=(4, 0))
        ttk.Button(filt, text="重置", command=self._reset_filters).pack(side="left", padx=(8, 0))

        filt2 = ttk.Frame(top, style="Card.TFrame")
        filt2.pack(fill="x", pady=(0, 4))
        self.kind_var = tk.StringVar(value="全部类型")
        ttk.Combobox(filt2, textvariable=self.kind_var, state="readonly", width=10,
                     values=list(KIND_FILTERS)).pack(side="left")
        self.source_var = tk.StringVar(value="全部来源")
        ttk.Combobox(filt2, textvariable=self.source_var, state="readonly", width=10,
                     values=list(SOURCE_FILTERS)).pack(side="left", padx=(4, 0))
        self.star_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(filt2, text="只看收藏", variable=self.star_var,
                        command=self.refresh).pack(side="left", padx=(8, 0))
        ttk.Label(filt2, text="类型：原题 / 变式（挂在原题下）/ 练习（举一反三拆出的题）",
                  style="CardMuted.TLabel").pack(side="left", padx=(10, 0))

        # -------- problem table ------------------------------------------
        table = ttk.Frame(top, style="Card.TFrame")
        table.pack(fill="both", expand=True)
        columns = ("star", "title", "ctype", "kind", "diff", "mastery", "source", "updated")
        self.tree = ttk.Treeview(table, columns=columns, show="headings",
                                 selectmode="browse", height=4)
        for key, label, width, anchor in (
            ("star", "★", 30, "center"),
            ("title", "题面", 330, "w"),
            ("ctype", "分类 / 题型", 240, "w"),
            ("kind", "类型", 60, "center"),
            ("diff", "难度", 60, "center"),
            ("mastery", "掌握度", 96, "center"),
            ("source", "来源", 90, "center"),
            ("updated", "更新", 108, "center"),
        ):
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, anchor=anchor)
        self.tree.pack(side="left", fill="both", expand=True)
        ys = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        ys.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=ys.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-Button-1>", lambda _e: self.focus_statement())

        # -------- editor --------------------------------------------------
        self.editor = ttk.LabelFrame(split, text="题目详情", padding=8)
        split.add(self.editor, weight=3)
        editor = ttk.Frame(self.editor, style="Card.TFrame")
        editor.pack(fill="both", expand=True)

        body = ttk.Panedwindow(editor, orient="horizontal")
        body.pack(fill="both", expand=True)
        fields = ttk.Frame(body, style="Card.TFrame")
        ai_panel = ttk.Frame(body, style="Card.TFrame", padding=(8, 0, 0, 0), width=344)
        ai_panel.pack_propagate(False)
        body.add(fields, weight=4)
        body.add(ai_panel, weight=0)
        self._bind_split(body, 0.72)
        self._bind_split(split, 0.32)

        for column in (1, 3, 5):
            fields.columnconfigure(column, weight=1)

        self.title_var = tk.StringVar()
        ttk.Label(fields, text="标题").grid(row=0, column=0, sticky="w")
        ttk.Entry(fields, textvariable=self.title_var).grid(
            row=0, column=1, columnspan=4, sticky="we", padx=(6, 0)
        )
        ttk.Button(fields, text="收藏", style="Chip.TButton",
                   command=self.toggle_star).grid(row=0, column=5, padx=(6, 0))

        self.cat_edit = tk.StringVar()
        ttk.Label(fields, text="分类").grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.cat_edit_box = ttk.Combobox(fields, textvariable=self.cat_edit, width=16)
        self.cat_edit_box.grid(row=1, column=1, sticky="we", padx=(6, 0), pady=(4, 0))
        ttk.Button(fields, text="＋", width=3, command=self.add_category).grid(
            row=1, column=2, padx=(2, 6), pady=(6, 0)
        )

        self.type_edit = tk.StringVar()
        ttk.Label(fields, text="题型").grid(row=1, column=3, sticky="w", pady=(4, 0))
        self.type_edit_box = ttk.Combobox(fields, textvariable=self.type_edit, width=16)
        self.type_edit_box.grid(row=1, column=4, sticky="we", padx=(6, 0), pady=(4, 0))
        ttk.Button(fields, text="＋", width=3, command=self.add_type).grid(
            row=1, column=5, padx=(2, 0), pady=(6, 0)
        )

        self.diff_edit = tk.StringVar(value="进阶")
        ttk.Label(fields, text="难度").grid(row=2, column=0, sticky="w", pady=(4, 0))
        ttk.Combobox(fields, textvariable=self.diff_edit, state="readonly", width=9,
                     values=list(DIFFICULTIES)).grid(
            row=2, column=1, sticky="we", padx=(6, 0), pady=(6, 0)
        )
        self.mastery_edit = tk.StringVar(value="未掌握")
        ttk.Label(fields, text="掌握度").grid(row=2, column=3, sticky="w", pady=(4, 0))
        ttk.Combobox(fields, textvariable=self.mastery_edit, state="readonly", width=11,
                     values=list(MASTERIES)).grid(
            row=2, column=4, sticky="we", padx=(6, 0), pady=(6, 0)
        )
        self.kind_edit = tk.StringVar(value="原题")
        ttk.Label(fields, text="类型").grid(row=2, column=5, sticky="e", pady=(4, 0))
        ttk.Combobox(fields, textvariable=self.kind_edit, state="readonly", width=8,
                     values=list(KINDS)).grid(row=2, column=6, sticky="w", padx=(4, 0), pady=(4, 0))

        self.method_var = tk.StringVar()
        ttk.Label(fields, text="核心方法").grid(row=3, column=0, sticky="w", pady=(4, 0))
        ttk.Entry(fields, textvariable=self.method_var).grid(
            row=3, column=1, columnspan=3, sticky="we", padx=(6, 0), pady=(6, 0)
        )
        self.tags_var = tk.StringVar()
        ttk.Label(fields, text="标签").grid(row=3, column=4, sticky="w", pady=(4, 0))
        ttk.Entry(fields, textvariable=self.tags_var).grid(
            row=3, column=5, columnspan=2, sticky="we", padx=(6, 0), pady=(6, 0)
        )

        self._field_specs = [
            ("题目", "statement", 4),
            ("答案", "answer", 3),
            ("解答", "solution", 6),
            ("笔记 / 错因", "note", 3),
        ]
        self._texts: dict[str, tk.Text] = {}
        tab = ttk.Notebook(fields)
        tab.grid(row=4, column=0, columnspan=7, sticky="nsew", pady=(8, 0))
        fields.rowconfigure(4, weight=1)
        self.tabs = tab
        for label, key, height in self._field_specs:
            frame = ttk.Frame(tab, style="Card.TFrame", padding=4)
            tab.add(frame, text=label)
            text = tk.Text(frame, height=height, wrap="word", relief="flat", bg="#fbfcfe",
                           font=(CJK_FONT, 10), padx=8, pady=6, undo=True)
            text.pack(fill="both", expand=True)
            self._texts[key] = text
        preview_frame = ttk.Frame(tab, style="Card.TFrame", padding=4)
        tab.add(preview_frame, text="预览")
        self.preview = tk.Text(preview_frame, height=6, wrap="word", relief="flat",
                               bg="#ffffff", padx=12, pady=8, cursor="arrow")
        self.preview.pack(fill="both", expand=True)
        self.preview.configure(state="disabled")
        tab.bind("<<NotebookTabChanged>>", lambda _e: self._on_tab_changed())

        actions = ttk.Frame(fields, style="Card.TFrame")
        actions.grid(row=5, column=0, columnspan=7, sticky="we", pady=(8, 0))
        # Compact chips: the row must fit next to the fixed-width AI panel.
        ttk.Button(actions, text="保存修改", style="Primary.TButton",
                   command=self.save).pack(side="left")
        ttk.Button(actions, text="新建", command=self.new_problem).pack(side="left", padx=(6, 0))
        ttk.Button(actions, text="删除", command=self.delete).pack(side="left", padx=(6, 0))
        ttk.Button(actions, text="复制 LaTeX", style="Chip.TButton",
                   command=self.copy_latex).pack(side="left", padx=(6, 0))
        ttk.Button(actions, text="让助手讲解", style="Chip.TButton",
                   command=self.ask_explain).pack(side="left", padx=(6, 0))
        ttk.Button(actions, text="出同型题", style="Chip.TButton",
                   command=self.ask_quiz).pack(side="left", padx=(6, 0))
        ttk.Button(actions, text="打开原对话", style="Chip.TButton",
                   command=self.open_source).pack(side="left", padx=(12, 0))
        ttk.Button(actions, text="设为变式", style="Chip.TButton",
                   command=self.make_variant).pack(side="left", padx=(4, 0))
        self.source_var_label = tk.StringVar(value="来源：—")

        self._build_ai_panel(ai_panel)

    def _bind_split(self, paned: ttk.Panedwindow, fraction: float) -> None:
        """Place the paned divider once the widget is actually laid out."""
        state = {"done": False}

        def apply(_event=None) -> None:
            if state["done"]:
                return
            try:
                horizontal = str(paned.cget("orient")) == "horizontal"
                size = paned.winfo_width() if horizontal else paned.winfo_height()
            except tk.TclError:
                return
            if size <= 120:
                return
            try:
                paned.sashpos(0, int(size * fraction))
                state["done"] = True
            except tk.TclError:
                pass

        paned.bind("<Configure>", apply, add="+")
        self.after(250, apply)
        self.after(900, apply)

    def _build_ai_panel(self, parent: ttk.Frame) -> None:
        head = ttk.Frame(parent, style="Card.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text="AI 助手", style="H2.TLabel").pack(side="left")
        self.ai_status = tk.StringVar(value="选中题目后可提问")
        ttk.Label(head, textvariable=self.ai_status, style="CardMuted.TLabel").pack(
            side="right"
        )

        self.ai_output = tk.Text(parent, height=6, width=24, wrap="word", relief="flat",
                                 bg="#fbfcfe", padx=8, pady=6)
        self.ai_output.pack(fill="both", expand=True, pady=(4, 4))
        self.ai_output.configure(state="disabled")

        quick = ttk.Frame(parent, style="Card.TFrame")
        quick.pack(fill="x")
        for label, command in (
            ("AI 分类", self.ai_classify),
            ("AI 校对题面", self.ai_fix_statement),
            ("AI 补全解答", self.ai_solve),
        ):
            ttk.Button(quick, text=label, style="Chip.TButton", command=command).pack(
                side="left", padx=(0, 4)
            )

        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill="x", pady=(4, 0))
        self.ai_input = tk.Text(row, height=2, width=20, wrap="word", relief="solid", borderwidth=1,
                                font=(CJK_FONT, 10), padx=6, pady=4)
        self.ai_input.pack(side="left", fill="both", expand=True)
        ttk.Button(row, text="发送", style="Primary.TButton",
                   command=self.ai_ask).pack(side="left", padx=(4, 0))

    # --------------------------------------------------------------- fonts
    def refresh_fonts(self) -> None:
        settings = self.settings_provider()
        family, math_family = resolve_body_font(settings)
        size = int(getattr(settings, "font_size", 11) or 11)
        spacing = float(getattr(settings, "line_spacing", 1.6) or 1.6)
        for widget in (self.preview, self.ai_output):
            configure_body_tags(widget, family=family, size=max(9, size - 1),
                                line_spacing=spacing, math_family=math_family)
            widget.configure(font=(family, max(9, size - 1)))
        self.ai_output.tag_configure("ai_q", foreground=PRIMARY, font=(family, max(9, size - 1), "bold"))
        self._render_preview()

    # --------------------------------------------------------------- filters
    def _reset_filters(self) -> None:
        self.keyword_var.set("")
        self.cat_var.set("全部分类")
        self.type_var.set("全部题型")
        self.diff_var.set("全部难度")
        self.mastery_var.set("全部掌握度")
        self.kind_var.set("全部类型")
        self.source_var.set("全部来源")
        self.star_var.set(False)
        self.refresh_types()
        self.refresh()

    def refresh_types(self) -> None:
        cats = ["全部分类", *self.store.list_categories()]
        self.cat_box.configure(values=cats)
        current = self.cat_var.get()
        if current not in cats:
            self.cat_var.set("全部分类")
        self._update_type_values()

    def _update_type_values(self) -> None:
        cat = self.cat_var.get()
        if cat in ("", "全部分类"):
            types = sorted({t["name"] for t in self.store.list_types()})
        else:
            types = [t["name"] for t in self.store.list_types(cat)]
        values = ["全部题型", *types]
        self.type_box.configure(values=values)
        if self.type_var.get() not in values:
            self.type_var.set("全部题型")
        self.cat_edit_box.configure(values=self.store.list_categories())
        if cat not in ("", "全部分类"):
            self.type_edit_box.configure(values=[t["name"] for t in self.store.list_types(cat)])
        else:
            self.type_edit_box.configure(values=sorted({t["name"] for t in self.store.list_types()}))

    def _on_cat_change(self) -> None:
        self._update_type_values()
        self.refresh()

    # ---------------------------------------------------------------- data
    def refresh(self) -> None:
        selected = self.current.id if self.current else None
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._row_ids = []
        cat = "" if self.cat_var.get() in ("", "全部分类") else self.cat_var.get()
        ptype = "" if self.type_var.get() in ("", "全部题型") else self.type_var.get()
        diff = "" if self.diff_var.get() in ("", "全部难度") else self.diff_var.get()
        mastery = "" if self.mastery_var.get() in ("", "全部掌握度") else self.mastery_var.get()
        kind = "" if self.kind_var.get() in ("", "全部类型") else self.kind_var.get()
        source = "" if self.source_var.get() in ("", "全部来源") else self.source_var.get()
        problems = self.store.list_problems(
            keyword=self.keyword_var.get().strip(),
            category=cat,
            ptype=ptype,
            difficulty=diff,
            mastery=mastery,
            kind=kind,
            source=source,
            starred=self.star_var.get(),
        )
        for p in problems:
            ctype = " / ".join(x for x in (p.category, p.ptype) if x) or "未分类"
            self.tree.insert(
                "", "end",
                values=(
                    "★" if p.starred else "",
                    strip_for_title(p.title or p.statement, 60),
                    ctype,
                    p.kind or "原题",
                    p.difficulty,
                    MASTERY_LABELS.get(p.mastery, p.mastery),
                    p.source or "",
                    (p.updated_at or "")[5:16],
                ),
            )
            self._row_ids.append(p.id)
        if selected and selected in self._row_ids:
            index = self._row_ids.index(selected)
            children = self.tree.get_children()
            if index < len(children):
                self.tree.selection_set(children[index])
        elif self.current is None and self._row_ids:
            # First visit: show the newest problem instead of a blank editor.
            first = self.tree.get_children()
            if first:
                self.tree.selection_set(first[0])
                self._on_select()
        self._update_stats()

    def _update_stats(self) -> None:
        counts = self.store.count_problems()
        stats = self.store.problem_stats()
        dist = "，".join(f"{d['difficulty']}{d['n']}" for d in stats["by_difficulty"]) or "暂无"
        self.stats_var.set(
            f"共 {counts['total']} 题 · 已掌握 {counts['mastered']} · 复习中 {counts['review']}"
        )

    def _on_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        try:
            index = self.tree.index(sel[0])
        except tk.TclError:
            return
        if index >= len(self._row_ids):
            return
        problem = self.store.get_problem(self._row_ids[index])
        if problem:
            self.load_problem(problem)

    def load_problem(self, problem: Problem) -> None:
        self._loading = True
        self.current = problem
        self.title_var.set(problem.title)
        self.cat_edit.set(problem.category)
        self.type_edit.set(problem.ptype)
        self.diff_edit.set(problem.difficulty if problem.difficulty in DIFFICULTIES else "进阶")
        self.mastery_edit.set(problem.mastery if problem.mastery in MASTERIES else "未掌握")
        self.kind_edit.set(problem.kind if problem.kind in KINDS else "原题")
        self.method_var.set(problem.method)
        self.tags_var.set("、".join(problem.tags))
        for key, text in self._texts.items():
            text.delete("1.0", "end")
            text.insert("1.0", getattr(problem, key) or "")
        source = self.store.problem_source(problem)
        parts = [f"#{problem.id}", problem.kind or "原题",
                 f"来源：{source.get('source') or '—'}"]
        if source.get("session_title"):
            parts.append(f"对话《{source['session_title']}》")
        if source.get("origin"):
            parts.append(source["origin"])
        children = self.store.list_problems(parent_id=problem.id, limit=50)
        if children:
            parts.append(f"含 {len(children)} 道变式/练习")
        parts.append(f"更新于 {problem.updated_at}")
        summary = "题目详情 · " + " · ".join(parts)
        self.source_var_label.set(summary)
        try:
            self.editor.configure(text=summary)
        except tk.TclError:
            pass
        self._update_type_values()
        self._render_preview()
        self._loading = False

    def _render_preview(self) -> None:
        if not hasattr(self, "preview"):
            return
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        problem = self.current
        if problem is None:
            self.preview.insert("end", "选中一道题后，这里会渲染题面、答案与解答（公式自动排版）。",
                                ("muted",))
            self.preview.configure(state="disabled")
            return
        chunks: list[str] = []
        if problem.statement:
            chunks.append(f"### 题目\n{problem.statement}\n")
        if problem.answer:
            chunks.append(f"### 答案\n{problem.answer}\n")
        if problem.solution:
            chunks.append(f"### 解答\n{problem.solution}\n")
        if problem.note:
            chunks.append(f"### 笔记\n{problem.note}\n")
        text = "\n".join(chunks) or "（这道题还没有内容）"
        insert_spans(self.preview, markdown_to_spans(text))
        self.preview.configure(state="disabled")

    def _on_tab_changed(self) -> None:
        try:
            selected = self.tabs.index(self.tabs.select())
        except tk.TclError:
            return
        if selected == len(self._field_specs):  # the preview tab
            self._render_preview()

    # ------------------------------------------------------------- editing
    def _collect(self) -> dict:
        tags = [t.strip() for t in self.tags_var.get().replace("，", "、").replace(",", "、").split("、") if t.strip()]
        return {
            "title": self.title_var.get().strip() or "未命名题目",
            "category": self.cat_edit.get().strip(),
            "ptype": self.type_edit.get().strip(),
            "difficulty": self.diff_edit.get(),
            "mastery": self.mastery_edit.get(),
            "kind": self.kind_edit.get() if self.kind_edit.get() in KINDS else "原题",
            "method": self.method_var.get().strip(),
            "tags": tags,
            "statement": self._texts["statement"].get("1.0", "end").strip(),
            "answer": self._texts["answer"].get("1.0", "end").strip(),
            "solution": self._texts["solution"].get("1.0", "end").strip(),
            "note": self._texts["note"].get("1.0", "end").strip(),
        }

    def save(self) -> None:
        if self._loading:
            return
        if not self.current:
            self.new_problem(save=True)
            return
        data = self._collect()
        if data["category"] and data["ptype"]:
            self.store.add_type(data["category"], data["ptype"])
        self.store.update_problem(self.current.id, **data)
        refreshed = self.store.get_problem(self.current.id)
        if refreshed is not None:
            self.current = refreshed
        toast(self.winfo_toplevel(), "已保存")
        self.refresh()
        self.refresh_types()
        self._render_preview()

    def new_problem(self, save: bool = False) -> None:
        data = self._collect() if save else {}
        pid = self.store.add_problem(
            title=data.get("title") or "新题目",
            statement=data.get("statement", ""),
            answer=data.get("answer", ""),
            solution=data.get("solution", ""),
            category=data.get("category", ""),
            ptype=data.get("ptype", ""),
            difficulty=data.get("difficulty", "进阶"),
            mastery=data.get("mastery", "未掌握"),
            kind=data.get("kind", "原题"),
            method=data.get("method", ""),
            tags=data.get("tags", []),
            note=data.get("note", ""),
            source="手动",
            origin="题库新建",
        )
        problem = self.store.get_problem(pid)
        if problem:
            self.load_problem(problem)
        self.refresh()
        if not save:
            self._texts["statement"].focus_set()

    def delete(self) -> None:
        if not self.current:
            return
        children = self.store.list_problems(parent_id=self.current.id, limit=100)
        extra = f"\n它下面还有 {len(children)} 道变式/练习（会一并删除）。" if children else ""
        if not messagebox.askyesno("删除题目", f"删除「{self.current.title}」？此操作不可撤销。{extra}"):
            return
        for child in children:
            self.store.delete_problem(child.id)
        self.store.delete_problem(self.current.id)
        self.current = None
        for text in self._texts.values():
            text.delete("1.0", "end")
        self.title_var.set("")
        self._render_preview()
        self.refresh()
        toast(self.winfo_toplevel(), "已删除")

    def toggle_star(self) -> None:
        if not self.current:
            return
        new = 0 if self.current.starred else 1
        self.store.update_problem(self.current.id, starred=new)
        self.current.starred = new
        self.refresh()

    def focus_statement(self) -> None:
        if self.current:
            self._texts["statement"].focus_set()
            self.tabs.select(0)

    def copy_latex(self) -> None:
        if not self.current:
            toast(self.winfo_toplevel(), "请先选择一道题")
            return
        p = self.current
        text = "\n\n".join(
            x for x in (
                f"# {p.title}",
                p.statement,
                ("答案：\n" + p.answer) if p.answer else "",
                p.solution,
            ) if x
        )
        self.clipboard_clear()
        self.clipboard_append(text)
        toast(self.winfo_toplevel(), "已复制题目与解答（LaTeX 原样）")

    # --------------------------------------------------- source / variants
    def open_source(self) -> None:
        if not self.current:
            return
        info = self.store.problem_source(self.current)
        session_id = info.get("session_id")
        if not session_id:
            toast(
                self.winfo_toplevel(),
                f"这道题不是从对话录入的（来源：{info.get('origin') or info.get('source') or '手动'}）",
            )
            return
        if not self.on_open_session:
            toast(self.winfo_toplevel(), "无法打开原对话（窗口未初始化）")
            return
        self.on_open_session(int(session_id))

    def make_variant(self) -> None:
        if not self.current:
            toast(self.winfo_toplevel(), "请先选择原题")
            return
        base = self.current
        pid = self.store.add_problem(
            title=(base.title + " · 变式")[:40],
            statement="",
            category=base.category,
            ptype=base.ptype,
            difficulty=base.difficulty,
            kind="变式",
            parent_id=base.id,
            source="手动",
            origin=f"由 #{base.id} 创建",
        )
        problem = self.store.get_problem(pid)
        if problem:
            self.load_problem(problem)
        self.refresh()
        self.tabs.select(0)
        self._texts["statement"].focus_set()
        toast(self.winfo_toplevel(), "已新建变式题：请把题面粘贴进来并保存")

    # --------------------------------------------------------- taxonomy ops
    def add_category(self) -> None:
        name = simpledialog.askstring("新增分类", "分类名（如：数学分析、高等代数）：", parent=self)
        if not name:
            return
        name = name.strip()
        self.store.add_type(name, "待补充题型")
        self.cat_edit.set(name)
        self.refresh_types()

    def add_type(self) -> None:
        cat = self.cat_edit.get().strip()
        if not cat:
            messagebox.showinfo("先选分类", "请先填写或选择一级分类。")
            return
        name = simpledialog.askstring("新增题型", f"「{cat}」下的新题型名：", parent=self)
        if not name:
            return
        self.store.add_type(cat, name.strip())
        self.type_edit.set(name.strip())
        self.refresh_types()

    # -------------------------------------------------------------- actions
    def ask_explain(self) -> None:
        if not self.current or not self.ask_tutor:
            toast(self.winfo_toplevel(), "请先选择一道题")
            return
        statement = self.current.statement or self.current.title
        self.ask_tutor(statement, "solve")

    def ask_quiz(self) -> None:
        if not self.current or not self.ask_tutor:
            toast(self.winfo_toplevel(), "请先选择一道题")
            return
        statement = self.current.statement or self.current.title
        self.ask_tutor(statement + "\n\n（请围绕上面这道题出举一反三的练习题，先不给答案。）", "quiz")

    # ------------------------------------------------------------ AI helper
    def _ai_ready(self) -> bool:
        if self.current is None:
            toast(self.winfo_toplevel(), "请先选择一道题")
            return False
        if self._ai_busy:
            toast(self.winfo_toplevel(), "AI 正在回答上一个问题…")
            return False
        settings = self.settings_provider()
        if not settings.api_key:
            messagebox.showinfo("需要 API Key", "请先在设置里配置 DeepSeek API Key。")
            return False
        return True

    def ai_ask(self) -> None:
        if not self._ai_ready():
            return
        question = self.ai_input.get("1.0", "end").strip()
        if not question:
            return
        self.ai_input.delete("1.0", "end")
        self._ask_ai(question)

    def ai_classify(self) -> None:
        if not self._ai_ready():
            return
        self._ask_ai(
            "请只输出 JSON：为当前题目给出 title / category / ptype / difficulty / "
            "method / tags / note 字段（category、ptype 优先从题库已有分类题型里选）。",
            mode="classify",
        )

    def ai_fix_statement(self) -> None:
        if not self._ai_ready():
            return
        statement = self._texts["statement"].get("1.0", "end").strip() or self.current.title
        self._ask_ai(prompts.statement_fix_prompt(statement), mode="statement")

    def ai_solve(self) -> None:
        if not self._ai_ready():
            return
        problem = self.current
        statement = (problem.statement or problem.title or "").strip()
        self._ask_ai(prompts.bank_solution_prompt(statement, problem.answer), mode="solution")

    def _ask_ai(self, question: str, *, mode: str = "chat") -> None:
        problem = self.current
        settings = self.settings_provider()
        system = prompts.bank_system_prompt(problem)
        if mode == "classify":
            taxonomy = self.store.list_types()
            system = "你只输出 JSON，不要输出其它内容。"
            question = prompts.classify_prompt(problem.statement or problem.title, taxonomy)
        self._ai_busy = True
        self.ai_status.set("AI 正在思考…")
        self._append_ai("", f"（正在处理：{question[:40]}…）", None)

        def work() -> None:
            try:
                raw, _usage = complete(
                    api_key=settings.api_key,
                    base_url=settings.base_url,
                    model=settings.model,
                    messages=[
                        {"role": "system", "content": system},
                        {"role": "user", "content": question},
                    ],
                    temperature=0.2,
                    max_tokens=4096,
                    timeout=max(120.0, settings.timeout),
                    stream=False,
                    retries=1,
                )
                self.after(0, lambda: self._finish_ai(question, raw, mode))
            except ApiError as exc:
                self.after(0, lambda: self._finish_ai(question, f"（请求失败：{exc}）", None))
            except Exception as exc:  # noqa: BLE001
                self.after(0, lambda: self._finish_ai(question, f"（请求失败：{exc}）", None))

        threading.Thread(target=work, name="bank-ai", daemon=True).start()

    def _append_ai(self, question: str, answer: str, mode: str | None) -> None:
        self.ai_output.configure(state="normal")
        if question:
            self.ai_output.insert("end", "\n你：" + question + "\n", ("ai_q",))
        insert_spans(self.ai_output, markdown_to_spans(answer))
        self.ai_output.insert("end", "\n")
        self.ai_output.configure(state="disabled")
        self.ai_output.see("end")

    def _finish_ai(self, question: str, answer: str, mode: str | None) -> None:
        self._ai_busy = False
        self.ai_status.set("就绪")
        text = answer
        if mode == "classify":
            data = parse_json_object(answer)
            applied = self._apply_classification(data) if data else 0
            if data:
                text = "已按 AI 结果更新元数据：" + "、".join(
                    k for k in ("title", "category", "ptype", "difficulty", "method", "note")
                    if data.get(k)
                ) + f"（{applied} 项）"
            else:
                text = "AI 返回无法解析为 JSON：\n" + answer
        elif mode == "statement":
            statement = statement_from(answer)
            if not statement:
                statement = answer.strip().splitlines()[0] if answer.strip() else ""
            if statement and messagebox.askyesno(
                "写回题面", f"把题面替换为：\n\n{statement[:300]}\n\n继续？", parent=self
            ):
                self._texts["statement"].delete("1.0", "end")
                self._texts["statement"].insert("1.0", statement)
                self.save()
                text = "已写回题面：" + statement[:200]
        elif mode == "solution":
            if messagebox.askyesno("写回解答", "把这段解答写入这道题的「解答」字段？", parent=self):
                self._texts["solution"].delete("1.0", "end")
                self._texts["solution"].insert("1.0", answer)
                self.save()
                text = "已写入解答（" + str(len(answer)) + " 字）"
        self._append_ai(question, text, None)

    def _apply_classification(self, data: dict) -> int:
        if not self.current or not isinstance(data, dict):
            return 0
        allowed = ("title", "category", "ptype", "difficulty", "method", "note")
        fields = {
            key: data[key].strip()
            for key in allowed
            if isinstance(data.get(key), str) and data[key].strip()
        }
        if isinstance(data.get("tags"), list):
            fields["tags"] = [str(tag)[:20] for tag in data["tags"]][:8]
        if fields.get("difficulty") not in DIFFICULTIES:
            fields.pop("difficulty", None)
        category, ptype = fields.get("category", ""), fields.get("ptype", "")
        if category and ptype:
            self.store.add_type(category, ptype)
        self.store.update_problem(self.current.id, **fields)
        refreshed = self.store.get_problem(self.current.id)
        if refreshed is not None:
            self.load_problem(refreshed)
        self.refresh()
        self.refresh_types()
        return len(fields)

    # ------------------------------------------------------------ duplicate
    def merge_duplicates(self) -> None:
        if not messagebox.askyesno(
            "合并重复题目",
            "按题面指纹合并重复题目：保留内容最全的一条，其余删除（其变式/练习会挂到保留项下）。\n\n继续？",
            parent=self,
        ):
            return
        try:
            removed = self.store.merge_duplicate_problems()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("合并失败", str(exc), parent=self)
            return
        toast(
            self.winfo_toplevel(),
            f"已合并 {removed} 条重复题目" if removed else "没有发现重复题目",
        )
        self.refresh()
        self.refresh_types()

    # --------------------------------------------------------------- import
    def open_import(self) -> None:
        ImportProblemsDialog(
            self,
            store=self.store,
            settings_provider=self.settings_provider,
            on_done=self._after_import,
        )

    def _after_import(self) -> None:
        self.refresh()
        self.refresh_types()

    # --------------------------------------------------------------- export
    def export(self, kind: str) -> None:
        if kind == "json":
            path = filedialog.asksaveasfilename(
                title="导出题库 JSON", defaultextension=".json",
                filetypes=[("JSON", "*.json")], parent=self,
            )
            if not path:
                return
            Path(path).write_text(self.store.export_problems_json(), encoding="utf-8")
        else:
            path = filedialog.asksaveasfilename(
                title="导出题库 Markdown", defaultextension=".md",
                filetypes=[("Markdown", "*.md")], parent=self,
            )
            if not path:
                return
            Path(path).write_text(self.store.export_problems_markdown(), encoding="utf-8")
        toast(self.winfo_toplevel(), f"已导出：{Path(path).name}")


class ImportProblemsDialog(tk.Toplevel):
    """Paste problems (same format as the chat input) or load a text file."""

    def __init__(
        self,
        master: ProblemsPanel,
        *,
        store: Store,
        settings_provider: Callable[[], Settings],
        on_done: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master)
        self.store = store
        self.settings_provider = settings_provider
        self.on_done = on_done
        self.title("导入题目")
        self.geometry("760x560")
        self.configure(bg=CARD)
        self.transient(master.winfo_toplevel())
        self._build()
        self.grab_set()

    def _build(self) -> None:
        head = ttk.Frame(self, style="Card.TFrame", padding=(12, 10))
        head.pack(fill="x")
        ttk.Label(head, text="导入题目", style="H2.TLabel").pack(side="left")
        ttk.Label(
            head,
            text="每题之间用一行 --- 分隔（也可用 ## 标题分隔）；格式与对话输入一致，公式用 $...$。",
            style="CardMuted.TLabel",
        ).pack(side="left", padx=10)

        self.text = tk.Text(self, wrap="word", relief="flat", bg="white", padx=12, pady=10,
                            font=(CJK_FONT, 10))
        self.text.pack(fill="both", expand=True, padx=12)
        self.text.insert(
            "1.0",
            "求 $\\lim_{x\\to 0}\\frac{\\sin x}{x}$ 的值。\n\n---\n\n"
            "证明 $\\sqrt{2}$ 是无理数。\n答案：\n反证法。\n",
        )

        self.status = tk.StringVar(value="")
        ttk.Label(self, textvariable=self.status, style="CardMuted.TLabel").pack(
            anchor="w", padx=14, pady=(6, 0)
        )

        row = ttk.Frame(self, style="Card.TFrame", padding=12)
        row.pack(fill="x")
        ttk.Button(row, text="选择文件…", command=self._pick_file).pack(side="left")
        ttk.Button(row, text="AI 智能拆分", command=self._split_ai).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(row, text="导入", style="Primary.TButton",
                   command=self._import).pack(side="right", padx=(0, 8))

    def _pick_file(self) -> None:
        path = filedialog.askopenfilename(
            title="选择题目文件",
            filetypes=[("文本 / Markdown", "*.txt;*.md;*.markdown"), ("所有文件", "*.*")],
            parent=self,
        )
        if not path:
            return
        try:
            content = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            messagebox.showerror("读取失败", str(exc), parent=self)
            return
        self.text.delete("1.0", "end")
        self.text.insert("1.0", content)
        self.status.set(f"已载入：{Path(path).name}")

    def _split_ai(self) -> None:
        settings = self.settings_provider()
        if not settings.api_key:
            messagebox.showinfo("需要 API Key", "先到设置里配置 DeepSeek API Key。", parent=self)
            return
        raw = self.text.get("1.0", "end").strip()
        if not raw:
            return
        self.status.set("AI 正在拆分题目…")

        def work() -> None:
            try:
                answer, _usage = complete(
                    api_key=settings.api_key,
                    base_url=settings.base_url,
                    model=settings.model,
                    messages=[
                        {"role": "system", "content": "你只输出 JSON 数组，不要输出其它内容。"},
                        {"role": "user", "content": prompts.split_problems_prompt(raw)},
                    ],
                    temperature=0.1,
                    max_tokens=4000,
                    timeout=120,
                    stream=False,
                    retries=1,
                )
                items = parse_json_array(answer)
                self.after(0, lambda: self._apply_split(items))
            except Exception as exc:  # noqa: BLE001
                self.after(0, lambda: self.status.set(f"AI 拆分失败：{exc}"))

        threading.Thread(target=work, name="bank-split", daemon=True).start()

    def _apply_split(self, items: list) -> None:
        blocks: list[str] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            statement = str(item.get("statement") or "").strip()
            if not statement:
                continue
            title = str(item.get("title") or "").strip()
            answer = str(item.get("answer") or "").strip()
            block = (f"标题：{title}\n" if title else "") + statement
            if answer:
                block += f"\n答案：\n{answer}"
            blocks.append(block)
        if not blocks:
            self.status.set("AI 没有返回可用的题目")
            return
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "\n\n---\n\n".join(blocks))
        self.status.set(f"AI 已拆分为 {len(blocks)} 道题，确认后点「导入」")

    def _import(self) -> None:
        raw = self.text.get("1.0", "end").strip()
        blocks = split_problem_blocks(raw)
        if not blocks:
            self.status.set("没有可导入的题目")
            return
        try:
            added, existing = self.store.import_blocks(blocks, origin="导入")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("导入失败", str(exc), parent=self)
            return
        self.status.set(f"导入完成：新增 {added}，已存在 {existing}")
        if self.on_done:
            self.on_done()
        toast(self.winfo_toplevel(), f"导入完成：新增 {added} 道（已存在 {existing} 道）")
        self.destroy()
