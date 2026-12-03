"""Problem bank tab: 题库 with taxonomy, mastery tracking and exports."""

from __future__ import annotations

import json
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Callable

from .config import Settings
from .storage import DIFFICULTIES, MASTERIES, MASTERY_LABELS, Problem, Store
from .ui import CARD, CJK_FONT, MUTED, PRIMARY, toast


class ProblemsPanel(ttk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        store: Store,
        settings_provider: Callable[[], Settings],
        ask_tutor: Callable[[str, str], None] | None = None,
    ) -> None:
        super().__init__(master, style="Card.TFrame", padding=12)
        self.store = store
        self.settings_provider = settings_provider
        self.ask_tutor = ask_tutor
        self.current: Problem | None = None
        self._row_ids: list[int] = []
        self._loading = False
        self._build()
        self.refresh_types()
        self.refresh()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        header = ttk.Frame(self, style="Card.TFrame")
        header.pack(fill="x")
        ttk.Label(header, text="我的题库", style="Title.TLabel").pack(side="left")
        self.stats_var = tk.StringVar()
        ttk.Label(header, textvariable=self.stats_var, style="CardMuted.TLabel").pack(side="left", padx=12, pady=(6, 0))
        ttk.Button(header, text="导出 JSON", command=lambda: self.export("json")).pack(side="right")
        ttk.Button(header, text="导出 Markdown", command=lambda: self.export("md")).pack(side="right", padx=(0, 6))

        split = ttk.Panedwindow(self, orient="vertical")
        split.pack(fill="both", expand=True, pady=(6, 0))

        top = ttk.Frame(split, style="Card.TFrame")
        split.add(top, weight=2)

        # -------- filters -------------------------------------------------
        filt = ttk.Frame(top, style="Card.TFrame")
        filt.pack(fill="x", pady=(0, 4))
        self.keyword_var = tk.StringVar()
        entry = ttk.Entry(filt, textvariable=self.keyword_var, width=24)
        entry.pack(side="left")
        entry.bind("<Return>", lambda _e: self.refresh())
        ttk.Button(filt, text="搜索", command=self.refresh).pack(side="left", padx=(4, 10))

        self.cat_var = tk.StringVar(value="全部分类")
        self.cat_box = ttk.Combobox(filt, textvariable=self.cat_var, state="readonly", width=13)
        self.cat_box.pack(side="left")
        self.cat_box.bind("<<ComboboxSelected>>", lambda _e: self._on_cat_change())

        self.type_var = tk.StringVar(value="全部题型")
        self.type_box = ttk.Combobox(filt, textvariable=self.type_var, state="readonly", width=16)
        self.type_box.pack(side="left", padx=(4, 0))

        self.diff_var = tk.StringVar(value="全部难度")
        ttk.Combobox(filt, textvariable=self.diff_var, state="readonly", width=9,
                     values=["全部难度", *DIFFICULTIES]).pack(side="left", padx=(4, 0))
        self.mastery_var = tk.StringVar(value="全部掌握度")
        ttk.Combobox(filt, textvariable=self.mastery_var, state="readonly", width=11,
                     values=["全部掌握度", *MASTERIES]).pack(side="left", padx=(4, 0))
        self.star_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(filt, text="只看收藏", variable=self.star_var,
                        command=self.refresh).pack(side="left", padx=(8, 0))
        ttk.Button(filt, text="重置", command=self._reset_filters).pack(side="left", padx=(8, 0))

        # -------- problem table ------------------------------------------
        table = ttk.Frame(top, style="Card.TFrame")
        table.pack(fill="both", expand=True)
        columns = ("star", "title", "ctype", "diff", "mastery", "updated")
        self.tree = ttk.Treeview(table, columns=columns, show="headings", selectmode="browse", height=5)
        for key, label, width, anchor in (
            ("star", "★", 32, "center"),
            ("title", "题目", 430, "w"),
            ("ctype", "分类 / 题型", 210, "w"),
            ("diff", "难度", 70, "center"),
            ("mastery", "掌握度", 90, "center"),
            ("updated", "更新", 130, "center"),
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
        editor = ttk.LabelFrame(split, text="题目详情", padding=8)
        split.add(editor, weight=3)
        editor.columnconfigure(1, weight=1)
        editor.columnconfigure(3, weight=1)

        self.title_var = tk.StringVar()
        ttk.Label(editor, text="标题").grid(row=0, column=0, sticky="w")
        ttk.Entry(editor, textvariable=self.title_var).grid(row=0, column=1, columnspan=3, sticky="we", padx=(6, 0))
        ttk.Button(editor, text="收藏", style="Chip.TButton", command=self.toggle_star).grid(row=0, column=4, padx=(6, 0))

        self.cat_edit = tk.StringVar()
        ttk.Label(editor, text="分类").grid(row=1, column=0, sticky="w", pady=(6, 0))
        self.cat_edit_box = ttk.Combobox(editor, textvariable=self.cat_edit, width=18)
        self.cat_edit_box.grid(row=1, column=1, sticky="we", padx=(6, 0), pady=(6, 0))
        ttk.Button(editor, text="＋", width=3, command=self.add_category).grid(row=1, column=2, padx=(2, 6), pady=(6, 0))

        self.type_edit = tk.StringVar()
        ttk.Label(editor, text="题型").grid(row=1, column=3, sticky="w", pady=(6, 0))
        self.type_edit_box = ttk.Combobox(editor, textvariable=self.type_edit, width=18)
        self.type_edit_box.grid(row=1, column=4, sticky="we", padx=(6, 0), pady=(6, 0))
        ttk.Button(editor, text="＋", width=3, command=self.add_type).grid(row=1, column=5, padx=(2, 0), pady=(6, 0))

        self.diff_edit = tk.StringVar(value="进阶")
        ttk.Label(editor, text="难度").grid(row=2, column=0, sticky="w", pady=(6, 0))
        ttk.Combobox(editor, textvariable=self.diff_edit, state="readonly", width=10,
                     values=list(DIFFICULTIES)).grid(row=2, column=1, sticky="we", padx=(6, 0), pady=(6, 0))
        self.mastery_edit = tk.StringVar(value="未掌握")
        ttk.Label(editor, text="掌握度").grid(row=2, column=3, sticky="w", pady=(6, 0))
        ttk.Combobox(editor, textvariable=self.mastery_edit, state="readonly", width=12,
                     values=list(MASTERIES)).grid(row=2, column=4, sticky="we", padx=(6, 0), pady=(6, 0))

        self.method_var = tk.StringVar()
        ttk.Label(editor, text="核心方法").grid(row=3, column=0, sticky="w", pady=(6, 0))
        ttk.Entry(editor, textvariable=self.method_var).grid(row=3, column=1, columnspan=3, sticky="we", padx=(6, 0), pady=(6, 0))
        self.tags_var = tk.StringVar()
        ttk.Label(editor, text="标签").grid(row=3, column=4, sticky="w", pady=(6, 0))
        ttk.Entry(editor, textvariable=self.tags_var).grid(row=3, column=5, sticky="we", padx=(6, 0), pady=(6, 0))

        self._field_specs = [
            ("题目", "statement", 4),
            ("答案", "answer", 3),
            ("解答", "solution", 6),
            ("笔记 / 错因", "note", 3),
        ]
        self._texts: dict[str, tk.Text] = {}
        tab = ttk.Notebook(editor)
        tab.grid(row=4, column=0, columnspan=6, sticky="nsew", pady=(8, 0))
        editor.rowconfigure(4, weight=1)
        for label, key, height in self._field_specs:
            frame = ttk.Frame(tab, style="Card.TFrame", padding=4)
            tab.add(frame, text=label)
            text = tk.Text(frame, height=height, wrap="word", relief="flat", bg="#fbfcfe",
                           font=(CJK_FONT, 10), padx=8, pady=6, undo=True)
            text.pack(fill="both", expand=True)
            self._texts[key] = text

        actions = ttk.Frame(editor, style="Card.TFrame")
        actions.grid(row=5, column=0, columnspan=6, sticky="we", pady=(8, 0))
        ttk.Button(actions, text="保存修改", style="Primary.TButton", command=self.save).pack(side="left")
        ttk.Button(actions, text="新建题目", command=self.new_problem).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="删除", command=self.delete).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="复制 LaTeX", command=self.copy_latex).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="让助手讲解这道题", command=self.ask_explain).pack(side="left", padx=(8, 0))
        ttk.Button(actions, text="出同型题", command=self.ask_quiz).pack(side="left", padx=(8, 0))
        self.editor_hint = ttk.Label(actions, text="", style="CardMuted.TLabel")
        self.editor_hint.pack(side="right")

    # --------------------------------------------------------------- filters
    def _reset_filters(self) -> None:
        self.keyword_var.set("")
        self.cat_var.set("全部分类")
        self.type_var.set("全部题型")
        self.diff_var.set("全部难度")
        self.mastery_var.set("全部掌握度")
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
        problems = self.store.list_problems(
            keyword=self.keyword_var.get().strip(),
            category=cat,
            ptype=ptype,
            difficulty=diff,
            mastery=mastery,
            starred=self.star_var.get(),
        )
        for p in problems:
            ctype = " / ".join(x for x in (p.category, p.ptype) if x) or "未分类"
            self.tree.insert(
                "", "end",
                values=(
                    "★" if p.starred else "",
                    p.title,
                    ctype,
                    p.difficulty,
                    MASTERY_LABELS.get(p.mastery, p.mastery),
                    (p.updated_at or "")[5:16],
                ),
            )
            self._row_ids.append(p.id)
        if selected and selected in self._row_ids:
            index = self._row_ids.index(selected)
            children = self.tree.get_children()
            if index < len(children):
                self.tree.selection_set(children[index])
        self._update_stats()

    def _update_stats(self) -> None:
        counts = self.store.count_problems()
        stats = self.store.problem_stats()
        dist = "，".join(f"{d['difficulty']}{d['n']}" for d in stats["by_difficulty"]) or "暂无"
        self.stats_var.set(
            f"共 {counts['total']} 题 · 已掌握 {counts['mastered']} · 复习中 {counts['review']} · 难度分布：{dist}"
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
        self.method_var.set(problem.method)
        self.tags_var.set("、".join(problem.tags))
        for key, text in self._texts.items():
            text.delete("1.0", "end")
            text.insert("1.0", getattr(problem, key) or "")
        self.editor_hint.configure(text=f"#{problem.id} · {problem.source} · 更新于 {problem.updated_at}")
        self._update_type_values()
        self._loading = False

    # ------------------------------------------------------------- editing
    def _collect(self) -> dict:
        tags = [t.strip() for t in self.tags_var.get().replace("，", "、").replace(",", "、").split("、") if t.strip()]
        return {
            "title": self.title_var.get().strip() or "未命名题目",
            "category": self.cat_edit.get().strip(),
            "ptype": self.type_edit.get().strip(),
            "difficulty": self.diff_edit.get(),
            "mastery": self.mastery_edit.get(),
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
        toast(self.winfo_toplevel(), "已保存")
        self.refresh()
        self.refresh_types()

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
            method=data.get("method", ""),
            tags=data.get("tags", []),
            note=data.get("note", ""),
            source="手动",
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
        if not messagebox.askyesno("删除题目", f"删除「{self.current.title}」？此操作不可撤销。"):
            return
        self.store.delete_problem(self.current.id)
        self.current = None
        for text in self._texts.values():
            text.delete("1.0", "end")
        self.title_var.set("")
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
            self.tree.focus_set()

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
