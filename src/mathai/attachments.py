"""Image / file attachments for the chat composer.

Math questions often arrive as photos or screenshots. We accept

* images  -> sent to the vision model as base64 data URLs *and* OCR'ed so that
  formulas come back as LaTeX (the text model can then work on the LaTeX);
* text-ish files (txt/md/tex/csv/py/...) -> inserted into the message body.

Only Pillow is required for resizing/format normalisation; it ships with the
bundled runtime. Everything degrades gracefully when Pillow is missing.
"""

from __future__ import annotations

import base64
import io
import mimetypes
from dataclasses import dataclass, field
from pathlib import Path

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}
TEXT_EXTENSIONS = {".txt", ".md", ".markdown", ".tex", ".csv", ".json", ".py", ".log", ".rst", ".html", ".htm"}

# Images larger than this are downscaled before upload (keeps tokens sane).
MAX_IMAGE_SIDE = 1600
MAX_IMAGE_BYTES = 3_500_000


@dataclass
class Attachment:
    path: str
    kind: str = "image"          # image | file
    name: str = ""
    data_url: str = ""           # image payload for the vision model
    ocr_text: str = ""           # LaTeX / text recognised from the image
    text: str = ""               # content of an attached text file
    width: int = 0
    height: int = 0
    error: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def is_image(self) -> bool:
        return self.kind == "image"

    def summary(self) -> str:
        if self.is_image:
            size = f"{self.width}×{self.height}" if self.width else "图片"
            return f"[图片 {size}]"
        return f"[文件 {self.name or Path(self.path).name}]"

    def to_meta(self) -> dict:
        return {
            "path": self.path,
            "name": self.name,
            "kind": self.kind,
            "width": self.width,
            "height": self.height,
            "ocr_chars": len(self.ocr_text or ""),
        }


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def _pillow():
    try:
        from PIL import Image  # noqa: WPS433

        return Image
    except ImportError:  # pragma: no cover - Pillow is bundled
        return None


def _normalise_image(raw: bytes) -> tuple[bytes, str, int, int]:
    """Return (png_bytes, mime, width, height) resized to a sane size."""
    Image = _pillow()
    if Image is None:
        return raw, _guess_mime(raw), 0, 0
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
        if img.mode not in ("RGB", "RGBA", "L"):
            img = img.convert("RGB")
        width, height = img.size
        longest = max(width, height)
        if longest > MAX_IMAGE_SIDE:
            ratio = MAX_IMAGE_SIDE / float(longest)
            img = img.resize((max(1, int(width * ratio)), max(1, int(height * ratio))), Image.LANCZOS)
            width, height = img.size
        out = io.BytesIO()
        img.save(out, format="PNG", optimize=True)
        png = out.getvalue()
        # Extremely large PNGs still compress badly: fall back to JPEG.
        if len(png) > MAX_IMAGE_BYTES:
            rgb = img.convert("RGB")
            out = io.BytesIO()
            rgb.save(out, format="JPEG", quality=82, optimize=True)
            return out.getvalue(), "image/jpeg", width, height
        return png, "image/png", width, height
    except Exception:  # noqa: BLE001
        return raw, _guess_mime(raw), 0, 0


def _guess_mime(raw: bytes) -> str:
    head = raw[:16]
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"\xff\xd8"):
        return "image/jpeg"
    if head.startswith(b"GIF8"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"BM"):
        return "image/bmp"
    return "image/png"


def data_url(raw: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def load_image(path: str | Path) -> Attachment:
    path = Path(path)
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return Attachment(path=str(path), kind="image", name=path.name, error=f"读取失败：{exc}")
    png, mime, width, height = _normalise_image(raw)
    return Attachment(
        path=str(path),
        kind="image",
        name=path.name,
        data_url=data_url(png, mime),
        width=width,
        height=height,
    )


def image_from_bytes(raw: bytes, name: str = "粘贴的图片.png") -> Attachment:
    png, mime, width, height = _normalise_image(raw)
    return Attachment(
        path="",
        kind="image",
        name=name,
        data_url=data_url(png, mime),
        width=width,
        height=height,
    )


def read_clipboard_image(root) -> Attachment | None:
    """Grab an image from the Windows clipboard, if any."""
    try:
        from PIL import ImageGrab

        grabbed = ImageGrab.grabclipboard()
    except Exception:  # noqa: BLE001
        return None
    if grabbed is None:
        return None
    # grabclipboard may return a list of file paths instead of an image.
    if isinstance(grabbed, list):
        for item in grabbed:
            p = Path(str(item))
            if p.suffix.lower() in IMAGE_EXTENSIONS and p.is_file():
                return load_image(p)
        return None
    try:
        out = io.BytesIO()
        grabbed.save(out, format="PNG")
        return image_from_bytes(out.getvalue(), "剪贴板图片.png")
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

def is_image_path(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTENSIONS


def is_text_path(path: str | Path) -> bool:
    suffix = Path(path).suffix.lower()
    return suffix in TEXT_EXTENSIONS or suffix == ""


def read_text_attachment(path: str | Path, limit: int = 20000) -> str:
    from .books import decode_bytes

    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        return f"（无法读取文件：{exc}）"
    text = decode_bytes(raw)
    if len(text) > limit:
        text = text[:limit] + f"\n…（文件较长，仅截取前 {limit} 字）"
    return text


def describe_attachment(att: Attachment) -> str:
    """A compact label used in the transcript."""
    if att.is_image:
        dims = f" {att.width}×{att.height}" if att.width else ""
        extra = f" · OCR {len(att.ocr_text)} 字" if att.ocr_text else ""
        return f"🖼 {att.name or '图片'}{dims}{extra}"
    return f"📄 {att.name or Path(att.path).name}"


def mime_for(path: str | Path) -> str:
    return mimetypes.guess_type(str(path))[0] or "application/octet-stream"
