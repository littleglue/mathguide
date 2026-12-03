"""Library tab: import books, index them, inspect what was indexed."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from .config import Settings
from .indexing import IndexService
from .storage import Book, Store
from .ui import CARD, CJK_FONT, MUTED, PRIMARY, ScrollFrame, toast

try:  # optional drag & drop
    from tkinterdnd2 import DND_FILES

    HAS_DND = True
except Exception:  # noqa: BLE001
    DND_FILES = None
    HAS_DND = False

FILE_TYPES = [
    ("所有支持的图书", "*.pdf;*.epub;*.docx;*.txt;*.md;*.markdown"),
    ("PDF", "*.pdf"),
    ("EPUB", "*.epub"),
    ("Word 文档", "*.docx"),
    ("文本 / Markdown", "*.txt;*.md;*.markdown"),
    ("所有文件", "*.*"),
]


class LibraryPanel(ttk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        store: Store,
        settings_provider: Callable[[], Settings],
        on_library_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master, style="Card.TFrame", padding=12)
        self.store = store
        self.settings_provider = settings_provider
        self.on_library_changed = on_library_changed
        self.events: "queue.Queue[dict]" = queue.Queue()
        self.indexer = IndexService(store, settings_provider(), self.events.put)
        self._book_map: list[int] = []
        self._current: int | None = None
        self._build()
        self.refresh()
        self.after(200, self._poll)
        if HAS_DND:
            try:
                self.drop_target_register(DND_FILES)
                self.dnd_bind("<<Drop>>", self._on_drop)
            except Exception:  # noqa: BLE001
                pass

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        header = ttk.Frame(self, style="Card.TFrame")
        header.pack(fill="x")
        ttk.Label(header, text="本地资料库", style="Title.TLabel").pack(side="left")
        self.stats_var = tk.StringVar(value="")
        ttk.Label(header, textvariable=self.stats_var, style="CardMuted.TLabel").pack(side="left", padx=12, pady=(6, 0))

        buttons = ttk.Frame(self, style="Card.TFrame")
        buttons.pack(fill="x", pady=(8, 6))
        ttk.Button(buttons, text="＋ 导入图书…", style="Primary.TButton", command=self.add_files).pack(side="left")
        ttk.Button(buttons, text="重新索引", command=self.reindex_selected).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="打开原文件", command=self.open_selected).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="移出资料库", command=self.remove_selected).pack(side="left", padx=(8, 0))
        hint = "支持 PDF / EPUB / DOCX / TXT / Markdown；扫描版 PDF 需在设置里开启 OCR。"
        if HAS_DND:
            hint += " 可直接把文件拖进窗口。"
        ttk.Label(buttons, text=hint, style="CardMuted.TLabel").pack(side="right")

        columns = ("title", "fmt", "pages", "chunks", "chars", "ocr", "status")
        tree_wrap = ttk.Frame(self, style="Card.TFrame")
        tree_wrap.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(tree_wrap, columns=columns, show="headings", selectmode="browse", height=10)
        headings = {
            "title": ("书名 / 文档名", 320), "fmt": ("格式", 60), "pages": ("页/节", 70),
            "chunks": ("知识块", 70), "chars": ("字数", 80), "ocr": ("OCR页", 70),
            "status": ("状态", 110),
        }
        for key, (label, width) in headings.items():
            self.tree.heading(key, text=label)
            self.tree.column(key, width=width, anchor="w" if key == "title" else "center")
        self.tree.pack(side="left", fill="both", expand=True)
        ys = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        ys.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=ys.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        progress_row = ttk.Frame(self, style="Card.TFrame")
        progress_row.pack(fill="x", pady=(6, 4))
        self.progress = ttk.Progressbar(progress_row, mode="determinate", maximum=100)
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_var = tk.StringVar(value="就绪")
        ttk.Label(progress_row, textvariable=self.progress_var, style="CardMuted.TLabel", width=46).pack(side="left", padx=(8, 0))

        preview_wrap = ttk.LabelFrame(self, text="已索引内容预览（选中图书后显示前几个知识块）", padding=6)
        preview_wrap.pack(fill="both", expand=True, pady=(6, 0))
        self.preview = tk.Text(
            preview_wrap, height=9, wrap="word", relief="flat", bg="#fbfcfe",
            fg="#2b3242", font=(CJK_FONT, 10), padx=10, pady=8,
        )
        self.preview.pack(side="left", fill="both", expand=True)
        ps = ttk.Scrollbar(preview_wrap, orient="vertical", command=self.preview.yview)
        ps.pack(side="right", fill="y")
        self.preview.configure(yscrollcommand=ps.set, state="disabled")

    # -------------------------------------------------------------- actions
    def add_files(self) -> None:
        paths = filedialog.askopenfilenames(title="选择要导入的图书", filetypes=FILE_TYPES, parent=self)
        if paths:
            self.import_paths(paths)

    def import_paths(self, paths) -> None:
        queued = 0
        for raw in paths:
            path = Path(str(raw).strip().strip("{}"))
            if not path.is_file():
                continue
            if path.suffix.lower() not in (".pdf", ".epub", ".docx", ".txt", ".md", ".markdown"):
                toast(self.winfo_toplevel(), f"跳过不支持的格式：{path.name}")
                continue
            book_id = self.store.add_book(path.stem, str(path), path.suffix.lstrip(".").lower())
            self.store.update_book(book_id, status="排队中")
            self.indexer.enqueue(book_id, str(path))
            queued += 1
        if queued:
            self.progress_var.set(f"已加入 {queued} 本书，等待索引…")
            self.refresh()
            self.on_library_changed and self.on_library_changed()

    def _on_drop(self, event) -> None:  # noqa: ANN001
        try:
            paths = self.tk.splitlist(event.data)
        except Exception:  # noqa: BLE001
            paths = [event.data]
        self.import_paths(paths)

    def _selected_book(self) -> Book | None:
        sel = self.tree.selection()
        if not sel:
            return None
        try:
            index = self.tree.index(sel[0])
        except tk.TclError:
            return None
        if 0 <= index < len(self._book_map):
            return self.store.get_book(self._book_map[index])
        return None

    def reindex_selected(self) -> None:
        book = self._selected_book()
        if not book:
            toast(self.winfo_toplevel(), "请先选中一本书")
            return
        if not Path(book.path).is_file():
            messagebox.showerror("文件不存在", f"找不到原文件：\n{book.path}\n请重新导入。")
            return
        self.store.clear_chunks(book.id)
        self.store.update_book(book.id, status="排队中")
        self.indexer.enqueue(book.id, book.path)
        self.refresh()

    def open_selected(self) -> None:
        book = self._selected_book()
        if not book:
            return
        try:
            if sys.platform == "win32":
                os.startfile(book.path)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", book.path])
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", str(exc))

    def remove_selected(self) -> None:
        book = self._selected_book()
        if not book:
            return
        if not messagebox.askyesno("移出资料库", f"把《{book.title}》及其索引移出资料库？\n（不会删除原文件）"):
            return
        self.store.delete_book(book.id)
        self.refresh()
        self.on_library_changed and self.on_library_changed()

    def _on_select(self, _event=None) -> None:
        book = self._selected_book()
        if not book:
            return
        self._current = book.id
        self.preview.configure(state="normal")
        self.preview.delete("1.0", "end")
        rows = list(self.store.iter_chunks(book.id))
        if not rows:
            self.preview.insert("end", "（尚未索引，点击「重新索引」生成知识块）")
        else:
            for row in rows[:4]:
                head = f"#{row['ordinal'] + 1}"
                if row["page"]:
                    head += f" · 第{row['page']}页"
                if row["heading"]:
                    head += f" · {row['heading']}"
                self.preview.insert("end", head + "\n", ("head",))
                self.preview.insert("end", row["text"][:700] + "\n\n")
            self.preview.tag_configure("head", foreground=PRIMARY, font=(CJK_FONT, 9, "bold"))
        self.preview.configure(state="disabled")

    # ---------------------------------------------------------------- data
    def refresh(self) -> None:
        selected_id = None
        book = self._selected_book()
        if book:
            selected_id = book.id
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._book_map = []
        books = self.store.list_books(300)
        for book in books:
            chars = f"{book.chars / 10000:.1f}万" if book.chars >= 10000 else str(book.chars)
            status = book.status
            if book.status == "失败" and book.error:
                status = "失败（选中查看）"
            self.tree.insert(
                "", "end",
                values=(book.title, book.fmt.upper(), book.pages, book.chunks, chars,
                        book.ocr_pages or "", status),
            )
            self._book_map.append(book.id)
        stats = self.store.library_stats()
        listed_chunks = sum(b.chunks for b in books)
        listed_chars = sum(b.chars for b in books)
        self.stats_var.set(
            f"{stats['indexed']} 本已索引 · {listed_chunks} 个知识块 · 约 {listed_chars // 10000} 万字"
        )
        if selected_id and selected_id in self._book_map:
            index = self._book_map.index(selected_id)
            children = self.tree.get_children()
            if index < len(children):
                self.tree.selection_set(children[index])

    # -------------------------------------------------------------- events
    def _poll(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                kind = event.get("kind")
                book = self.store.get_book(event.get("book_id") or 0)
                title = book.title if book else "图书"
                if kind in ("start", "progress"):
                    self.progress["value"] = event.get("progress", 0) * 100
                    self.progress_var.set(event.get("message", "")[:52])
                elif kind == "done":
                    self.progress["value"] = 100
                    self.progress_var.set(event.get("message", "完成")[:52])
                    self.refresh()
                    self.on_library_changed and self.on_library_changed()
                elif kind == "error":
                    self.progress["value"] = 0
                    self.progress_var.set("索引失败")
                    self.refresh()
                    messagebox.showerror("索引失败", f"《{title}》\n\n{event.get('message')}", parent=self)
        except queue.Empty:
            pass
        self.after(250, self._poll)

    def shutdown(self) -> None:
        try:
            self.indexer.stop()
        except Exception:  # noqa: BLE001
            pass
