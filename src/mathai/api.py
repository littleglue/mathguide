"""DeepSeek API client (OpenAI-compatible Chat Completions + OCR tools).

Standard library only — the packaged exe therefore has no hidden network
dependencies. Streaming uses ``stream=True`` and parses SSE ``data:`` lines.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from typing import Callable, Iterable

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"


class ApiError(Exception):
    def __init__(self, message: str, retryable: bool = False, status: int | None = None) -> None:
        super().__init__(message)
        self.retryable = retryable
        self.status = status


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


def chat_url(base_url: str) -> str:
    base = (base_url or DEFAULT_BASE_URL).strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return f"{base}/chat/completions"


def _extract_error(detail: str) -> str:
    if not detail:
        return ""
    try:
        obj = json.loads(detail)
    except json.JSONDecodeError:
        return detail[:400]
    if isinstance(obj, dict):
        err = obj.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if obj.get("message"):
            return str(obj["message"])
    return detail[:400]


def _open(url: str, api_key: str, payload: dict, timeout: float):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if payload.get("stream") else "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    return urllib.request.urlopen(req, timeout=timeout)


def _content_of(data: dict) -> str:
    try:
        choices = data.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):
            return "".join(
                (item.get("text") or "") if isinstance(item, dict) else str(item)
                for item in content
            )
        return str(content)
    except (AttributeError, IndexError, TypeError):
        return ""


def complete(
    *,
    api_key: str,
    base_url: str,
    model: str,
    messages: list[dict],
    temperature: float = 0.3,
    max_tokens: int = 8192,
    timeout: float = 180.0,
    stream: bool = False,
    on_delta: Callable[[str], None] | None = None,
    retries: int = 2,
) -> tuple[str, Usage]:
    """Call chat completions. With ``stream`` the deltas are fed to on_delta."""
    if not api_key:
        raise ApiError("未配置 API Key：请在「设置」中填写 DeepSeek API Key。", retryable=False)
    url = chat_url(base_url)
    payload = {
        "model": model,
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "stream": bool(stream),
    }
    last: ApiError | None = None
    for attempt in range(retries + 1):
        try:
            if stream:
                return _stream_call(url, api_key, payload, timeout, on_delta)
            with _open(url, api_key, payload, timeout) as resp:
                body = resp.read().decode("utf-8", "replace")
            data = json.loads(body)
            if isinstance(data.get("error"), dict):
                raise ApiError(str(data["error"].get("message") or "接口返回错误"), retryable=False)
            text = _content_of(data)
            usage = data.get("usage") or {}
            if not text.strip():
                raise ApiError("模型返回了空内容，请重试或换个问法。", retryable=True)
            return text, Usage(
                int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0),
                int(usage.get("total_tokens") or 0),
            )
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                pass
            status = exc.code
            last = ApiError(
                _extract_error(detail) or f"HTTP {status}",
                retryable=(status == 429 or status >= 500),
                status=status,
            )
        except urllib.error.URLError as exc:
            last = ApiError(f"网络错误：{exc.reason}", retryable=True)
        except TimeoutError:
            last = ApiError(f"请求超时（>{timeout:.0f}s）", retryable=True)
        except json.JSONDecodeError:
            last = ApiError("接口返回不是有效 JSON", retryable=False)
        if last is None or not last.retryable or attempt >= retries:
            raise last or ApiError("未知错误")
        time.sleep(min(20.0, 2.0 ** attempt))
    raise last or ApiError("未知错误")


def _stream_call(
    url: str,
    api_key: str,
    payload: dict,
    timeout: float,
    on_delta: Callable[[str], None] | None,
) -> tuple[str, Usage]:
    parts: list[str] = []
    usage = Usage()
    try:
        with _open(url, api_key, payload, timeout) as resp:
            while True:
                raw = resp.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line or not line.startswith("data:"):
                    continue
                chunk = line[5:].strip()
                if chunk == "[DONE]":
                    break
                try:
                    obj = json.loads(chunk)
                except json.JSONDecodeError:
                    continue
                if isinstance(obj.get("error"), dict):
                    raise ApiError(str(obj["error"].get("message") or "流式返回错误"))
                u = obj.get("usage")
                if isinstance(u, dict):
                    usage = Usage(
                        int(u.get("prompt_tokens") or 0),
                        int(u.get("completion_tokens") or 0),
                        int(u.get("total_tokens") or 0),
                    )
                for choice in obj.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("content") or ""
                    if piece:
                        parts.append(piece)
                        if on_delta is not None:
                            on_delta(piece)
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        raise ApiError(
            _extract_error(detail) or f"HTTP {exc.code}",
            retryable=(exc.code == 429 or exc.code >= 500),
            status=exc.code,
        ) from None
    except urllib.error.URLError as exc:
        raise ApiError(f"网络错误：{exc.reason}", retryable=True) from None
    except TimeoutError:
        raise ApiError("请求超时，请稍后重试。", retryable=True) from None
    text = "".join(parts)
    if not text.strip():
        raise ApiError("模型返回了空内容，请重试。", retryable=True)
    return text, usage


def ping(api_key: str, base_url: str, model: str, timeout: float = 60.0) -> tuple[bool, str]:
    if not api_key:
        return False, "未配置 API Key"
    try:
        complete(
            api_key=api_key,
            base_url=base_url,
            model=model,
            messages=[{"role": "user", "content": "回答一个字：好"}],
            max_tokens=4,
            timeout=timeout,
            stream=False,
            retries=0,
        )
        return True, f"连接成功（模型：{model}）"
    except ApiError as exc:
        return False, str(exc)


def get_balance(api_key: str, base_url: str, timeout: float = 30.0) -> tuple[bool, str]:
    if not api_key:
        return False, "未配置 API Key"
    url = f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/user/balance"
    req = urllib.request.Request(
        url, method="GET", headers={"Authorization": f"Bearer {api_key}"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        return False, _extract_error(detail) or f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError) as exc:
        return False, f"网络错误：{exc}"
    except json.JSONDecodeError:
        return False, "返回内容不是有效 JSON"
    infos = data.get("balance_infos") or []
    if not infos:
        return True, f"可用：{data.get('is_available', '?')}"
    return True, "余额：" + "，".join(
        f"{i.get('total_balance', '').strip()} {i.get('currency', '').strip()}".strip()
        for i in infos
    )


# ---------------------------------------------------------------------------
# OCR (scanned book pages)
# ---------------------------------------------------------------------------

_OCR_TAG_RE = re.compile(r"<[｜|]/?(?:ref|box)[｜|]>", re.IGNORECASE)
_OCR_BOX_COORD_RE = re.compile(r"\[\[\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*\]\]")


def strip_ocr_markup(text: str) -> str:
    if not text:
        return ""
    text = _OCR_TAG_RE.sub("", text)
    text = _OCR_BOX_COORD_RE.sub("", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def ocr_image(
    png_bytes: bytes,
    *,
    api_key: str,
    base_url: str,
    purpose: str = "text_recognition",
    timeout: float = 120.0,
    retries: int = 1,
) -> str:
    """OCR one page image; returns plain text (LaTeX kept inline)."""
    if not api_key:
        raise ApiError("未配置 API Key，无法识别扫描页。", retryable=False)
    boundary = "----mathguide" + uuid.uuid4().hex
    body = (
        (
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"purpose\"\r\n\r\n"
            f"{purpose}\r\n"
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
            f"filename=\"page.png\"\r\nContent-Type: image/png\r\n\r\n"
        ).encode("utf-8")
        + png_bytes
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )
    url = f"{(base_url or DEFAULT_BASE_URL).rstrip('/')}/v1/tools/ocr"
    last: ApiError | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url,
            data=body,
            method="POST",
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Authorization": f"Bearer {api_key}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            pages = data.get("pages") or []
            text = pages[0].get("text", "") if pages else ""
            return strip_ocr_markup(text)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                pass
            last = ApiError(
                _extract_error(detail) or f"OCR HTTP {exc.code}",
                retryable=(exc.code == 429 or exc.code >= 500),
                status=exc.code,
            )
            if not last.retryable or attempt >= retries:
                raise last from None
        except (urllib.error.URLError, TimeoutError) as exc:
            last = ApiError(f"OCR 网络错误：{exc}", retryable=True)
            if attempt >= retries:
                raise last from None
        except json.JSONDecodeError:
            raise ApiError("OCR 返回不是有效 JSON", retryable=False) from None
        time.sleep(min(10.0, 2.0 ** attempt))
    raise last or ApiError("OCR 失败")
