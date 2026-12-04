"""Settings tab: API, teaching style, retrieval, OCR, data maintenance."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

from . import DEFAULT_UPDATE_URL, __version__
from .api import get_balance, ping
from .config import (Settings, data_dir, db_path, mask_key, save_settings,
                     update_manifest_url)
from .storage import Store
from .ui import AUTO_FONT, BODY_FONT_CHOICES, ScrollFrame, toast


class SettingsPanel(ttk.Frame):
    def __init__(
        self,
        master: tk.Misc,
        *,
        store: Store,
        settings: Settings,
        on_saved: Callable[[], None] | None = None,
        on_check_update: Callable[[], None] | None = None,
        on_download_update: Callable[[], None] | None = None,
        on_show_notes: Callable[[], None] | None = None,
        on_open_release: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(master, style="Card.TFrame", padding=12)
        self.store = store
        self.settings_obj = settings
        self.on_saved = on_saved
        self.on_check_update = on_check_update
        self.on_download_update = on_download_update
        self.on_show_notes = on_show_notes
        self.on_open_release = on_open_release
        self._vars: dict[str, tk.Variable] = {}
        self._build()
        self.load()

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        head = ttk.Frame(self, style="Card.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text="设置", style="Title.TLabel").pack(side="left")
        ttk.Label(head, text=f"v{__version__}", style="CardMuted.TLabel").pack(side="left", padx=8, pady=(8, 0))
        self.balance_var = tk.StringVar(value="")
        ttk.Label(head, textvariable=self.balance_var, style="CardMuted.TLabel").pack(side="right", pady=(8, 0))

        # The save button lives in a fixed footer: it is always reachable, no
        # matter how long the settings page grows (v1.2.0).
        footer = ttk.Frame(self, style="Card.TFrame", padding=(0, 8, 0, 0))
        footer.pack(side="bottom", fill="x")
        ttk.Label(
            footer,
            text="字体、字号、行距等外观设置保存后立即生效；API Key 只保存在本机。",
            style="CardMuted.TLabel",
        ).pack(side="left")
        ttk.Button(footer, text="保存设置", style="Primary.TButton",
                   command=self.save).pack(side="right")

        body = ScrollFrame(self)
        body.pack(fill="both", expand=True, pady=(8, 0))
        content = body.inner

        # ---------------- API --------------------------------------------
        api = ttk.LabelFrame(content, text="模型接口（DeepSeek，OpenAI 兼容）", padding=10)
        api.pack(fill="x")
        api.columnconfigure(1, weight=1)
        self._entry(api, 0, "API Key", "api_key", show="•", width=52)
        self._entry(api, 1, "接口地址", "base_url", width=52)
        self._entry(api, 2, "文本模型", "model", width=24)
        self._entry(api, 3, "识图模型（带图片时使用）", "vision_model", width=24)
        ttk.Label(api, text="常用：deepseek-chat（文本）、deepseek-reasoner（推理更强）、"
                            "deepseek-flash（识图/OCR）。", style="CardMuted.TLabel").grid(
            row=4, column=1, sticky="w", padx=6
        )
        self._check(api, 5, "图片先做 OCR（识别出 LaTeX，再交给模型）", "image_ocr")
        row = ttk.Frame(api, style="Card.TFrame")
        row.grid(row=6, column=0, columnspan=3, sticky="we", pady=(6, 0))
        ttk.Button(row, text="测试连接", command=self.test_connection).pack(side="left")
        ttk.Button(row, text="查询余额", command=self.query_balance).pack(side="left", padx=(8, 0))
        self.api_status = tk.StringVar(value="未配置 API Key 时无法生成回答；Key 只保存在本机，不会内置到程序里。")
        ttk.Label(api, textvariable=self.api_status, style="CardMuted.TLabel", wraplength=760).grid(
            row=7, column=0, columnspan=3, sticky="w", pady=(6, 0)
        )

        cols = ttk.Frame(content, style="Card.TFrame")
        cols.pack(fill="both", expand=True, pady=(10, 0))
        cols.columnconfigure(0, weight=1, uniform="c")
        cols.columnconfigure(1, weight=1, uniform="c")

        # ---------------- teaching --------------------------------------
        teach = ttk.LabelFrame(cols, text="教学风格", padding=10)
        teach.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        teach.columnconfigure(1, weight=1)
        self._combo(teach, 0, "讲解难度", "difficulty", ["自动", "基础", "进阶", "竞赛", "考研"])
        self._spin(teach, 1, "温度（0~2，越大越发散）", "temperature", 0.0, 2.0, 0.1)
        self._spin(teach, 2, "单次最大 tokens", "max_tokens", 512, 32768, 512)
        self._spin(teach, 3, "请求超时（秒）", "timeout", 30, 900, 10)
        self._combo(teach, 4, "正文字体", "font_family", list(BODY_FONT_CHOICES))
        self._spin(teach, 5, "字号", "font_size", 9, 22, 1)
        self._spin(teach, 6, "行距（1.0~2.2）", "line_spacing", 1.0, 2.2, 0.1)
        self._check(teach, 7, "流式输出（边生成边显示）", "stream")
        self._check(teach, 8, "提问后自动把题目存入题库（并自动标注题型）", "auto_save_problems")
        self._check(teach, 9, "在回答下方显示引用来源", "show_source")
        ttk.Label(teach, text="「先思路后解答」由内置提示词保证：首次回答只给方法与引导。\n"
                             "默认字体为衬线体（宋体 / Noto Serif SC），公式用 Cambria Math 居中显示。",
                  style="CardMuted.TLabel", wraplength=330).grid(row=10, column=0, columnspan=2, sticky="w", pady=(6, 0))

        # ---------------- retrieval / OCR --------------------------------
        rag = ttk.LabelFrame(cols, text="资料库检索与扫描件 OCR", padding=10)
        rag.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        rag.columnconfigure(1, weight=1)
        self._check(rag, 0, "回答时检索本地资料库", "retrieve_enabled")
        self._spin(rag, 1, "引用片段数", "retrieve_top_k", 1, 20, 1)
        self._spin(rag, 2, "材料字符预算", "retrieve_max_chars", 500, 20000, 500)
        self._spin(rag, 3, "知识块大小（字）", "chunk_size", 300, 3000, 100)
        self._spin(rag, 4, "知识块重叠（字）", "chunk_overlap", 0, 800, 50)
        self._check(rag, 5, "扫描版 PDF 自动 OCR（调用同一接口，需 Key）", "ocr_scanned_pdf")
        self._spin(rag, 6, "OCR 渲染 DPI", "ocr_dpi", 100, 300, 10)
        self._spin(rag, 7, "OCR 最多页数（0=全部）", "ocr_max_pages", 0, 2000, 10)
        ttk.Button(rag, text="重建资料库索引", command=self.reindex_library).grid(
            row=8, column=0, columnspan=2, sticky="w", pady=(8, 0)
        )

        # ---------------- updates ---------------------------------------
        upd = ttk.LabelFrame(content, text="版本与更新", padding=10)
        upd.pack(fill="x", pady=(10, 0))
        upd.columnconfigure(1, weight=1)
        ttk.Label(upd, text=f"当前版本：v{__version__}", style="Card.TLabel").grid(
            row=0, column=0, columnspan=3, sticky="w"
        )
        self.update_status_var = tk.StringVar(value="尚未检查更新")
        ttk.Label(upd, textvariable=self.update_status_var, style="CardMuted.TLabel").grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(2, 6)
        )
        self._check(upd, 2, "启动时检查更新（每次启动都检查）", "auto_check_updates")
        ttk.Label(upd, text="更新清单地址").grid(row=3, column=0, sticky="w", pady=3)
        self._vars["update_url"] = tk.StringVar()
        ttk.Entry(upd, textvariable=self._vars["update_url"], width=60).grid(
            row=3, column=1, sticky="we", padx=6, pady=3
        )
        ttk.Label(
            upd,
            text=f"留空使用默认：{DEFAULT_UPDATE_URL}",
            style="CardMuted.TLabel", wraplength=820, justify="left",
        ).grid(row=4, column=1, sticky="w", padx=6)
        upd_row = ttk.Frame(upd, style="Card.TFrame")
        upd_row.grid(row=5, column=0, columnspan=3, sticky="we", pady=(8, 0))
        ttk.Button(upd_row, text="立即检查更新", command=lambda: self._fire(self.on_check_update)).pack(side="left")
        ttk.Button(upd_row, text="下载并更新", style="Primary.TButton",
                   command=lambda: self._fire(self.on_download_update)).pack(side="left", padx=(8, 0))
        ttk.Button(upd_row, text="查看更新日志", command=lambda: self._fire(self.on_show_notes)).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(upd_row, text="打开发布页", command=lambda: self._fire(self.on_open_release)).pack(
            side="left", padx=(8, 0)
        )
        ttk.Label(
            upd,
            text="更新只替换程序本体，题库/资料库/配置都在数据目录里，不会被覆盖。"
                 "发布新版后可用 tools/release.py 一键构建并上传。",
            style="CardMuted.TLabel", wraplength=820, justify="left",
        ).grid(row=6, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # ---------------- data ------------------------------------------
        data = ttk.LabelFrame(content, text="数据与维护", padding=10)
        data.pack(fill="x", pady=(10, 0))
        self.data_var = tk.StringVar()
        ttk.Label(data, textvariable=self.data_var, style="CardMuted.TLabel", wraplength=900, justify="left").pack(anchor="w")
        row2 = ttk.Frame(data, style="Card.TFrame")
        row2.pack(fill="x", pady=(8, 0))
        ttk.Button(row2, text="打开数据目录", command=self.open_data_dir).pack(side="left")
        ttk.Button(row2, text="备份数据库", command=self.backup_db).pack(side="left", padx=(8, 0))
        ttk.Button(row2, text="清空对话记录", command=self.clear_sessions).pack(side="left", padx=(8, 0))
        ttk.Button(row2, text="重建全部索引", command=self.reindex_library).pack(side="left", padx=(8, 0))
        self.stats_var = tk.StringVar()
        ttk.Label(data, textvariable=self.stats_var, style="CardMuted.TLabel").pack(anchor="w", pady=(8, 0))

    def _entry(self, parent: ttk.Frame, row: int, label: str, key: str, *, show: str = "", width: int = 30) -> None:
        var = tk.StringVar()
        self._vars[key] = var
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        ttk.Entry(parent, textvariable=var, show=show, width=width).grid(
            row=row, column=1, sticky="we", padx=6, pady=3
        )

    def _spin(self, parent: ttk.Frame, row: int, label: str, key: str, low: float, high: float, step: float) -> None:
        var = tk.StringVar()
        self._vars[key] = var
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        ttk.Spinbox(parent, from_=low, to=high, increment=step, textvariable=var, width=10).grid(
            row=row, column=1, sticky="w", padx=6, pady=3
        )

    def _combo(self, parent: ttk.Frame, row: int, label: str, key: str, values: list[str]) -> None:
        var = tk.StringVar()
        self._vars[key] = var
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        ttk.Combobox(parent, textvariable=var, values=values, state="readonly", width=12).grid(
            row=row, column=1, sticky="w", padx=6, pady=3
        )

    def _check(self, parent: ttk.Frame, row: int, label: str, key: str) -> None:
        var = tk.BooleanVar()
        self._vars[key] = var
        ttk.Checkbutton(parent, text=label, variable=var).grid(row=row, column=0, columnspan=2, sticky="w", pady=2)

    # ----------------------------------------------------------------- data
    def _fire(self, callback: Callable[[], None] | None) -> None:
        if callback is None:
            messagebox.showinfo("提示", "更新功能尚未初始化。", parent=self)
            return
        try:
            callback()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("操作失败", str(exc), parent=self)

    def set_update_status(self, text: str) -> None:
        try:
            self.update_status_var.set(text)
        except tk.TclError:
            pass

    def load(self) -> None:
        s = self.settings_obj
        mapping = {
            "api_key": s.api_key, "base_url": s.base_url, "model": s.model,
            "vision_model": s.vision_model, "image_ocr": s.image_ocr,
            "temperature": str(s.temperature), "max_tokens": str(s.max_tokens),
            "timeout": str(s.timeout), "font_size": str(s.font_size),
            "font_family": s.font_family or AUTO_FONT,
            "line_spacing": str(s.line_spacing),
            "difficulty": s.difficulty, "retrieve_top_k": str(s.retrieve_top_k),
            "retrieve_max_chars": str(s.retrieve_max_chars), "chunk_size": str(s.chunk_size),
            "chunk_overlap": str(s.chunk_overlap), "ocr_dpi": str(s.ocr_dpi),
            "ocr_max_pages": str(s.ocr_max_pages),
            "stream": s.stream, "auto_save_problems": s.auto_save_problems,
            "show_source": s.show_source, "retrieve_enabled": s.retrieve_enabled,
            "ocr_scanned_pdf": s.ocr_scanned_pdf,
            "auto_check_updates": s.auto_check_updates,
            "update_url": s.update_url or "",
            "skip_version": s.skip_version,
        }
        for key, value in mapping.items():
            var = self._vars.get(key)
            if var is None:
                continue
            if isinstance(var, tk.BooleanVar):
                var.set(bool(value))
            else:
                var.set(str(value))
        self.data_var.set(
            f"数据目录：{data_dir()}\n数据库：{db_path()}"
        )
        stats = self.store.stats()
        self.stats_var.set(
            f"统计：{stats['books']} 本书 / {stats['chunks']} 个知识块 · {stats['total']} 道题 "
            f"（已掌握 {stats['mastered']}）· {stats['sessions']} 个对话"
        )
        self.api_status.set(
            f"当前 Key：{mask_key(s.api_key)}" if s.api_key else
            "未配置 API Key。也可以设置环境变量 MATHGUIDE_API_KEY 或 DEEPSEEK_API_KEY。"
        )
        try:
            from .updater import load_state

            state = load_state()
            if state.checked_at:
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(state.checked_at))
                self.update_status_var.set(f"上次检查：{when}")
        except Exception:  # noqa: BLE001
            pass
        try:
            resolved = update_manifest_url(s)
            if "OWNER" in resolved:
                self.update_status_var.set("更新清单地址尚未配置（发布后填入仓库地址或使用默认）")
        except Exception:  # noqa: BLE001
            pass

    def collect(self) -> Settings:
        s = Settings()
        def value(key: str, default):
            var = self._vars.get(key)
            if var is None:
                return default
            try:
                if isinstance(var, tk.BooleanVar):
                    return bool(var.get())
                return var.get()
            except tk.TclError:
                return default
        s.api_key = str(value("api_key", "")).strip()
        s.base_url = str(value("base_url", s.base_url)).strip()
        s.model = str(value("model", s.model)).strip()
        s.vision_model = str(value("vision_model", s.vision_model)).strip()
        s.image_ocr = bool(value("image_ocr", s.image_ocr))
        for key in ("temperature", "max_tokens", "timeout", "font_size", "line_spacing",
                    "retrieve_top_k", "retrieve_max_chars", "chunk_size", "chunk_overlap",
                    "ocr_dpi", "ocr_max_pages"):
            try:
                setattr(s, key, type(getattr(s, key))(float(value(key, getattr(s, key)))))
            except (TypeError, ValueError):
                pass
        s.font_family = str(value("font_family", ""))
        if s.font_family == AUTO_FONT:
            s.font_family = ""
        s.math_family = ""
        s.difficulty = str(value("difficulty", s.difficulty))
        for key in ("stream", "auto_save_problems", "show_source", "retrieve_enabled", "ocr_scanned_pdf"):
            setattr(s, key, bool(value(key, getattr(s, key))))
        s.update_url = str(value("update_url", s.update_url)).strip()
        s.auto_check_updates = bool(value("auto_check_updates", s.auto_check_updates))
        s.skip_version = str(value("skip_version", s.skip_version)).strip()
        return s.validated()

    def save(self) -> None:
        new = self.collect()
        for key, val in self.settings_obj.to_dict().items():
            if key in ("window_geometry", "last_tab", "last_session_id", "chat_sash"):
                setattr(new, key, val)
        self.settings_obj = new
        save_settings(new)
        self.api_status.set(f"设置已保存。当前 Key：{mask_key(new.api_key)}")
        toast(self.winfo_toplevel(), "设置已保存")
        self.on_saved and self.on_saved()
        self.load()

    # --------------------------------------------------------------- actions
    def test_connection(self) -> None:
        s = self.collect()
        if not s.api_key:
            messagebox.showinfo("缺少 Key", "请先填写 API Key。")
            return
        self.api_status.set("正在测试连接…")

        def work() -> None:
            ok, message = ping(s.api_key, s.base_url, s.model, 60)
            self.after(0, lambda: self.api_status.set(("✓ " if ok else "✗ ") + message))

        threading.Thread(target=work, daemon=True).start()

    def query_balance(self) -> None:
        s = self.collect()
        if not s.api_key:
            messagebox.showinfo("缺少 Key", "请先填写 API Key。")
            return

        def work() -> None:
            ok, message = get_balance(s.api_key, s.base_url, 30)
            self.after(0, lambda: self.balance_var.set(("✓ " if ok else "✗ ") + message))

        threading.Thread(target=work, daemon=True).start()

    def open_data_dir(self) -> None:
        path = data_dir()
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", str(exc))

    def backup_db(self) -> None:
        target = Path(data_dir()) / f"backup_{time.strftime('%Y%m%d_%H%M%S')}.db"
        try:
            self.store.close()
            shutil.copy2(db_path(), target)
            messagebox.showinfo("备份完成", f"数据库已备份到：\n{target}")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("备份失败", str(exc))
        finally:
            self.load()

    def clear_sessions(self) -> None:
        if not messagebox.askyesno("清空对话", "删除所有历史对话与消息？题库与资料库不受影响。"):
            return
        for session in self.store.list_sessions(10000):
            self.store.delete_session(session.id)
        toast(self.winfo_toplevel(), "已清空对话记录")
        self.load()

    def reindex_library(self) -> None:
        books = self.store.list_books(1000)
        if not books:
            messagebox.showinfo("资料库为空", "还没有导入图书。请到「资料库」页导入。")
            return
        if not messagebox.askyesno(
            "重建索引", f"对全部 {len(books)} 本书重新解析并切块？\n扫描版 PDF 会再次调用 OCR，可能耗时较长。"
        ):
            return
        app = self.winfo_toplevel()
        if hasattr(app, "reindex_all"):
            app.reindex_all()
        else:
            messagebox.showinfo("提示", "请在「资料库」页逐本重新索引。")
