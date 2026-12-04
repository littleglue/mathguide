"""Main window: assembles the four panels and the onboarding flow."""

from __future__ import annotations

import logging
import queue
import re
import sys
import threading
import time
import tkinter as tk
import traceback
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable

from . import APP_SUBTITLE, APP_TITLE, HOMEPAGE_URL, __version__
from .api import ping
from .chat import TutorPanel
from .config import (Settings, data_dir, debug_log, load_settings, log_path, mask_key,
                     save_settings, update_manifest_url)
from .library import LibraryPanel
from .problems import ProblemsPanel
from .settings import SettingsPanel
from .storage import Store
from .ui import (BORDER, CARD, CJK_FONT, MUTED, PRIMARY, PRIMARY_DARK, center_window,
                 set_dpi_awareness, set_theme, toast)
from .updater import (UpdateController, UpdateError, UpdateInfo, apply_update,
                      cleanup_staging, is_frozen)

log = logging.getLogger("mathguide")


class OnboardingDialog(tk.Toplevel):
    """First-run API key setup."""

    def __init__(self, master: tk.Misc, settings: Settings, on_done: Callable[[Settings], None]) -> None:
        super().__init__(master)
        self.settings = settings
        self.on_done = on_done
        self.title("欢迎使用 AI 数学助手")
        self.configure(bg=CARD)
        self.resizable(False, False)
        self.transient(master)
        center_window(self, 660, 430)
        self.grab_set()

        head = tk.Frame(self, bg=PRIMARY, height=88)
        head.pack(fill="x")
        head.pack_propagate(False)
        tk.Label(head, text="AI 数学助手", bg=PRIMARY, fg="white",
                 font=(CJK_FONT, 19, "bold")).pack(anchor="w", padx=28, pady=(18, 0))
        tk.Label(head, text="先思路 · 后解答 · 有据可依", bg=PRIMARY, fg="#dfe9ff",
                 font=(CJK_FONT, 10)).pack(anchor="w", padx=28)

        body = ttk.Frame(self, style="Card.TFrame", padding=22)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="第一步：配置 DeepSeek API Key", style="H2.TLabel").pack(anchor="w")
        ttk.Label(
            body,
            text="助手通过 DeepSeek 官方接口生成讲解（OpenAI 兼容）。Key 只保存在本机配置中，不会内置进程序。\n"
                 "获取地址：platform.deepseek.com → API Keys",
            style="CardMuted.TLabel",
            wraplength=580,
            justify="left",
        ).pack(anchor="w", pady=(4, 12))

        self.key_var = tk.StringVar(value=settings.api_key)
        row = ttk.Frame(body, style="Card.TFrame")
        row.pack(fill="x")
        ttk.Label(row, text="API Key", style="Card.TLabel").pack(side="left")
        ttk.Entry(row, textvariable=self.key_var, show="•", width=46).pack(
            side="left", padx=(8, 0), fill="x", expand=True
        )
        self.status_var = tk.StringVar(value="")
        ttk.Label(body, textvariable=self.status_var, style="CardMuted.TLabel").pack(anchor="w", pady=(8, 0))

        row2 = ttk.Frame(body, style="Card.TFrame")
        row2.pack(fill="x", pady=(14, 0))
        ttk.Button(row2, text="测试连接", command=self._test).pack(side="left")
        ttk.Button(row2, text="稍后再说", command=self._skip).pack(side="left", padx=(8, 0))
        ttk.Button(row2, text="保存并开始", style="Primary.TButton", command=self._save).pack(side="right")

        ttk.Label(
            body,
            text="提示：导入图书（PDF / EPUB / DOCX / TXT）后，助手回答时会检索书中的定理与例题并标注出处。",
            style="CardMuted.TLabel", wraplength=580, justify="left",
        ).pack(anchor="w", pady=(18, 0))

    def _collect(self) -> str:
        return self.key_var.get().strip()

    def _test(self) -> None:
        key = self._collect()
        if not key:
            self.status_var.set("请先填写 API Key")
            return
        self.status_var.set("正在测试…")
        base, model = self.settings.base_url, self.settings.model

        def work() -> None:
            ok, message = ping(key, base, model, 60)
            self.after(0, lambda: self.status_var.set(("✓ " if ok else "✗ ") + message))

        threading.Thread(target=work, daemon=True).start()

    def _save(self) -> None:
        key = self._collect()
        self.settings.api_key = key
        try:
            save_settings(self.settings)
        except OSError:
            pass
        self.on_done(self.settings)
        self.destroy()

    def _skip(self) -> None:
        self.on_done(self.settings)
        self.destroy()


class App:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.settings = load_settings()
        self.store = Store()
        root.title(f"{APP_TITLE}  v{__version__}")
        self._first_run = not (data_dir() / "config.json").exists()
        self._just_updated = "--updated" in sys.argv[1:]
        self._auto_check_done = False
        set_theme(root)
        self.update_events: "queue.Queue[dict]" = queue.Queue()
        self.update_ctl = UpdateController(lambda event: self.update_events.put(event))
        self._build()
        self._apply_geometry()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = self._report_exception
        self._refresh_status()
        if self._first_run and not self.settings.api_key:
            root.after(250, self._show_onboarding)
        elif self.settings.api_key:
            root.after(800, self._check_api_async)
        if self._just_updated:
            root.after(600, lambda: toast(self.root, f"已更新到 v{__version__}，更新完成"))
        root.after(120, self._poll_update_events)
        root.after(1500, self._check_update_on_startup)

    # ------------------------------------------------------------------ UI
    def _build(self) -> None:
        header = tk.Frame(self.root, bg="white", height=58, highlightbackground=BORDER, highlightthickness=1)
        header.pack(fill="x")
        header.pack_propagate(False)
        left = tk.Frame(header, bg="white")
        left.pack(side="left", padx=18)
        tk.Label(left, text="∑", bg="white", fg=PRIMARY, font=(CJK_FONT, 20, "bold")).pack(side="left")
        tk.Label(left, text=f" {APP_TITLE}", bg="white", fg="#111827", font=(CJK_FONT, 13, "bold")).pack(side="left")
        tk.Label(left, text=f"  {APP_SUBTITLE}", bg="white", fg=MUTED, font=(CJK_FONT, 9)).pack(side="left", pady=(4, 0))
        self.status_label = tk.Label(header, text="", bg="white", fg=MUTED, font=(CJK_FONT, 9))
        self.status_label.pack(side="right", padx=18)

        self._build_update_banner()

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=12, pady=(10, 0))

        chat_frame = ttk.Frame(self.notebook, style="Card.TFrame", padding=10)
        self.tutor = TutorPanel(
            chat_frame,
            store=self.store,
            settings_provider=lambda: self.settings,
            on_problem_saved=self._problems_changed,
        )
        self.tutor.pack(fill="both", expand=True)
        self.notebook.add(chat_frame, text="  ✎ 做数学  ")

        lib_frame = ttk.Frame(self.notebook, style="Card.TFrame")
        self.library = LibraryPanel(
            lib_frame,
            store=self.store,
            settings_provider=lambda: self.settings,
            on_library_changed=self._refresh_status,
        )
        self.library.pack(fill="both", expand=True)
        self.notebook.add(lib_frame, text="  📚 资料库  ")

        prob_frame = ttk.Frame(self.notebook, style="Card.TFrame")
        self.problems = ProblemsPanel(
            prob_frame,
            store=self.store,
            settings_provider=lambda: self.settings,
            ask_tutor=self.ask_tutor,
            on_open_session=self.open_problem_source,
        )
        self.problems.pack(fill="both", expand=True)
        self.notebook.add(prob_frame, text="  🗂 题库  ")

        set_frame = ttk.Frame(self.notebook, style="Card.TFrame")
        self.settings_panel = SettingsPanel(
            set_frame,
            store=self.store,
            settings=self.settings,
            on_saved=self._settings_saved,
            on_check_update=self.check_for_updates,
            on_download_update=self.download_update,
            on_show_notes=self.show_update_notes,
            on_open_release=self.open_release_page,
        )
        self.settings_panel.pack(fill="both", expand=True)
        self.notebook.add(set_frame, text="  ⚙ 设置  ")

        self.notebook.select(0)

        bar = tk.Frame(self.root, bg="white", height=26, highlightbackground=BORDER, highlightthickness=1)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)
        self.bottom_label = tk.Label(bar, text="", bg="white", fg=MUTED, font=(CJK_FONT, 9))
        self.bottom_label.pack(side="left", padx=14)
        tk.Label(bar, text="Ctrl+Enter 发送 · 双击右侧资料片段查看原文", bg="white", fg=MUTED,
                 font=(CJK_FONT, 8)).pack(side="right", padx=14)

    def _apply_geometry(self) -> None:
        # Tk reports the screen in Tk units (DPI scaled), so the default size is
        # derived from the screen instead of hard-coded pixels; otherwise the
        # window overflows on high-DPI displays.
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass
        screen_w = max(int(self.root.winfo_screenwidth()), 800)
        screen_h = max(int(self.root.winfo_screenheight()), 600)
        width = min(1240, max(900, int(screen_w * 0.68)))
        height = min(880, max(620, int(screen_h * 0.74)))
        x = max(0, (screen_w - width) // 2)
        y = max(0, int(screen_h * 0.06))
        geometry = (self.settings.window_geometry or "").strip()
        restored = False
        if geometry:
            try:
                match = re.match(r"(\d+)x(\d+)([+-]\d+)([+-]\d+)", geometry)
                if match:
                    w, h = int(match.group(1)), int(match.group(2))
                    if 700 <= w <= screen_w and 520 <= h <= screen_h:
                        self.root.geometry(geometry)
                        restored = True
            except (tk.TclError, ValueError):
                restored = False
        if not restored:
            self.root.geometry(f"{width}x{height}+{x}+{y}")
        self.root.minsize(960, 620)
        debug_log(
            f"geometry {'restored' if restored else 'default'}: {self.root.geometry()} "
            f"scaling={self.root.tk.call('tk','scaling')} screen={screen_w}x{screen_h}"
        )

    # -------------------------------------------------------------- actions
    def open_settings(self, tab: int = 3) -> None:
        self.notebook.select(tab)
        try:
            self.root.update_idletasks()
        except tk.TclError:
            pass

    def ask_tutor(self, text: str, mode: str = "solve") -> None:
        self.notebook.select(0)
        self.tutor.send_text(text, mode=mode)

    def open_problem_source(self, session_id: int) -> None:
        """Jump from a problem-bank entry back to the conversation it came from."""
        try:
            self.notebook.select(0)
            self.tutor.load_session(int(session_id))
            self._refresh_status()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", f"无法打开原对话：{exc}", parent=self.root)

    def reindex_all(self) -> None:
        for book in self.store.list_books(1000):
            if book.status != "排队中":
                self.library.store.update_book(book.id, status="排队中")
                self.library.indexer.enqueue(book.id, book.path)
        self.library.refresh()
        toast(self.root, "已加入重建队列")

    def _show_onboarding(self) -> None:
        debug_log("showing onboarding")
        try:
            OnboardingDialog(self.root, self.settings, self._onboarding_done)
        except Exception as exc:  # noqa: BLE001
            debug_log(f"onboarding failed: {exc}")

    def _onboarding_done(self, settings: Settings) -> None:
        self.settings = settings
        self.settings_panel.settings_obj = settings
        self.settings_panel.load()
        self._refresh_status()
        if settings.api_key:
            self._check_api_async()

    def _check_api_async(self) -> None:
        key, base, model = self.settings.api_key, self.settings.base_url, self.settings.model

        def work() -> None:
            ok, message = ping(key, base, model, 30)
            if not ok:
                return
        threading.Thread(target=work, daemon=True).start()

    def _settings_saved(self) -> None:
        # Pick up the freshly saved settings and refresh dependent UI.
        self.settings = load_settings()
        self.settings_panel.settings_obj = self.settings
        self.tutor.view.refresh_fonts()
        try:
            self.problems.refresh_fonts()
        except Exception:  # noqa: BLE001
            pass
        self._refresh_status()

    def _problems_changed(self) -> None:
        try:
            self.problems.refresh()
        except Exception:  # noqa: BLE001
            pass

    def _refresh_status(self) -> None:
        stats = self.store.stats()
        key_state = f"API：{mask_key(self.settings.api_key)}" if self.settings.api_key else "API：未配置"
        self.status_label.configure(text=f"{key_state}   资料：{stats['chunks']} 块   题库：{stats['total']} 题")
        self.bottom_label.configure(
            text=f"数据目录：{data_dir()}   数据库：{db_path_name()}"
        )

    # -------------------------------------------------------------- updates
    def _build_update_banner(self) -> None:
        """Slim notification strip under the header (hidden until needed)."""
        self.update_banner = tk.Frame(self.root, bg="#eef4ff", highlightbackground="#c9d8f7",
                                      highlightthickness=1)
        self.update_banner_label = tk.Label(
            self.update_banner, text="", bg="#eef4ff", fg=PRIMARY_DARK,
            font=(CJK_FONT, 9, "bold"), anchor="w",
        )
        self.update_banner_label.pack(side="left", padx=(16, 8), pady=6)
        self.update_banner_detail = tk.Label(
            self.update_banner, text="", bg="#eef4ff", fg=MUTED, font=(CJK_FONT, 9),
        )
        self.update_banner_detail.pack(side="left", pady=6)
        self.update_banner_close = tk.Label(
            self.update_banner, text="✕", bg="#eef4ff", fg=MUTED,
            font=(CJK_FONT, 10, "bold"), cursor="hand2",
        )
        self.update_banner_close.pack(side="right", padx=(4, 12))
        self.update_banner_close.bind("<Button-1>", lambda _e: self._dismiss_update_banner())
        self.update_banner_btn = ttk.Button(
            self.update_banner, text="下载并更新", style="Primary.TButton",
            command=self._banner_action,
        )
        self.update_banner_btn.pack(side="right", pady=3)
        self._banner_mode = ""

    def _show_update_banner(self, info: UpdateInfo) -> None:
        self.update_banner_label.configure(text=f"发现新版本 v{info.version}（当前 v{__version__}）")
        self.update_banner_detail.configure(
            text=f"  {info.human_size}" + (f" · {info.published_at[:10]}" if info.published_at else "")
        )
        self.update_banner_btn.configure(text="下载并更新", state="normal", command=self._banner_action)
        self._banner_mode = "download"
        self._pack_update_banner()

    def _pack_update_banner(self) -> None:
        try:
            self.update_banner.pack(fill="x", before=self.notebook)
        except tk.TclError:
            self.update_banner.pack(fill="x")
        self.root.update_idletasks()

    def _hide_update_banner(self) -> None:
        try:
            self.update_banner.pack_forget()
        except tk.TclError:
            pass

    def _dismiss_update_banner(self) -> None:
        if self.update_ctl.info:
            self.settings.skip_version = self.update_ctl.info.version
            save_settings(self.settings)
        self._hide_update_banner()

    def _banner_action(self) -> None:
        if self._banner_mode == "restart":
            self.restart_after_update()
            return
        self.download_update()

    def _check_update_on_startup(self) -> None:
        """Check GitHub Releases on *every* launch (v1.2.0 behaviour).

        The 24 h cache is intentionally bypassed here; it is only used by the
        manual "立即检查更新" button.  Network failures stay silent (the settings
        page shows the reason) so an offline laptop still starts cleanly.
        """
        if self._auto_check_done:
            return
        if not self.settings.auto_check_updates or not is_frozen() or self._just_updated:
            return
        self._auto_check_done = True
        self._update_settings_status("启动检查更新中…")
        self.update_ctl.check_async(
            update_manifest_url(self.settings),
            current=__version__,
            force=True,
            use_cache=False,
        )

    def check_for_updates(self, *, manual: bool = True) -> None:
        if not is_frozen():
            self._update_settings_status("源码模式：自更新只对打包后的 exe 生效。")
            return
        if self.update_ctl.state in ("checking", "downloading"):
            return
        self._update_settings_status("正在检查更新…")
        self.update_ctl.check_async(
            update_manifest_url(self.settings), current=__version__, force=manual
        )

    def download_update(self) -> None:
        if self.update_ctl.state in ("checking", "downloading"):
            return
        if not self.update_ctl.info:
            self.check_for_updates()
            return
        info = self.update_ctl.info
        if self.update_ctl.state != "ready":
            answer = messagebox.askyesno(
                "下载更新",
                f"新版本 v{info.version}（{info.human_size}）\n"
                f"SHA256：{info.sha256[:16] or '发布方未提供'}…\n\n"
                "下载完成并校验通过后会重启程序以完成更新，是否继续？",
                parent=self.root,
            )
            if not answer:
                return
        self.update_banner_label.configure(text=f"正在下载 v{info.version}…")
        self.update_banner_detail.configure(text="  0%")
        try:
            self.update_banner_btn.configure(text="取消", command=self.cancel_update_download)
            self._pack_update_banner()
        except tk.TclError:
            pass
        self.update_ctl.download_async()

    def cancel_update_download(self) -> None:
        self.update_ctl.cancel_download()

    def restart_after_update(self) -> None:
        if not self.update_ctl.info:
            return
        path = getattr(self, "_downloaded_exe", None)
        if not path:
            return
        try:
            apply_update(Path(path), wait_pid=None)
        except UpdateError as exc:
            messagebox.showerror("更新失败", str(exc), parent=self.root)
            return
        self._hide_update_banner()
        toast(self.root, "正在重启以完成更新…")
        self.root.after(350, self.on_close)

    def show_update_notes(self) -> None:
        info = self.update_ctl.info
        if not info:
            messagebox.showinfo("更新日志", "尚未检查到新版本。", parent=self.root)
            return
        top = tk.Toplevel(self.root)
        top.title(f"更新日志 · v{info.version}")
        top.geometry("560x460")
        top.configure(bg=CARD)
        body = tk.Text(top, wrap="word", relief="flat", bg="white", padx=14, pady=12,
                       font=(CJK_FONT, 10))
        body.pack(fill="both", expand=True, padx=10, pady=10)
        body.insert("1.0", info.notes or "（发布方未填写更新说明）")
        if info.url:
            body.insert("end", "\n\n下载地址：\n" + info.url)
        body.configure(state="disabled")

    def open_release_page(self) -> None:
        url = ""
        info = self.update_ctl.info
        if info and info.url:
            url = info.url.rsplit("/", 1)[0]
        if not url and HOMEPAGE_URL:
            url = HOMEPAGE_URL + "/releases"
        if not url:
            messagebox.showinfo("提示", "尚未配置仓库地址，可在设置页填写更新清单地址。", parent=self.root)
            return
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", str(exc), parent=self.root)

    def _update_settings_status(self, text: str) -> None:
        try:
            self.settings_panel.set_update_status(text)
        except Exception:  # noqa: BLE001
            pass

    def _poll_update_events(self) -> None:
        try:
            while True:
                try:
                    event = self.update_events.get_nowait()
                except queue.Empty:
                    break
                self._handle_update_event(event)
        finally:
            self.root.after(150, self._poll_update_events)

    def _handle_update_event(self, event: dict) -> None:
        kind = event.get("kind")
        if kind == "checked":
            info = event.get("info")
            self.update_ctl.info = info
            if info:
                self._show_update_banner(info)
                self._update_settings_status(
                    f"发现新版本 v{info.version}（{info.human_size}）"
                )
            else:
                self._update_settings_status(f"已是最新版本（v{__version__}）")
                self._hide_update_banner()
        elif kind == "check_error":
            self._update_settings_status("检查失败：" + str(event.get("message")))
        elif kind == "download_progress":
            received = int(event.get("received") or 0)
            total = int(event.get("total") or 0)
            pct = int(received * 100 / total) if total else 0
            self.update_banner_detail.configure(text=f"  {pct}% · {received // 1048576} MB")
        elif kind == "download_done":
            path = event.get("path") or ""
            self._downloaded_exe = path
            self.update_banner_label.configure(text=f"v{self.update_ctl.info.version} 已下载并通过校验")
            self.update_banner_detail.configure(text="  重启后生效")
            self.update_banner_btn.configure(text="立即重启", command=self._banner_action)
            self._banner_mode = "restart"
            self._update_settings_status("下载完成，可重启更新。")
            cleanup_staging(keep=Path(path) if path else None)
            answer = messagebox.askyesno(
                "更新已就绪",
                "新版本已下载并校验通过。\n\n现在重启程序完成更新吗？\n"
                "（选择“否”则下次手动重启或点顶部横幅完成）",
                parent=self.root,
            )
            if answer:
                self.restart_after_update()
        elif kind == "download_error":
            message = str(event.get("message"))
            self.update_banner_label.configure(text="下载更新失败")
            self.update_banner_detail.configure(text="")
            self.update_banner_btn.configure(text="重试", command=self.download_update)
            self._update_settings_status("下载失败：" + message)
            messagebox.showerror("下载失败", message, parent=self.root)
        elif kind == "checking":
            self._update_settings_status("正在检查更新…")

    # ------------------------------------------------------------ lifecycle
    def _report_exception(self, exc_type, exc, tb) -> None:
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            log.error("unhandled: %s", detail)
        except Exception:  # noqa: BLE001
            pass
        try:
            messagebox.showerror("程序出错", f"{exc}\n\n详细信息已写入日志：\n{log_path()}")
        except Exception:  # noqa: BLE001
            pass

    def on_close(self) -> None:
        try:
            self.settings.window_geometry = self.root.geometry()
            try:
                self.settings.chat_sash = self.tutor.view.sash_position()
            except Exception:  # noqa: BLE001
                pass
            save_settings(self.settings)
        except Exception:  # noqa: BLE001
            pass
        try:
            self.library.shutdown()
        except Exception:  # noqa: BLE001
            try:
                self.library.indexer.stop()
            except Exception:  # noqa: BLE001
                pass
        try:
            self.store.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001
            pass


def db_path_name() -> str:
    from .config import db_path

    try:
        return db_path().name
    except Exception:  # noqa: BLE001
        return "mathguide.db"


def setup_logging() -> None:
    handlers: list[logging.Handler] = []
    try:
        handlers.append(logging.FileHandler(log_path(), encoding="utf-8"))
    except OSError:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers or None,
    )


def run_image_check(image_path: str = "") -> int:
    """Headless check of the image pipeline used by the chat composer.

    Usage: ``AI数学助手.exe --imagecheck [path\\to\\image.png]``
    Result is written to ``%TEMP%\\mathguide-imagecheck.txt``.
    """
    import tempfile
    from pathlib import Path

    from .api import complete, ocr_image
    from .attachments import load_image
    from .config import load_settings
    from .prompts import (build_system_prompt, build_user_prompt, build_vision_system_prompt,
                          image_prompt_hint)

    lines: list[str] = []
    ok = True
    try:
        settings = load_settings()
        key = settings.api_key
        path = image_path.strip()
        if not path:
            import pymupdf

            doc = pymupdf.open()
            page = doc.new_page(width=600, height=300)
            page.insert_text((40, 80), "Compute: integral from 0 to 1 of x^2 dx", fontsize=16, fontname="helv")
            page.insert_text((40, 120), "Show the result as a fraction.", fontsize=14, fontname="helv")
            path = str(Path(tempfile.mkdtemp()) / "imagecheck.png")
            page.get_pixmap(dpi=150).save(path)
            doc.close()
        att = load_image(path)
        lines.append(f"attachment: name={att.name} size={att.width}x{att.height} dims_ok={bool(att.data_url)}")
        if not key:
            lines.append("SKIP api: no API key configured")
        else:
            raw = att.data_url.split(",", 1)[1]
            import base64

            att.ocr_text = ocr_image(
                base64.b64decode(raw), api_key=key, base_url=settings.base_url, timeout=120.0
            )
            lines.append(f"ocr chars: {len(att.ocr_text)}")
            lines.append("ocr head: " + att.ocr_text[:160].replace("\n", " "))
            messages = [
                {
                    "role": "system",
                    "content": build_vision_system_prompt(mode="approach") + "\n\n" + image_prompt_hint(1),
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": build_user_prompt("这道题怎么做？", mode="approach")},
                        {"type": "image_url", "image_url": {"url": att.data_url, "detail": "auto"}},
                    ],
                },
            ]
            text, usage = complete(
                api_key=key,
                base_url=settings.base_url,
                model=settings.vision_model,
                messages=messages,
                temperature=0.3,
                max_tokens=8192,
                timeout=180,
                stream=False,
                retries=1,
            )
            lines.append(f"vision ok: chars={len(text)} tokens={usage.total_tokens}")
            lines.append("answer head: " + text[:160].replace("\n", " "))
    except Exception as exc:  # noqa: BLE001
        ok = False
        import traceback as _tb

        lines.append("FAIL: " + str(exc))
        lines.append(_tb.format_exc(limit=2))
    text = "\n".join(lines)
    try:
        report = Path(tempfile.gettempdir()) / "mathguide-imagecheck.txt"
        report.write_text(text, encoding="utf-8")
    except OSError:
        pass
    return 0 if ok else 1


def run_delete_check() -> int:
    """GUI-level regression check for conversation deletion (packaged build).

    Scripted through ``after`` callbacks so it exercises the real widgets.
    Result goes to ``%TEMP%\\mathguide-deletecheck.txt``.
    """
    import tempfile
    from pathlib import Path

    lines: list[str] = []
    ok = True
    root = tk.Tk()
    app = App(root)
    panel = app.tutor
    state: dict = {}

    def step(message: str) -> None:
        lines.append(message)

    def phase1() -> None:
        try:
            # two conversations with one message each
            for title in ("删除测试A", "删除测试B"):
                panel.new_session()
                panel.store.rename_session(panel.session_id, title)
                panel.store.add_message(panel.session_id, "user", f"{title} 的问题")
                panel.store.add_message(panel.session_id, "assistant", "回答", mode="approach")
            panel._load_sessions()
            before = panel.store.list_sessions()
            step("sessions before: " + str([(s.id, s.title) for s in before]))
            step(f"listbox alive: {panel.session_list.winfo_exists()}")
            target = next(s for s in before if s.title == "删除测试A")
            try:
                panel.delete_current_session(target.id)
            except Exception as exc:  # noqa: BLE001
                step(f"delete raised: {exc}")
            step(f"listbox alive after delete: {panel.session_list.winfo_exists()}")
            after = panel.store.list_sessions()
            step("sessions after: " + str([(s.id, s.title) for s in after]))
            state["deleted"] = all(s.title != "删除测试A" for s in after)
            state["listbox"] = list(panel.session_list.get(0, "end"))
            # repeated "new conversation" must not accumulate blank rows
            for _ in range(3):
                panel.new_session()
            blanks = [s for s in panel.store.list_sessions() if s.message_count == 0]
            state["no_blank_pileup"] = len(blanks) <= 1
            step(f"blank sessions after 3x new_session: {len(blanks)}")
            state["passed"] = state["deleted"] and state["no_blank_pileup"]
        except Exception as exc:  # noqa: BLE001
            nonlocal ok
            ok = False
            step("FAIL: " + str(exc))
            import traceback as _tb

            step(_tb.format_exc(limit=2))
        finally:
            try:
                panel.store.delete_sessions([s.id for s in panel.store.list_sessions(1000)])
            except Exception:  # noqa: BLE001
                pass
            report = Path(tempfile.gettempdir()) / "mathguide-deletecheck.txt"
            try:
                report.write_text("\n".join(lines), encoding="utf-8")
            except OSError:
                pass
            try:
                app.on_close()
            except Exception:  # noqa: BLE001
                pass

    root.after(300, phase1)
    root.after(15000, lambda: root.destroy())
    root.mainloop()
    return 0 if ok and state.get("passed") else 1


def run_bank_check() -> int:
    """GUI-level regression for the problem bank (dedupe / variants / import).

    Usage: ``AI数学助手.exe --checkbank``; the report goes to
    ``%TEMP%\\mathguide-bankcheck.txt``.
    """
    import tempfile
    from pathlib import Path

    lines: list[str] = []
    state: dict = {}
    ok = True
    root = tk.Tk()
    app = App(root)
    panel = app.problems
    tutor = app.tutor
    store = app.store

    def step(message: str) -> None:
        lines.append(message)

    def phase1() -> None:
        nonlocal ok
        try:
            session = store.create_session("题库自检")
            tutor.session_id = session.id
            statement = "求 $\\lim_{x\\to 0}\\frac{\\sin x}{x}$ 的值。"
            tutor._problem_number = 1
            tutor._problem_statement = statement
            pid1, created1 = tutor._save_problem(statement=statement, solution="第一版")
            pid2, created2 = tutor._save_problem(statement=statement, solution="第二版")
            rows = store.list_problems()
            step(f"save twice: {pid1}/{created1} {pid2}/{created2} rows={len(rows)}")
            state["dedupe"] = bool(
                pid1 and pid1 == pid2 and created1 and not created2 and len(rows) == 1
            )

            variant_id = store.add_problem(
                title="变式", statement="证明 $\\sqrt{3}$ 是无理数，使用反证法并说明矛盾来源。",
                kind="变式", parent_id=pid1, source="手动",
            )
            children = store.list_problems(parent_id=pid1)
            step(f"variant children: {[c.id for c in children]}")
            state["variant"] = any(child.id == variant_id for child in children)

            added, existing = store.import_blocks(
                [statement, "证明 $\\sqrt{2}$ 是无理数，使用反证法并说明矛盾来源。"],
                origin="自检",
            )
            step(f"import: added={added} existing={existing}")
            state["import"] = added == 1 and existing == 1

            panel.refresh()
            problem = store.get_problem(pid1)
            if problem:
                panel.load_problem(problem)
                panel._render_preview()
                preview = panel.preview.get("1.0", "end")
                step(f"preview: {preview.strip()[:70]!r}")
                state["preview"] = ("sin" in preview) or ("lim" in preview)
            else:
                state["preview"] = False

            from .statements import parse_exercises

            quiz = (
                "## 一、同型巩固题\n### 练习 1（基础）\n"
                "题面：求 $1+1$ 的值并说明理由。\n提示：算术\n"
                "## 四、答案与解析\n### 练习 1 答案\n答案：2\n"
            )
            items = parse_exercises(quiz)
            step(f"exercises: {items}")
            state["exercises"] = bool(items) and items[0]["statement"].startswith("求")
        except Exception as exc:  # noqa: BLE001
            ok = False
            step("FAIL: " + str(exc))
            import traceback as _tb

            step(_tb.format_exc(limit=2))
        finally:
            try:
                store.delete_sessions([s.id for s in store.list_sessions(1000)])
                for problem in store.list_problems(limit=1000):
                    store.delete_problem(problem.id)
            except Exception:  # noqa: BLE001
                pass
            report = Path(tempfile.gettempdir()) / "mathguide-bankcheck.txt"
            try:
                report.write_text("\n".join(lines), encoding="utf-8")
            except OSError:
                pass
            try:
                app.on_close()
            except Exception:  # noqa: BLE001
                pass

    root.after(400, phase1)
    root.after(25000, lambda: root.destroy())
    root.mainloop()
    keys = ("dedupe", "variant", "import", "preview", "exercises")
    return 0 if ok and all(state.get(key) for key in keys) else 1


def run_selftest(hold_seconds: float = 0.0) -> int:
    """Headless check of the packaged runtime (``--selftest [hold_seconds]``).

    The GUI build has no console, so the result is written to a file (and to
    stderr when it exists). ``hold_seconds`` keeps the process alive so an
    update helper can exercise the real replace-and-restart path.
    """
    import tempfile
    import traceback as _tb
    from pathlib import Path

    lines: list[str] = []
    ok = True
    trace_file = Path(tempfile.gettempdir()) / "mathguide-selftest-trace.txt"

    def trace(message: str) -> None:
        try:
            with open(trace_file, "a", encoding="utf-8") as fh:
                fh.write(message + "\n")
        except OSError:
            pass

    trace(f"selftest start argv={sys.argv!r}")

    def check(name: str, fn) -> None:
        nonlocal ok
        trace(f"check start: {name}")
        try:
            detail = fn()
            lines.append(f"PASS  {name}  {detail if detail is not None else ''}")
            trace(f"check ok: {name}")
        except Exception as exc:  # noqa: BLE001
            ok = False
            lines.append(f"FAIL  {name}  {exc}")
            lines.append(_tb.format_exc(limit=2))
            trace(f"check fail: {name}: {exc}")

    def storage_check():
        from .storage import Store

        tmp = Path(tempfile.mkdtemp()) / "selftest.db"
        store = Store(tmp)
        try:
            book_id = store.add_book("自检书", "x", "txt")
            store.add_chunks(book_id, [{"ordinal": 0, "page": 1, "heading": "极限",
                                        "text": "拉格朗日中值定理与极限的定义。", "tokens": []}])
            pid = store.add_problem(title="自检题", category="高等数学", ptype="极限与连续")
            ok_render = bool(store.list_problems())
            return f"chunks={store.count_chunks()} problems={len(store.list_problems())} render={ok_render}"
        finally:
            store.close()

    def pdf_check():
        import pymupdf

        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "MathGuide self test: integral of x^2")
        path = Path(tempfile.mkdtemp()) / "selftest.pdf"
        doc.save(str(path))
        doc.close()
        from .books import extract_book

        text = extract_book(path).pages[0].text
        return f"pdf text chars={len(text)}"

    def render_check():
        from .render import latex_to_unicode

        out = latex_to_unicode(r"$\int_0^1 x^2\,dx=\frac{1}{3}$")
        return out

    def statement_check():
        from .statements import parse_exercises, problem_fingerprint, statement_from

        answer = (
            "题面：求 $\\lim_{x\\to0}\\frac{\\sin x}{x}$ 的值。\n\n## 一、思路\n略"
        )
        statement = statement_from(answer)
        fingerprint = problem_fingerprint(statement)
        items = parse_exercises(
            "### 练习 1（基础）\n题面：求 $1+1$。\n提示：算术\n"
            "## 答案与解析\n### 练习 1 答案\n答案：2\n"
        )
        return f"statement={statement[:20]!r} fp={fingerprint[:8]} exercises={len(items)}"

    def docx_check():
        try:
            import docx  # noqa: F401

            return "python-docx ok"
        except ImportError:
            return "python-docx missing (raw XML fallback)"

    check("storage", storage_check)
    check("pdf", pdf_check)
    check("render", render_check)
    check("statement", statement_check)
    check("docx", docx_check)
    text = "\n".join(lines)
    report = Path(tempfile.gettempdir()) / "mathguide-selftest.txt"
    try:
        report.write_text(text, encoding="utf-8")
    except OSError:
        pass
    if hold_seconds > 0:
        time.sleep(hold_seconds)
    # No blocking dialog here: the GUI build has no console, and a modal box
    # would leave the bootloader (and thus the exe) running forever.
    try:
        if sys.stderr is not None:
            sys.stderr.write(text + "\n")
            sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    return 0 if ok else 1


def run_update_check(manifest_url: str = "") -> int:
    """Headless update check (``--updatecheck [manifest_url]``).

    Writes ``%TEMP%\\mathguide-updatecheck.txt``; exit 0 = checked OK (new or
    up-to-date), 1 = failure.
    """
    import tempfile
    from pathlib import Path

    from .config import load_settings, update_manifest_url
    from .updater import UpdateError, check_for_update, is_frozen, parse_version

    lines: list[str] = []
    ok = True
    try:
        settings = load_settings()
        url = manifest_url.strip() or update_manifest_url(settings)
        lines.append(f"current version: {__version__} ({parse_version(__version__)})")
        lines.append(f"manifest: {url}")
        lines.append(f"frozen: {is_frozen()}")
        info = check_for_update(url, current=__version__, force=True)
        if info is None:
            lines.append("result: up-to-date")
        else:
            lines.append(
                f"result: update available -> v{info.version} "
                f"({info.human_size}, sha256={info.sha256[:16] or 'n/a'})"
            )
            lines.append(f"download: {info.url}")
            lines.append(f"notes: {(info.notes or '')[:160]}")
    except UpdateError as exc:
        ok = False
        lines.append("FAIL: " + str(exc))
    except Exception as exc:  # noqa: BLE001
        ok = False
        import traceback as _tb

        lines.append("FAIL: " + str(exc))
        lines.append(_tb.format_exc(limit=2))
    text = "\n".join(lines)
    try:
        report = Path(tempfile.gettempdir()) / "mathguide-updatecheck.txt"
        report.write_text(text, encoding="utf-8")
    except OSError:
        pass
    try:
        if sys.stderr is not None:
            sys.stderr.write(text + "\n")
            sys.stderr.flush()
    except Exception:  # noqa: BLE001
        pass
    return 0 if ok else 1


def main() -> int:
    args = sys.argv[1:]
    if "--selftest" in args:
        index = args.index("--selftest")
        hold = 0.0
        if index + 1 < len(args):
            try:
                hold = max(0.0, float(args[index + 1]))
            except ValueError:
                hold = 0.0
        return run_selftest(hold)
    if "--imagecheck" in args:
        index = args.index("--imagecheck")
        path = args[index + 1] if index + 1 < len(args) else ""
        return run_image_check(path)
    if "--checkdelete" in args:
        return run_delete_check()
    if "--checkbank" in args:
        return run_bank_check()
    if "--updatecheck" in args:
        index = args.index("--updatecheck")
        url = args[index + 1] if index + 1 < len(args) and not args[index + 1].startswith("--") else ""
        return run_update_check(url)
    set_dpi_awareness()
    setup_logging()
    root = tk.Tk()
    try:
        app = App(root)
    except Exception:  # noqa: BLE001
        detail = traceback.format_exc()
        try:
            messagebox.showerror("启动失败", f"{detail}\n\n日志：{log_path()}")
        except Exception:  # noqa: BLE001
            print(detail)
        return 1
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
