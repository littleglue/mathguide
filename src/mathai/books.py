"""Book ingestion: PDF (text + OCR for scans), TXT, Markdown, DOCX, EPUB.

Every extractor returns :class:`BookText` — a list of :class:`TextPage`
(numbered as printed where possible) which the indexer then chunks and stores.
"""

from __future__ import annotations

import html
import os
import re
import subprocess
import sys
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable

ProgressFn = Callable[[str, float], None]  # message, 0..1

SUPPORTED_EXTS = {".pdf", ".txt", ".md", ".markdown", ".epub", ".docx"}


class BookError(Exception):
    pass


@dataclass
class TextPage:
    page: int
    text: str


@dataclass
class BookText:
    title: str
    fmt: str
    pages: list[TextPage] = field(default_factory=list)
    page_count: int = 0
    ocr_pages: int = 0

    @property
    def chars(self) -> int:
        return sum(len(p.text) for p in self.pages)


def read_text_file(path: Path) -> str:
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "big5", "utf-16"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


_ENCODING_SAMPLE = ("utf-8", "gb18030", "big5", "utf-16", "latin-1")


def decode_bytes(raw: bytes) -> str:
    for encoding in _ENCODING_SAMPLE:
        try:
            return raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------

def _pymupdf():
    try:
        import pymupdf  # noqa: WPS433

        return pymupdf
    except ImportError:  # older builds
        try:
            import fitz  # type: ignore # noqa: WPS433

            return fitz
        except ImportError as exc:  # pragma: no cover
            raise BookError("缺少 PyMuPDF，无法读取 PDF。") from exc


def _is_scanned_page(page, text: str) -> bool:
    clean = re.sub(r"\s+", "", text or "")
    if len(clean) >= 80:
        return False
    try:
        images = page.get_images(full=True)
        area = abs(page.rect.width * page.rect.height) or 1.0
        img_area = 0.0
        for info in images:
            for rect in page.get_image_rects(info[0]):
                img_area += abs(rect.width * rect.height)
        return len(clean) < 40 and img_area / area > 0.35
    except Exception:  # noqa: BLE001
        return False


def _strip_running_heads(pages: list[TextPage]) -> list[TextPage]:
    """Remove repeated page headers/footers (same text on many pages)."""
    if len(pages) < 8:
        return pages
    counts: Counter = Counter()
    for page in pages:
        for line in page.text.splitlines()[:2] + page.text.splitlines()[-2:]:
            key = re.sub(r"\s+", "", line)
            key = re.sub(r"\d+", "#", key)
            if 0 < len(key) <= 40:
                counts[key] += 1
    threshold = max(5, int(len(pages) * 0.25))
    common = {k for k, n in counts.items() if n >= threshold}
    if not common:
        return pages
    out: list[TextPage] = []
    for page in pages:
        lines = page.text.splitlines()
        head = [l for l in lines[:2] if re.sub(r"\d+", "#", re.sub(r"\s+", "", l)) not in common]
        tail = [l for l in lines[-2:] if re.sub(r"\d+", "#", re.sub(r"\s+", "", l)) not in common]
        middle = lines[len(lines[:2]) : max(len(lines) - 2, len(lines[:2]))]
        out.append(TextPage(page.page, "\n".join(head + middle + tail).strip()))
    return out


def extract_pdf(
    path: Path,
    *,
    ocr_api_key: str = "",
    ocr_base_url: str = "https://api.deepseek.com",
    ocr_enabled: bool = True,
    ocr_dpi: int = 150,
    ocr_max_pages: int = 0,
    progress: ProgressFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> BookText:
    pymupdf = _pymupdf()
    try:
        doc = pymupdf.open(str(path))
    except Exception as exc:  # noqa: BLE001
        raise BookError(f"无法打开 PDF：{exc}") from exc

    total = doc.page_count
    limit = total if ocr_max_pages <= 0 else min(total, max(ocr_max_pages, 1))
    pages: list[TextPage] = []
    ocr_pages = 0
    last_report = 0.0

    for index in range(limit):
        if should_cancel is not None and should_cancel():
            break
        page = doc[index]
        try:
            text = page.get_text("text") or ""
        except Exception:  # noqa: BLE001
            text = ""
        if ocr_enabled and _is_scanned_page(page, text) and ocr_api_key:
            if progress:
                progress(f"OCR 识别第 {index + 1}/{limit} 页…", 0.02 + 0.9 * index / max(limit, 1))
            try:
                from .api import ocr_image

                pix = page.get_pixmap(dpi=ocr_dpi)
                png = pix.tobytes("png")
                ocr_text = ocr_image(
                    png, api_key=ocr_api_key, base_url=ocr_base_url, timeout=180.0
                )
                if ocr_text.strip():
                    text = ocr_text
                    ocr_pages += 1
                else:
                    text = f"（第 {index + 1} 页为扫描图，OCR 未识别出文字）"
            except Exception as exc:  # noqa: BLE001
                text = f"（第 {index + 1} 页 OCR 失败：{exc}）"
        if text.strip():
            pages.append(TextPage(index + 1, text))
        if progress and (index - last_report >= 20 or index == limit - 1):
            last_report = index
            progress(
                f"已解析 {index + 1}/{limit} 页（扫描页 OCR {ocr_pages} 页）",
                0.02 + 0.9 * (index + 1) / max(limit, 1),
            )

    meta = doc.metadata or {}
    title = (meta.get("title") or "").strip() or path.stem
    doc.close()
    return BookText(title=title, fmt="pdf", pages=_strip_running_heads(pages), page_count=total, ocr_pages=ocr_pages)


# ---------------------------------------------------------------------------
# TXT / Markdown
# ---------------------------------------------------------------------------

def extract_text(path: Path, *, page_chars: int = 4000, progress: ProgressFn | None = None) -> BookText:
    text = read_text_file(path).replace("\r\n", "\n").replace("\r", "\n")
    pages: list[TextPage] = []
    if path.suffix.lower() in (".md", ".markdown"):
        # Split on headings so each section becomes its own page (keeps the
        # heading as context and gives citations a finer location).
        lines = text.splitlines()
        buffer: list[str] = []
        page_no = 1

        def flush_buffer() -> None:
            nonlocal buffer, page_no
            body = "\n".join(buffer).strip()
            if body:
                pages.append(TextPage(page_no, body))
                page_no += 1
            buffer = []

        for line in lines:
            if re.match(r"^#{1,3}\s+", line) and buffer and "".join(buffer).strip():
                flush_buffer()
            buffer.append(line)
            if len("\n".join(buffer)) > 2500:
                flush_buffer()
        flush_buffer()
    else:
        page_no = 1
        for start in range(0, len(text), page_chars):
            piece = text[start : start + page_chars]
            if piece.strip():
                pages.append(TextPage(page_no, piece))
                page_no += 1
    pages = [p for p in pages if p.text and p.text.strip()]
    if progress:
        progress(f"已读取 {len(pages)} 段文本", 1.0)
    return BookText(title=path.stem, fmt=path.suffix.lstrip("."), pages=pages, page_count=len(pages))
    pages = [p for p in pages if p.text and p.text.strip()]
    if progress:
        progress(f"已读取 {len(pages)} 段文本", 1.0)
    return BookText(title=path.stem, fmt=path.suffix.lstrip("."), pages=pages, page_count=len(pages))


# ---------------------------------------------------------------------------
# DOCX (python-docx if present, else raw XML)
# ---------------------------------------------------------------------------

class _DocxXmlWalker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.in_para = False

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag == "w:p":
            self.in_para = True
            self.parts.append("\n")
        elif tag == "w:tab":
            self.parts.append("\t")
        elif tag == "w:br":
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "w:p":
            self.in_para = False

    def handle_data(self, data: str) -> None:
        if self.in_para:
            self.parts.append(data)


def _docx_raw_text(path: Path) -> str:
    """Fallback reader for .docx files python-docx cannot open."""
    try:
        with zipfile.ZipFile(path) as zf:
            xml = zf.read("word/document.xml").decode("utf-8", "replace")
    except (KeyError, zipfile.BadZipFile, OSError) as exc:
        raise BookError(f"无法读取 DOCX：{exc}") from exc
    walker = _DocxXmlWalker()
    walker.feed(xml)
    return "".join(walker.parts)


def extract_docx(path: Path, *, progress: ProgressFn | None = None) -> BookText:
    if path.suffix.lower() != ".docx":
        raise BookError("仅支持 .docx；旧版 .doc 请先另存为 .docx 或 PDF。")
    try:
        import io

        import docx  # type: ignore

        # Feed a BytesIO so the package never keeps the file handle open
        # (important on Windows: the temp/import folder must stay deletable).
        with open(path, "rb") as fh:
            payload = fh.read()
        document = docx.Document(io.BytesIO(payload))
        blocks: list[str] = []
        for para in document.paragraphs:
            text = (para.text or "").strip()
            if not text:
                continue
            style = (getattr(para.style, "name", "") or "").lower()
            if "heading" in style or "标题" in style:
                blocks.append(f"\n{text}\n")
            else:
                blocks.append(text)
        for table in document.tables:
            for row in table.rows:
                cells = [c.text.strip() for c in row.cells]
                if any(cells):
                    blocks.append(" | ".join(cells))
        text_all = "\n".join(blocks)
    except ImportError:
        text_all = _docx_raw_text(path)
    except Exception:  # noqa: BLE001 - not a valid docx: try raw XML anyway
        text_all = _docx_raw_text(path)

    text_all = re.sub(r"[ \t]+\n", "\n", text_all)
    text_all = re.sub(r"\n{3,}", "\n\n", text_all).strip()
    pages: list[TextPage] = []
    page_chars = 4000
    for i in range(0, len(text_all), page_chars):
        piece = text_all[i : i + page_chars]
        if piece.strip():
            pages.append(TextPage(len(pages) + 1, piece))
    if not pages and text_all.strip():
        pages = [TextPage(1, text_all)]
    if progress:
        progress(f"已读取 {len(pages)} 段文本", 1.0)
    return BookText(title=path.stem, fmt="docx", pages=pages, page_count=len(pages))


# ---------------------------------------------------------------------------
# EPUB
# ---------------------------------------------------------------------------

class _HtmlText(HTMLParser):
    SKIP = {"script", "style", "head", "nav"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0
        self.in_body = False

    def handle_starttag(self, tag: str, attrs) -> None:  # noqa: ANN001
        if tag in self.SKIP:
            self.skip_depth += 1
        elif tag == "body":
            self.in_body = True
        elif tag in ("p", "div", "br", "h1", "h2", "h3", "h4", "li", "tr"):
            self.parts.append("\n")
        elif tag == "img":
            self.parts.append("［图］")

    def handle_endtag(self, tag: str) -> None:
        if tag in self.SKIP:
            self.skip_depth = max(0, self.skip_depth - 1)
        elif tag in ("p", "div", "h1", "h2", "h3", "h4", "li", "tr"):
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self.skip_depth == 0:
            self.parts.append(data)

    def text(self) -> str:
        raw = "".join(self.parts)
        raw = re.sub(r"[ \t\u3000]+", " ", raw)
        raw = re.sub(r" *\n *", "\n", raw)
        raw = re.sub(r"\n{3,}", "\n\n", raw)
        return raw.strip()


def _html_to_text(raw: str) -> str:
    parser = _HtmlText()
    try:
        parser.feed(raw)
    except Exception:  # noqa: BLE001
        return re.sub(r"<[^>]+>", " ", raw)
    text = parser.text()
    return html.unescape(text) if "&" in text else text


def _epub_spine(zf: zipfile.ZipFile) -> list[str]:
    try:
        container = zf.read("META-INF/container.xml").decode("utf-8", "replace")
    except KeyError as exc:
        raise BookError("EPUB 缺少 META-INF/container.xml") from exc
    m = re.search(r'full-path="([^"]+)"', container)
    if not m:
        raise BookError("EPUB 无法定位 OPF 文件")
    opf_path = m.group(1)
    opf_dir = os.path.dirname(opf_path)
    try:
        opf = zf.read(opf_path).decode("utf-8", "replace")
    except KeyError as exc:
        raise BookError(f"EPUB 缺少 {opf_path}") from exc
    ids: dict[str, str] = {}
    for manifest in re.finditer(r"<item\b[^>]*>", opf):
        tag = manifest.group(0)
        id_m = re.search(r'id="([^"]+)"', tag)
        href_m = re.search(r'href="([^"]+)"', tag)
        if id_m and href_m:
            ids[id_m.group(1)] = href_m.group(1)
    order: list[str] = []
    for spine in re.finditer(r"<itemref\b[^>]*>", opf):
        ref = re.search(r'idref="([^"]+)"', spine.group(0))
        if ref and ref.group(1) in ids:
            href = ids[ref.group(1)]
            order.append(os.path.normpath(os.path.join(opf_dir, href)).replace("\\", "/"))
    if not order:
        order = [name for name in zf.namelist() if name.lower().endswith((".xhtml", ".html", ".htm"))]
    return order


def extract_epub(path: Path, *, progress: ProgressFn | None = None) -> BookText:
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as exc:
        raise BookError(f"EPUB 文件损坏：{exc}") from exc
    with zf:
        spine = _epub_spine(zf)
        pages: list[TextPage] = []
        for i, name in enumerate(spine):
            try:
                raw = zf.read(name).decode("utf-8", "replace")
            except KeyError:
                continue
            text = _html_to_text(raw)
            if text.strip():
                pages.append(TextPage(len(pages) + 1, text))
            if progress and i % 20 == 0:
                progress(f"已解析 {i + 1}/{len(spine)} 个章节", 0.9 * (i + 1) / max(len(spine), 1))
    if progress:
        progress(f"已解析 {len(pages)} 个章节", 1.0)
    return BookText(title=path.stem, fmt="epub", pages=pages, page_count=len(pages))


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------

def extract_book(
    path: Path,
    *,
    ocr_api_key: str = "",
    ocr_base_url: str = "https://api.deepseek.com",
    ocr_enabled: bool = True,
    ocr_dpi: int = 150,
    ocr_max_pages: int = 0,
    progress: ProgressFn | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> BookText:
    path = Path(path)
    if not path.is_file():
        raise BookError(f"文件不存在：{path}")
    suffix = path.suffix.lower()
    if suffix not in SUPPORTED_EXTS:
        raise BookError(f"暂不支持的格式：{suffix}")
    if suffix == ".pdf":
        return extract_pdf(
            path,
            ocr_api_key=ocr_api_key,
            ocr_base_url=ocr_base_url,
            ocr_enabled=ocr_enabled,
            ocr_dpi=ocr_dpi,
            ocr_max_pages=ocr_max_pages,
            progress=progress,
            should_cancel=should_cancel,
        )
    if suffix in (".txt", ".md", ".markdown"):
        return extract_text(path, progress=progress)
    if suffix == ".docx":
        return extract_docx(path, progress=progress)
    # .epub
    return extract_epub(path, progress=progress)
