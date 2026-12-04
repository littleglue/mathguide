"""Self-update for the packaged app.

The release flow publishes a small ``latest.json`` manifest next to the exe on
GitHub Releases::

    {"version": "1.2.3",
     "url": "https://github.com/<owner>/mathguide/releases/download/v1.2.3/AI数学助手.exe",
     "sha256": "...", "size": 49535270,
     "notes": "release notes", "published_at": "2026-12-03T10:00:00Z",
     "min_version": "1.0.0", "force": false}

Client behaviour:

* :func:`check_for_update` — download the manifest (24 h cache, ETag aware) and
  compare versions, never offering downgrades;
* :func:`download_update` — stream the exe to ``%TEMP%`` with progress and
  SHA-256 verification;
* :func:`apply_update` — write ``apply_update.bat`` that waits for this process
  to exit, swaps the exe (with a ``.old`` backup and rollback), restarts and
  removes itself.

Only HTTPS is accepted (``http://127.0.0.1`` / ``localhost`` is allowed so the
tests can use a local server).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import DEFAULT_UPDATE_URL, __version__

MANIFEST_TIMEOUT = 12.0
DOWNLOAD_TIMEOUT = 120.0
CACHE_SECONDS = 24 * 3600
USER_AGENT = f"MathGuide/{__version__} (+https://github.com)"


class UpdateError(Exception):
    """A user-presentable update failure."""

    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class UpdateInfo:
    version: str
    url: str
    sha256: str = ""
    size: int = 0
    notes: str = ""
    published_at: str = ""
    min_version: str = ""
    force: bool = False

    @property
    def human_size(self) -> str:
        if not self.size:
            return "未知大小"
        size = float(self.size)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{self.size} B"


@dataclass
class UpdateState:
    checked_at: float = 0.0
    etag: str = ""
    last_error: str = ""
    skipped_version: str = ""
    latest: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Version helpers
# ---------------------------------------------------------------------------

_VERSION_RE = re.compile(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+]([0-9A-Za-z.\-]+))?$")


def parse_version(text: str) -> tuple[int, int, int, str]:
    """``1.2.3`` -> ``(1, 2, 3, "")``; ``1.2.3-beta`` -> pre-release marker."""
    raw = (text or "").strip()
    match = _VERSION_RE.match(raw)
    if not match:
        return (0, 0, 0, "")
    major, minor, patch, pre = match.groups()
    return (int(major), int(minor or 0), int(patch or 0), pre or "")


def is_newer(candidate: str, current: str) -> bool:
    """True when ``candidate`` is strictly newer than ``current``."""
    cand = parse_version(candidate)
    cur = parse_version(current)
    if cand[:3] != cur[:3]:
        return cand[:3] > cur[:3]
    # Same numeric version: a release beats a pre-release ("1.0.0" > "1.0.0-rc1").
    if cand[3] == cur[3]:
        return False
    if not cand[3]:
        return True
    if not cur[3]:
        return False
    return cand[3] > cur[3]


# ---------------------------------------------------------------------------
# State / paths
# ---------------------------------------------------------------------------

def state_path() -> Path:
    from .config import data_dir

    return data_dir() / "update_state.json"


def load_state() -> UpdateState:
    path = state_path()
    if not path.is_file():
        return UpdateState()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return UpdateState()
    if not isinstance(data, dict):
        return UpdateState()
    state = UpdateState()
    try:
        state.checked_at = float(data.get("checked_at") or 0.0)
    except (TypeError, ValueError):
        state.checked_at = 0.0
    state.etag = str(data.get("etag") or "")
    state.last_error = str(data.get("last_error") or "")
    state.skipped_version = str(data.get("skipped_version") or "")
    latest = data.get("latest")
    state.latest = latest if isinstance(latest, dict) else {}
    return state


def save_state(state: UpdateState) -> None:
    path = state_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {
                    "checked_at": state.checked_at,
                    "etag": state.etag,
                    "last_error": state.last_error,
                    "skipped_version": state.skipped_version,
                    "latest": state.latest,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except OSError:
        pass


def default_manifest_url() -> str:
    return DEFAULT_UPDATE_URL


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def current_exe() -> Path:
    return Path(sys.executable).resolve()


def staging_dir() -> Path:
    base = Path(tempfile.gettempdir()) / "MathGuide-update"
    base.mkdir(parents=True, exist_ok=True)
    return base


# ---------------------------------------------------------------------------
# Manifest
# ---------------------------------------------------------------------------

def _check_url(url: str) -> None:
    lowered = (url or "").lower()
    if lowered.startswith("https://"):
        return
    if lowered.startswith(("http://127.0.0.1", "http://localhost")):
        return
    raise UpdateError("更新地址必须是 https（本地测试可用 127.0.0.1）。")


def _fetch_manifest(url: str, etag: str = "") -> tuple[dict, str]:
    _check_url(url)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=MANIFEST_TIMEOUT) as resp:
            body = resp.read(512 * 1024)
            new_etag = resp.headers.get("ETag", "")
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return {}, etag
        if exc.code == 404:
            raise UpdateError("没有找到更新清单（404），请检查仓库是否已发布 Release。") from None
        raise UpdateError(f"更新服务器返回 HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        raise UpdateError(f"无法连接更新服务器：{getattr(exc, 'reason', exc)}", retryable=True) from None
    except TimeoutError:
        raise UpdateError("检查更新超时，请稍后再试。", retryable=True) from None
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        raise UpdateError("更新清单不是有效的 JSON（可能被代理拦截或仓库配置错误）。") from None
    if not isinstance(data, dict):
        raise UpdateError("更新清单格式错误：顶层必须是对象。")
    return data, new_etag


def parse_manifest(data: dict) -> UpdateInfo:
    version = str(data.get("version") or "").strip()
    url = str(data.get("url") or data.get("download_url") or "").strip()
    if not version:
        raise UpdateError("更新清单缺少 version 字段。")
    if not url:
        raise UpdateError("更新清单缺少下载地址 url 字段。")
    try:
        size = int(data.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return UpdateInfo(
        version=version.lstrip("v"),
        url=url,
        sha256=str(data.get("sha256") or "").strip().lower(),
        size=max(0, size),
        notes=str(data.get("notes") or data.get("changelog") or "").strip(),
        published_at=str(data.get("published_at") or "").strip(),
        min_version=str(data.get("min_version") or "").strip(),
        force=bool(data.get("force")),
    )


def check_for_update(
    manifest_url: str = "",
    *,
    current: str = "",
    use_cache: bool = True,
    force: bool = False,
    on_result: Callable[["UpdateInfo | None"], None] | None = None,
) -> UpdateInfo | None:
    """Return the newer release (or ``None``); never raises for network issues.

    ``on_result`` receives the outcome asynchronously-safe callback style is not
    used here — callers run this in a worker thread and inspect the return or
    the raised :class:`UpdateError` via :class:`UpdateController`.
    """
    url = (manifest_url or "").strip() or default_manifest_url()
    if "OWNER" in url:
        raise UpdateError(
            "更新地址还是占位符：请先在「设置 → 版本与更新」里填写清单地址。", retryable=False
        )
    current = current or __version__
    state = load_state()
    if use_cache and not force and state.checked_at:
        if time.time() - state.checked_at < CACHE_SECONDS and state.latest:
            try:
                info = parse_manifest(state.latest)
            except UpdateError:
                info = None
            if info is not None:
                return _decide(info, current, state)
    data, etag = _fetch_manifest(url, etag=state.etag if use_cache else "")
    if not data:  # 304 Not Modified
        state.checked_at = time.time()
        save_state(state)
        return None
    info = parse_manifest(data)
    state.checked_at = time.time()
    state.etag = etag
    state.last_error = ""
    state.latest = data
    save_state(state)
    result = _decide(info, current, state)
    if on_result is not None:
        on_result(result)
    return result


def _decide(info: UpdateInfo, current: str, state: UpdateState) -> UpdateInfo | None:
    if not is_newer(info.version, current):
        return None
    if info.version == state.skipped_version:
        return None
    if info.min_version and is_newer(info.min_version, current):
        # The release requires a newer base than we have — still offer it, the
        # update is a full exe replacement anyway.
        info.force = True
    return info


# ---------------------------------------------------------------------------
# Download + verification
# ---------------------------------------------------------------------------

def sha256_of(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def download_update(
    info: UpdateInfo,
    *,
    progress: Callable[[int, int], None] | None = None,
    cancel: threading.Event | None = None,
    dest: Path | None = None,
) -> Path:
    """Download the installer payload, verify its SHA-256 and return the file."""
    _check_url(info.url)
    target = dest or (staging_dir() / f"AI数学助手-{info.version}.exe")
    part = target.with_suffix(".part")
    req = urllib.request.Request(info.url, headers={"User-Agent": USER_AGENT}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp:
            total = int(resp.headers.get("Content-Length") or info.size or 0)
            received = 0
            with open(part, "wb") as out:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise UpdateError("已取消下载。")
                    block = resp.read(1 << 16)
                    if not block:
                        break
                    out.write(block)
                    received += len(block)
                    if progress is not None:
                        progress(received, total)
    except urllib.error.HTTPError as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"下载失败：HTTP {exc.code}") from None
    except urllib.error.URLError as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"下载失败：{getattr(exc, 'reason', exc)}", retryable=True) from None
    except TimeoutError:
        part.unlink(missing_ok=True)
        raise UpdateError("下载超时。", retryable=True) from None
    if info.size and received and received != info.size:
        part.unlink(missing_ok=True)
        raise UpdateError(f"下载不完整（{received}/{info.size} 字节），请重试。", retryable=True)
    actual = sha256_of(part)
    if info.sha256 and actual != info.sha256:
        part.unlink(missing_ok=True)
        raise UpdateError("文件校验失败（SHA256 不匹配），已删除下载的文件。")
    os.replace(part, target)
    return target


# ---------------------------------------------------------------------------
# Apply update (Windows swap + restart)
# ---------------------------------------------------------------------------

def _bat_quote(path: str) -> str:
    return '"' + path.replace('"', "") + '"'


def build_apply_script(
    new_exe: Path, target_exe: Path, wait_pid: int, workdir: str = "", staging: Path | None = None
) -> str:
    """Generate the batch file that swaps the exe after this process exits."""
    staging = Path(staging) if staging else new_exe.parent
    log = staging / "apply_update.log"
    backup = Path(str(target_exe) + ".old")
    new_copy = staging / "new-AI数学助手.exe"
    lines = [
        "@echo off",
        "chcp 65001 >nul",
        f'set "TARGET={target_exe}"',
        f'set "NEW={new_copy}"',
        f'set "BACKUP={backup}"',
        f'set "LOG={log}"',
        f"rem wait for PID {wait_pid} to exit",
        "for /l %%i in (1,1,90) do (",
        f'  tasklist /FI "PID eq {wait_pid}" 2>nul | find /i "{wait_pid}" >nul || goto apply',
        "  ping -n 2 127.0.0.1 >nul",
        ")",
        'echo timeout waiting for the app to exit >> "%LOG%"',
        "exit /b 1",
        ":apply",
        "ping -n 3 127.0.0.1 >nul",
        'copy /y "%TARGET%" "%BACKUP%" >> "%LOG%" 2>&1',
        "set RETRY=0",
        ":retry",
        'copy /y "%NEW%" "%TARGET%" >> "%LOG%" 2>&1',
        "if not errorlevel 1 goto done",
        "set /a RETRY+=1",
        "if %RETRY% GEQ 20 goto rollback",
        "ping -n 2 127.0.0.1 >nul",
        "goto retry",
        ":rollback",
        'echo copy failed, restoring backup >> "%LOG%"',
        'copy /y "%BACKUP%" "%TARGET%" >> "%LOG%" 2>&1',
        "exit /b 2",
        ":done",
        'echo update applied >> "%LOG%"',
    ]
    if workdir:
        lines.append(f'cd /d "{workdir}"')
    lines.append('start "" "%TARGET%" --updated')
    lines.append('del "%~f0"')
    return "\r\n".join(lines) + "\r\n"


def apply_update(
    new_exe: Path,
    *,
    dry_run: bool = False,
    wait_pid: int | None = None,
    staging: Path | None = None,
    target: Path | None = None,
) -> Path:
    """Stage ``new_exe`` and start the swap helper; returns the helper path.

    ``target`` is only used by tests (replacing a copy instead of the running exe).
    """
    if not is_frozen() and not dry_run and target is None:
        raise UpdateError("开发模式（源码运行）不支持自更新，请直接运行打包后的 exe。")
    target = Path(target).resolve() if target else current_exe()
    if not target.exists():
        raise UpdateError(f"找不到当前程序：{target}")
    if not new_exe.is_file():
        raise UpdateError(f"找不到已下载的更新包：{new_exe}")
    staging = Path(staging) if staging else staging_dir()
    staging.mkdir(parents=True, exist_ok=True)
    staged = staging / "new-AI数学助手.exe"
    shutil.copy2(new_exe, staged)
    script = staging / "apply_update.bat"
    script.write_text(
        build_apply_script(
            staged, target, wait_pid or os.getpid(), workdir=str(Path.cwd()), staging=staging
        ),
        encoding="utf-8",
    )
    if dry_run:
        return script
    subprocess.Popen(
        ["cmd.exe", "/c", str(script)],
        cwd=str(staging),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return script


def cleanup_staging(keep: Path | None = None) -> None:
    """Remove old downloaded installers (keeps ``keep`` or the newest one)."""
    staging = staging_dir()
    files = sorted(staging.glob("AI数学助手-*.exe"), key=lambda p: p.stat().st_mtime, reverse=True)
    for index, item in enumerate(files):
        if keep is not None:
            if item == keep:
                continue
        elif index == 0:
            continue
        try:
            item.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Controller used by the GUI
# ---------------------------------------------------------------------------

class UpdateController:
    """Thread-based helper: check / download with callbacks on the Tk thread."""

    def __init__(self, post: Callable[[dict], None]) -> None:
        self.post = post
        self.state = "idle"
        self.info: UpdateInfo | None = None
        self.cancel = threading.Event()
        self.progress = (0, 0)
        self.last_error = ""

    def check_async(self, manifest_url: str, *, current: str = "", force: bool = False,
                    use_cache: bool = True) -> None:
        if self.state in ("checking", "downloading"):
            return
        self.state = "checking"
        self.post({"kind": "checking"})

        def work() -> None:
            try:
                info = check_for_update(
                    manifest_url, current=current or __version__, force=force,
                    use_cache=use_cache,
                )
                self.info = info
                self.state = "available" if info else "up-to-date"
                self.post({"kind": "checked", "info": info})
            except UpdateError as exc:
                self.state = "error"
                self.last_error = str(exc)
                self.post({"kind": "check_error", "message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self.state = "error"
                self.last_error = str(exc)
                self.post({"kind": "check_error", "message": f"检查更新失败：{exc}"})

        threading.Thread(target=work, name="update-check", daemon=True).start()

    def download_async(self) -> None:
        if not self.info or self.state == "downloading":
            return
        info = self.info
        self.state = "downloading"
        self.cancel.clear()
        self.progress = (0, info.size)
        self.post({"kind": "download_start", "info": info})

        def progress(received: int, total: int) -> None:
            self.progress = (received, total or info.size)
            self.post({"kind": "download_progress", "received": received, "total": total or info.size})

        def work() -> None:
            try:
                path = download_update(info, progress=progress, cancel=self.cancel)
                self.state = "ready"
                self.post({"kind": "download_done", "path": str(path), "info": info})
            except UpdateError as exc:
                self.state = "error"
                self.last_error = str(exc)
                self.post({"kind": "download_error", "message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                self.state = "error"
                self.last_error = str(exc)
                self.post({"kind": "download_error", "message": f"下载失败：{exc}"})

        threading.Thread(target=work, name="update-download", daemon=True).start()

    def cancel_download(self) -> None:
        if self.state == "downloading":
            self.cancel.set()
