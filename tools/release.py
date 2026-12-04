#!/usr/bin/env python3
"""一键发布：建仓 → 发布源码 → 构建 exe → 创建 Release → 上传更新清单。

用法（在项目根目录）::

    python tools/release.py                 # 交互输入 PAT，完整发布
    python tools/release.py --dry-run       # 只检查 token/仓库/构建，不上传
    python tools/release.py --bump 1.2.0    # 先改版本号（三处同步）再发布
    python tools/release.py --skip-source   # 只构建并发布 Release（源码不变）
    python tools/release.py --repo owner/name --notes "修复 xxx"

PAT 只存在于本进程内存：不写入配置、日志、git remote 或任何文件。
建议使用仅含 `repo` 权限、7 天过期的 fine-grained token。

发布产物（Release 资产）：
    AI数学助手.exe      主程序
    latest.json         自动更新清单（客户端默认读取 releases/latest/download/latest.json）
    SHA256SUMS.txt      校验和文本
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PKG_INIT = SRC / "mathai" / "__init__.py"
DIST = ROOT / "dist"
SPEC = ROOT / "build" / "mathguide.spec"
EXE_NAME = "AI数学助手.exe"

# Make Chinese output readable in a Windows console (which defaults to GBK).
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        pass

API = os.environ.get("MATHGUIDE_GITHUB_API", "https://api.github.com")
UA = "MathGuide-release-script"
DEBUG_HTTP = False


def _debug(message: str) -> None:
    if DEBUG_HTTP:
        print(f"    [http] {message}", file=sys.stderr, flush=True)

EXCLUDE_DIRS = {
    "dist", "build", ".git", ".venv", "__pycache__", "_work", "data", "node_modules",
    ".pytest_cache", ".mypy_cache",
}
EXCLUDE_NAMES = {
    "mathguide.db", "mathguide.db-wal", "mathguide.db-shm", "config.json",
    "update_state.json", "mathguide.log",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".db", ".db-wal", ".db-shm", ".log", ".part", ".old"}
EXCLUDE_PREFIXES = ("apply_update", "new-AI")
MAX_BLOB = 90 * 1024 * 1024


# ---------------------------------------------------------------------------
# HTTP / GitHub
# ---------------------------------------------------------------------------

class GitHubError(Exception):
    def __init__(self, message: str, status: int = 0) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class User:
    login: str


class GitHub:
    def __init__(self, token: str, owner: str = "", repo: str = "") -> None:
        self.token = token.strip()
        self.owner = owner
        self.repo = repo

    def bind(self, owner: str, repo: str) -> "GitHub":
        self.owner = owner
        self.repo = repo
        return self

    def _repo(self) -> str:
        return f"/repos/{self.owner}/{self.repo}"

    def _request(self, method: str, path_or_url: str, body: bytes | None = None,
                 headers: dict | None = None) -> tuple[bytes, dict]:
        url = path_or_url if path_or_url.startswith("https://") else API + path_or_url
        hdrs = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": UA,
        }
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, data=body, method=method, headers=hdrs)
        _debug(f"{method} {url} body={len(body or b'')}B")
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                _debug(f"{method} {url} -> {resp.status}")
                return resp.read(), dict(resp.headers)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                pass
            message = detail
            try:
                obj = json.loads(detail)
                message = obj.get("message") or detail
            except Exception:  # noqa: BLE001
                pass
            _debug(f"{method} {url} -> HTTP {exc.code}: {message[:200]}")
            raise GitHubError(f"HTTP {exc.code}: {message[:400]}", status=exc.code) from None
        except urllib.error.URLError as exc:
            raise GitHubError(f"网络错误：{getattr(exc, 'reason', exc)}") from None

    def _json(self, method: str, path: str, payload: dict | None = None) -> dict | list:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        raw, _ = self._request(method, path, body, headers={"Content-Type": "application/json"})
        return json.loads(raw.decode("utf-8", "replace"))

    def me(self) -> User:
        data = self._json("GET", "/user")
        if not isinstance(data, dict) or not data.get("login"):
            raise GitHubError("无法读取 GitHub 账号信息（token 是否有效？）")
        return User(login=str(data["login"]))

    def repo_info(self, owner: str, repo: str) -> dict | None:
        try:
            data = self._json("GET", f"/repos/{owner}/{repo}")
        except GitHubError as exc:
            if exc.status == 404:
                return None
            raise
        return data if isinstance(data, dict) else None

    def create_repo(self, owner: str, name: str, description: str = "") -> dict:
        payload = {
            "name": name,
            "description": description or "AI 数学助手：先思路后解答 + 本地资料库 + 题库",
            "private": False,
            "has_issues": True,
            "has_wiki": False,
            "has_projects": False,
            "auto_init": False,
        }
        me = self.me()
        if me.login.lower() == owner.lower():
            return self._json("POST", "/user/repos", payload)  # type: ignore[return-value]
        return self._json("POST", f"/orgs/{owner}/repos", payload)  # type: ignore[return-value]

    def update_repo(self, description: str) -> None:
        try:
            self._json("PATCH", self._repo(), {"description": description})
        except GitHubError:
            pass

    def set_topics(self, topics: list[str]) -> None:
        try:
            self._request(
                "PUT", f"{self._repo()}/topics",
                json.dumps({"names": topics}).encode("utf-8"),
                headers={"Content-Type": "application/json",
                         "Accept": "application/vnd.github.mercy-preview+json"},
            )
        except GitHubError:
            pass

    # -- git data --------------------------------------------------------
    def create_blob(self, content: bytes) -> str:
        data = self._json("POST", f"{self._repo()}/git/blobs",
                          {"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"})
        return str(data["sha"])

    def init_empty_repo(self, readme: bytes) -> str:
        """Create the very first commit of an empty repository.

        GitHub's Git Data API answers 409 "Git Repository is empty" for
        ``POST /git/blobs`` on a repo without commits, so the root commit has
        to be made through the Contents API (PUT /contents/README.md). That
        call also creates the branch, after which blobs/trees/commits work.
        Returns the new commit sha.
        """
        payload = {
            "message": "chore: initial import",
            "content": base64.b64encode(readme).decode("ascii"),
            "branch": "main",
        }
        data = self._request(
            "PUT", f"{self._repo()}/contents/README.md",
            json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        try:
            obj = json.loads(data[0].decode("utf-8", "replace"))
            return str((obj.get("commit") or {}).get("sha") or "")
        except Exception:  # noqa: BLE001
            return ""

    def create_tree(self, files: dict[str, str], base_tree: str | None = None) -> str:
        entries = [{"path": path, "mode": "100644", "type": "blob", "sha": sha}
                   for path, sha in files.items()]
        payload: dict = {"tree": entries}
        if base_tree:
            payload["base_tree"] = base_tree
        return str(self._json("POST", f"{self._repo()}/git/trees", payload)["sha"])

    def latest_commit(self) -> dict | None:
        """Head commit of main, or None when the repository is empty.

        GitHub answers 409 ("Git Repository is empty") for a brand-new repo
        created without ``auto_init`` — that must be treated as "no commits".
        """
        try:
            data = self._json("GET", f"{self._repo()}/commits/main")
        except GitHubError as exc:
            if exc.status in (404, 409):
                print(f"  仓库尚无可读的 main 提交（HTTP {exc.status}），按空仓库处理")
                return None
            raise
        return data if isinstance(data, dict) else None

    def head_sha(self) -> str:
        """Resolve the main branch head through the refs API (empty string if none)."""
        for path in (f"{self._repo()}/git/refs/heads/main",
                     f"{self._repo()}/git/ref/heads/main"):
            try:
                data = self._json("GET", path)
            except GitHubError:
                continue
            if isinstance(data, dict):
                obj = data.get("object") or {}
                if isinstance(obj, dict) and obj.get("sha"):
                    return str(obj["sha"])
        return ""

    def create_commit(self, message: str, tree: str, parents: list[str]) -> str:
        payload: dict = {"message": message, "tree": tree}
        if parents:
            payload["parents"] = parents
        return str(self._json("POST", f"{self._repo()}/git/commits", payload)["sha"])

    def set_main_ref(self, commit: str, exists: bool) -> None:
        if exists:
            self._json("PATCH", f"{self._repo()}/git/refs/heads/main", {"sha": commit, "force": True})
        else:
            self._json("POST", f"{self._repo()}/git/refs",
                       {"ref": "refs/heads/main", "sha": commit})

    # -- releases ---------------------------------------------------------
    def release_by_tag(self, tag: str) -> dict | None:
        try:
            data = self._json("GET", f"{self._repo()}/releases/tags/{tag}")
        except GitHubError as exc:
            if exc.status == 404:
                return None
            raise
        return data if isinstance(data, dict) else None

    def create_release(self, tag: str, name: str, body: str, prerelease: bool) -> dict:
        return self._json(  # type: ignore[return-value]
            "POST", f"{self._repo()}/releases",
            {"tag_name": tag, "name": name, "body": body, "draft": False,
             "prerelease": prerelease, "generate_release_notes": False},
        )

    def list_assets(self, release_id: int) -> list[dict]:
        data = self._json("GET", f"{self._repo()}/releases/{release_id}/assets")
        return data if isinstance(data, list) else []

    def delete_asset(self, asset_id: int) -> None:
        try:
            self._request("DELETE", f"{self._repo()}/releases/assets/{asset_id}")
        except GitHubError as exc:
            if exc.status != 404:
                raise

    def upload_asset(self, upload_url: str, path: Path, name: str) -> dict:
        base = upload_url.split("{", 1)[0]
        url = f"{base}?{urllib.parse.urlencode({'name': name})}"
        raw, _ = self._request(
            "POST", url, path.read_bytes(), headers={"Content-Type": "application/octet-stream"}
        )
        return json.loads(raw.decode("utf-8", "replace"))

    def put_file(self, path: str, content: bytes, message: str) -> None:
        """Create/update a text file on the default branch (Contents API)."""
        sha = ""
        try:
            existing = self._json("GET", f"{self._repo()}/contents/{urllib.parse.quote(path)}")
            if isinstance(existing, dict):
                sha = str(existing.get("sha") or "")
        except GitHubError as exc:
            if exc.status != 404:
                raise
        payload = {
            "message": message,
            "content": base64.b64encode(content).decode("ascii"),
            "branch": "main",
        }
        if sha:
            payload["sha"] = sha
        self._request("PUT", f"{self._repo()}/contents/{urllib.parse.quote(path)}",
                      json.dumps(payload).encode("utf-8"),
                      headers={"Content-Type": "application/json"})


# ---------------------------------------------------------------------------
# Source publishing
# ---------------------------------------------------------------------------

def iter_source_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if set(rel.parts) & EXCLUDE_DIRS:
            continue
        if any(part.startswith(".") and part not in (".github",) for part in rel.parts[:-1]):
            continue
        if rel.name in EXCLUDE_NAMES or rel.name.startswith(EXCLUDE_PREFIXES):
            continue
        if rel.suffix.lower() in EXCLUDE_SUFFIXES:
            continue
        if path.stat().st_size > MAX_BLOB:
            print(f"  ! 跳过超大文件：{rel.as_posix()}")
            continue
        files.append(path)
    files.sort(key=lambda p: p.relative_to(ROOT).as_posix())
    return files


def publish_source(api: GitHub, message: str) -> str:
    files = iter_source_files()
    total = sum(f.stat().st_size for f in files)
    print(f"  项目根目录：{ROOT}")
    print(f"  准备发布 {len(files)} 个文件（{total / 1024:.0f} KB）…")
    if not files:
        raise GitHubError("没有找到任何源码文件（项目根目录不对？）")
    latest = api.latest_commit()
    if latest is None:
        # An empty repository rejects POST /git/blobs with HTTP 409, so the
        # root commit must go through the Contents API first.
        readme_path = ROOT / "README.md"
        readme = readme_path.read_bytes() if readme_path.is_file() else (
            "# mathguide\n\nAI 数学助手：先思路后解答 + 本地资料库 + 题库。\n".encode("utf-8")
        )
        print("  空仓库：先用 Contents API 创建根提交（README.md）…")
        sha = api.init_empty_repo(readme)
        print(f"  根提交已创建：{sha[:10] or '(unknown)'}")
        latest = api.latest_commit()
        if latest is None:
            raise GitHubError(
                "仓库初始化后仍读不到 main 提交。请到 GitHub 仓库页面确认分支是否为 main，"
                "以及 token 是否有 Contents 写入权限。", 409
            )
    base_tree = latest["commit"]["tree"]["sha"] if latest else None
    print(f"  基线提交：{latest['sha'][:10]}（增量更新，保留远端已有文件）")
    tree_files: dict[str, str] = {}
    for index, path in enumerate(files, 1):
        rel = path.relative_to(ROOT).as_posix()
        tree_files[rel] = api.create_blob(path.read_bytes())
        if index % 20 == 0 or index == len(files):
            print(f"    uploaded {index}/{len(files)}")
    tree_sha = api.create_tree(tree_files, base_tree=base_tree)
    parents = [latest["sha"]]
    try:
        commit = api.create_commit(message, tree_sha, parents)
    except GitHubError as exc:
        if exc.status == 409:
            raise GitHubError(
                "创建提交被拒绝（HTTP 409）。可能原因：token 缺少 Contents 写入权限、"
                "仓库处于只读/归档状态，或 main 分支不可读。", 409
            ) from None
        raise
    api.set_main_ref(commit, exists=True)
    print(f"  源码已发布：commit {commit[:10]}")
    return commit


# ---------------------------------------------------------------------------
# Build / version
# ---------------------------------------------------------------------------

def find_python() -> Path:
    venv = ROOT / ".venv" / "Scripts" / "python.exe"
    return venv if venv.is_file() else Path(sys.executable)


def build_exe(skip: bool) -> Path:
    exe = DIST / EXE_NAME
    if skip:
        if not exe.is_file():
            raise SystemExit(f"--skip-build 但找不到 {exe}")
        print(f"  复用已有构建：{exe}")
        return exe
    python = find_python()
    print(f"  构建：{python.name} -m PyInstaller --clean --noconfirm build/mathguide.spec")
    proc = subprocess.run(
        [str(python), "-m", "PyInstaller", "--clean", "--noconfirm",
         "--distpath", str(DIST), "--workpath", str(ROOT / "build" / "_work"), str(SPEC)],
        cwd=str(ROOT),
    )
    if proc.returncode != 0:
        raise SystemExit(f"PyInstaller 失败（exit {proc.returncode}）")
    if not exe.is_file():
        raise SystemExit(f"构建结束但找不到 {exe}")
    return exe


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_version() -> str:
    text = PKG_INIT.read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not match:
        raise SystemExit(f"无法从 {PKG_INIT} 读取 __version__")
    return match.group(1)


def bump_version(new_version: str) -> None:
    new_version = new_version.strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.\-]+)?", new_version):
        raise SystemExit("版本号格式应为 1.2.3 或 1.2.3-beta.1")
    text = PKG_INIT.read_text(encoding="utf-8")
    PKG_INIT.write_text(
        re.sub(r'__version__\s*=\s*"[^"]+"', f'__version__ = "{new_version}"', text, count=1),
        encoding="utf-8",
    )
    pyproject = ROOT / "pyproject.toml"
    if pyproject.is_file():
        content = pyproject.read_text(encoding="utf-8")
        pyproject.write_text(
            re.sub(r'(?m)^version\s*=\s*"[^"]+"', f'version = "{new_version}"', content, count=1),
            encoding="utf-8",
        )
    version_file = ROOT / "build" / "version_gui.txt"
    if version_file.is_file():
        content = version_file.read_text(encoding="utf-8")
        nums = [int(x) for x in new_version.split("-")[0].split(".")]
        while len(nums) < 4:
            nums.append(0)
        quad = f"({nums[0]}, {nums[1]}, {nums[2]}, {nums[3]})"
        content = re.sub(r"filevers=\(\d+, \d+, \d+, \d+\)", "filevers=" + quad, content)
        content = re.sub(r"prodvers=\(\d+, \d+, \d+, \d+\)", "prodvers=" + quad, content)
        content = re.sub(r"StringStruct\('FileVersion', '[^']+'\)",
                         "StringStruct('FileVersion', '" + new_version + "')", content)
        content = re.sub(r"StringStruct\('ProductVersion', '[^']+'\)",
                         "StringStruct('ProductVersion', '" + new_version + "')", content)
        version_file.write_text(content, encoding="utf-8")
        print(f"  version_gui.txt → {new_version}")
    print(f"版本号已更新为 {new_version}（__init__.py / pyproject.toml / version_gui.txt）")


def write_github_owner(owner: str, repo: str) -> bool:
    """Persist the repository coordinates so the built exe knows its own URL."""
    text = PKG_INIT.read_text(encoding="utf-8")
    updated = re.sub(r'(?m)^GITHUB_OWNER = ".*"$', f'GITHUB_OWNER = "{owner}"', text, count=1)
    updated = re.sub(r'(?m)^GITHUB_REPO = ".*"$', f'GITHUB_REPO = "{repo}"', updated, count=1)
    if updated == text:
        return False
    PKG_INIT.write_text(updated, encoding="utf-8")
    print(f"__init__.py: GITHUB_OWNER={owner!r}, GITHUB_REPO={repo!r}")
    return True


def build_manifest(version: str, exe: Path, download_url: str, notes: str,
                   prerelease: bool = False) -> dict:
    return {
        "version": version,
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "url": download_url,
        "sha256": sha256_of(exe),
        "size": exe.stat().st_size,
        "notes": notes or f"v{version}",
        "min_version": "1.0.0",
        "force": False,
        "prerelease": prerelease,
    }


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def _looks_like_pat(token: str) -> bool:
    """Reject obviously wrong values before hitting the API."""
    if not token:
        return False
    if len(token) < 20:
        return False
    return token.startswith(("ghp_", "github_pat_", "gho_", "ghu_", "ghs_", "ghr_"))


# Windows PowerShell 5.1 mangles UTF-8 Chinese that it passes on the command
# line (``-Notes "中文"``) into mojibake. Refuse to publish such a manifest.
MOJIBAKE_MARKERS = ("鏁板", "鍔", "鈥", "锛?", "\ufffd")


def looks_mojibake(text: str) -> bool:
    return any(marker in (text or "") for marker in MOJIBAKE_MARKERS)


def load_notes(args: argparse.Namespace) -> str:
    """Release notes from ``--notes`` or ``--notes-file`` (UTF-8)."""
    inline = (getattr(args, "notes", "") or "").strip()
    path = (getattr(args, "notes_file", "") or "").strip()
    if path:
        file = Path(path)
        if not file.is_file():
            raise SystemExit(f"找不到发布说明文件：{path}")
        text = file.read_text(encoding="utf-8-sig").strip()
        if inline:
            text = inline + "\n\n" + text
        return text
    return inline


def prompt_token(args: argparse.Namespace) -> str:
    if getattr(args, "token_env", ""):
        token = os.environ.get(args.token_env, "").strip()
        if token:
            print(f"  使用环境变量 {args.token_env} 中的 token（长度 {len(token)}）")
            return token
    if args.token_file:
        path = Path(args.token_file)
        if not path.is_file():
            raise SystemExit(f"找不到 token 文件：{path}")
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    if not sys.stdin.isatty():
        raise SystemExit(
            "非交互环境：请用 --token-env 指定存放 PAT 的环境变量（如 --token-env GITHUB_TOKEN），"
            "或在控制台窗口直接运行。"
        )
    print("\n需要一个 GitHub Personal Access Token（仅本进程内存使用，不会写盘）。")
    print("  创建：https://github.com/settings/tokens （勾选 repo；"
          "或 fine-grained token 的 Contents + Releases 读写权限）")
    import getpass

    token = getpass.getpass("  PAT（输入时不显示）: ").strip()
    if not token:
        raise SystemExit("未输入 token，已退出。")
    if not _looks_like_pat(token):
        print(
            f"  ! 输入的 token 长度 {len(token)}，看起来不像 GitHub PAT"
            "（通常以 ghp_ 或 github_pat_ 开头，长度 40+）。"
        )
        print("    继续尝试；如果返回 401，请重新生成 token。")
    return token


def ensure_repo(api: GitHub, owner: str, name: str) -> bool:
    info = api.repo_info(owner, name)
    if info is not None:
        print(f"  仓库已存在：{info.get('html_url')}")
        branch = str(info.get("default_branch") or "main")
        if branch != "main":
            print(f"  ! 默认分支是 {branch}，脚本仍按 main 推送（GitHub 允许创建 main 分支）")
        return True
    print(f"  仓库 {owner}/{name} 不存在，正在创建（public）…")
    created = api.create_repo(owner, name)
    print(f"  已创建：{created.get('html_url')}")
    return False


def verify_token(api: GitHub) -> int:
    """Only validate the PAT (no writes): ``tools/release.py --verify-token``."""
    me = api.me()
    print(f"token 有效：@{me.login}")
    try:
        repos = api._json("GET", "/user/repos?per_page=1&sort=updated")  # type: ignore[attr-defined]
        if isinstance(repos, list) and repos:
            print(f"可访问仓库示例：{repos[0].get('full_name')}")
    except GitHubError:
        pass
    print("如果发布仍然 401，说明 token 在写入时被拒（权限/过期），请重新生成。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AI 数学助手一键发布")
    parser.add_argument("--repo", default="", help="owner/name，默认使用 token 对应账号 + mathguide")
    parser.add_argument("--bump", default="", help="发布前把版本号改成这个值，如 1.2.0")
    parser.add_argument("--notes", default="", help="Release 说明（默认自动生成）")
    parser.add_argument("--notes-file", default="", help="从 UTF-8 文本文件读取 Release 说明（推荐 docs/CHANGELOG.md）")
    parser.add_argument("--dry-run", action="store_true", help="只检查 + 构建，不上传")
    parser.add_argument("--skip-source", action="store_true", help="不发布源码，只发 Release")
    parser.add_argument("--skip-build", action="store_true", help="复用 dist 下已有 exe")
    parser.add_argument("--token-file", default="", help="从文件读取 PAT（注意权限）")
    parser.add_argument("--token-env", default="GITHUB_TOKEN", help="从环境变量读取 PAT 的变量名")
    parser.add_argument("--prerelease", action="store_true", help="标记为预发布")
    parser.add_argument("--debug", action="store_true", help="打印每个 HTTP 请求与状态码")
    parser.add_argument("--verify-token", action="store_true",
                        help="只校验 PAT 是否有效（不做任何写入）")
    args = parser.parse_args(argv)
    global DEBUG_HTTP
    DEBUG_HTTP = bool(args.debug)

    print("== AI 数学助手 · 发布 ==")
    token = prompt_token(args)
    api = GitHub(token)
    if args.verify_token:
        try:
            return verify_token(api)
        except GitHubError as exc:
            if exc.status == 401:
                print("token 无效（HTTP 401 Bad credentials）。请重新生成 PAT。", file=sys.stderr)
                return 1
            raise
    try:
        me = api.me()
    except GitHubError as exc:
        if exc.status == 401:
            raise SystemExit(
                "GitHub 拒绝了这个 token（HTTP 401 Bad credentials）。\n"
                "常见原因与处理：\n"
                "  1. token 已过期/被撤销 → 重新生成：https://github.com/settings/tokens\n"
                "  2. 复制时多了空格、少了几位，或粘贴成了别的字符 → 重新复制完整 token\n"
                "  3. classic token 没勾选 repo；fine-grained token 没选仓库或没给 Contents/Releases 写权限\n"
                "  4. 如果用了 --token-env，确认环境变量里不是旧 token（本机当前用的是 "
                f"{args.token_env or 'GITHUB_TOKEN'}）\n"
                "也可以改用交互输入：清空环境变量后重跑 .\\build\\release.cmd"
            ) from None
        raise
    print(f"已登录：@{me.login}")
    if args.repo:
        owner, _, name = args.repo.partition("/")
        owner, name = (owner or me.login), (name or "mathguide")
    else:
        owner, name = me.login, "mathguide"
    api.bind(owner, name)
    print(f"目标仓库：{owner}/{name}")

    existed = ensure_repo(api, owner, name)
    _ = existed  # branch state is only informational
    api.update_repo("AI 数学助手：先思路后解答 + 本地资料库 + 题库（Windows 桌面版）")
    api.set_topics(["math", "ai", "deepseek", "tkinter", "education", "desktop-app"])

    version = read_version()
    if args.bump:
        bump_version(args.bump)
        version = read_version()
    print(f"版本：v{version}")
    write_github_owner(owner, name)

    if args.skip_source:
        print("-- 跳过源码发布 --")
    elif args.dry_run:
        print("-- dry-run：跳过源码发布 --")
    else:
        print("-- 发布源码 --")
        publish_source(api, f"release: v{version}")

    print("-- 构建 exe --")
    exe = build_exe(args.skip_build)
    digest = sha256_of(exe)
    size = exe.stat().st_size
    print(f"  {exe.name}: {size / 1048576:.1f} MB, sha256={digest[:16]}…")

    tag = f"v{version}"
    asset_url = (f"https://github.com/{owner}/{name}/releases/download/{tag}/"
                 f"{urllib.parse.quote(EXE_NAME)}")
    notes = load_notes(args) or (
        f"AI 数学助手 v{version}\n\n"
        f"- 构建时间：{time.strftime('%Y-%m-%d %H:%M')}\n"
        f"- SHA256：{digest}\n"
        f"- 自动更新：客户端每次启动检查此 Release，校验通过后替换程序本体。"
    )
    if looks_mojibake(notes):
        raise SystemExit(
            "发布说明看起来是乱码（编码错误），已中止发布。\n"
            "请改用 --notes-file docs/CHANGELOG.md（UTF-8），不要用 PowerShell 参数传中文。"
        )
    manifest = build_manifest(version, exe, asset_url, notes, prerelease=args.prerelease)
    DIST.mkdir(parents=True, exist_ok=True)
    manifest_path = DIST / "latest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    sums_path = DIST / "SHA256SUMS.txt"
    sums_path.write_text(f"{digest}  {EXE_NAME}\n", encoding="utf-8")
    print(f"-- 已生成 {manifest_path.name} / {sums_path.name} --")

    if args.dry_run:
        print("\n[dry-run] 构建与清单完成，未上传。")
        print(f"  预期 Release: {tag} -> {asset_url}")
        return 0

    print("-- 创建/更新 Release --")
    release = api.release_by_tag(tag)
    if release is None:
        release = api.create_release(tag, f"AI 数学助手 v{version}", notes,
                                     prerelease=args.prerelease)
        print(f"  已创建 Release: {release.get('html_url')}")
    else:
        print(f"  Release 已存在，覆盖资产：{release.get('html_url')}")
    release_id = int(release["id"])
    upload_url = str(release["upload_url"])

    existing = {a.get("name"): a.get("id") for a in api.list_assets(release_id)}
    for asset in (exe, manifest_path, sums_path):
        if asset.name in existing:
            print(f"  删除旧资产 {asset.name}")
            api.delete_asset(int(existing[asset.name]))
    for asset in (exe, manifest_path, sums_path):
        print(f"  上传 {asset.name}（{asset.stat().st_size / 1048576:.1f} MB）…")
        api.upload_asset(upload_url, asset, asset.name)

    try:
        api.put_file("latest.json", manifest_path.read_bytes(),
                     f"chore: update latest.json for {tag}")
        print("  已更新 main 分支 latest.json（备用地址）")
    except GitHubError as exc:
        print(f"  ! 更新 main/latest.json 失败（不影响 Release）：{exc}")

    print("\n== 完成 ==")
    print(f"仓库      : https://github.com/{owner}/{name}")
    print(f"Release   : https://github.com/{owner}/{name}/releases/tag/{tag}")
    print(f"更新清单  : https://github.com/{owner}/{name}/releases/latest/download/latest.json")
    print(f"下载地址  : {asset_url}")
    print("\n提示：首次发布后，可以把上面的“更新清单”地址填到 设置 → 版本与更新，")
    print("      或修改 src/mathai/__init__.py 的 DEFAULT_UPDATE_URL 后重新构建。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GitHubError as exc:
        print(f"\nGitHub 操作失败：{exc}", file=sys.stderr)
        raise SystemExit(2)
    except KeyboardInterrupt:
        print("\n已取消。", file=sys.stderr)
        raise SystemExit(130)
