"""Background indexing service for the local library."""

from __future__ import annotations

import queue
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .books import BookError, extract_book
from .config import Settings
from .retrieval import chunk_pages
from .storage import Store

EventFn = Callable[[dict], None]


@dataclass
class IndexRequest:
    book_id: int
    path: str


class IndexService:
    """Single background worker; GUI polls events via a callback."""

    def __init__(self, store: Store, settings: Settings, on_event: Callable[[dict], None]) -> None:
        self.store = store
        self.settings = settings
        self.on_event = on_event
        self.queue: "queue.Queue[IndexRequest | None]" = queue.Queue()
        self.cancel = threading.Event()
        self.thread: threading.Thread | None = None
        self.current_book: int | None = None
        self._stopping = False

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self._stopping = False
        self.thread = threading.Thread(target=self._run, name="indexer", daemon=True)
        self.thread.start()

    def enqueue(self, book_id: int, path: str) -> None:
        self.start()
        self.queue.put(IndexRequest(book_id, path))

    def stop(self) -> None:
        self._stopping = True
        self.cancel.set()
        self.queue.put(None)

    def cancel_current(self) -> None:
        self.cancel.set()

    def _run(self) -> None:
        while not self._stopping:
            request = self.queue.get()
            if request is None:
                break
            self.cancel.clear()
            self.current_book = request.book_id
            try:
                self._index(request)
            except Exception as exc:  # noqa: BLE001
                self._emit("error", request.book_id, str(exc), 0.0)
                try:
                    self.store.update_book(
                        request.book_id, status="失败", error=str(exc)[:500]
                    )
                except Exception:  # noqa: BLE001
                    pass
            finally:
                self.current_book = None

    def _emit(self, kind: str, book_id: int, message: str, progress: float) -> None:
        try:
            self.on_event(
                {
                    "kind": kind,
                    "book_id": book_id,
                    "message": message,
                    "progress": max(0.0, min(progress, 1.0)),
                }
            )
        except Exception:  # noqa: BLE001
            pass

    def _index(self, request: IndexRequest) -> None:
        path = Path(request.path)
        book = self.store.get_book(request.book_id)
        if book is None:
            return
        self.store.update_book(request.book_id, status="解析中", error="")
        self._emit("start", request.book_id, f"开始解析《{book.title}》…", 0.01)

        def progress(message: str, value: float) -> None:
            self._emit("progress", request.book_id, message, 0.05 + value * 0.6)

        extracted = extract_book(
            path,
            ocr_api_key=self.settings.api_key,
            ocr_base_url=self.settings.base_url,
            ocr_enabled=self.settings.ocr_scanned_pdf,
            ocr_dpi=self.settings.ocr_dpi,
            ocr_max_pages=self.settings.ocr_max_pages,
            progress=progress,
            should_cancel=self.cancel.is_set,
        )

        if not extracted.pages:
            hint = ""
            if extracted.fmt == "pdf":
                hint = "（未能抽取文字。若为扫描件，请在设置中填写 API Key 并开启扫描件 OCR）"
            raise BookError(f"没有抽出任何文本{hint}")

        self.store.update_book(request.book_id, status="切分中")
        self._emit("progress", request.book_id, "文本切分与索引…", 0.7)
        chunks = chunk_pages(
            extracted.pages,
            chunk_size=self.settings.chunk_size,
            overlap=self.settings.chunk_overlap,
        )
        if not chunks:
            raise BookError("文本过短，无法切分索引。")

        self.store.clear_chunks(request.book_id)
        batch = 200
        for start in range(0, len(chunks), batch):
            self.store.add_chunks(request.book_id, chunks[start : start + batch])
            if self.cancel.is_set():
                raise BookError("已取消索引")
            self._emit(
                "progress",
                request.book_id,
                f"写入索引 {min(start + batch, len(chunks))}/{len(chunks)} 块…",
                0.7 + 0.28 * min(start + batch, len(chunks)) / len(chunks),
            )

        import time

        self.store.update_book(
            request.book_id,
            title=extracted.title or book.title,
            pages=extracted.page_count,
            chunks=len(chunks),
            chars=extracted.chars,
            ocr_pages=extracted.ocr_pages,
            status="已索引",
            error="",
            indexed_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        )
        self._emit(
            "done",
            request.book_id,
            f"《{extracted.title}》索引完成：{len(chunks)} 个知识块，约 {extracted.chars // 1000}k 字"
            + (f"，OCR {extracted.ocr_pages} 页" if extracted.ocr_pages else ""),
            1.0,
        )


def quick_summary(path: Path) -> str:
    try:
        return f"{path.name}（{path.stat().st_size / 1024 / 1024:.1f} MB）"
    except OSError:
        return path.name


def format_index_error(exc: BaseException) -> str:
    if isinstance(exc, BookError):
        return str(exc)
    return f"索引失败：{exc}\n{traceback.format_exc(limit=2)}"
