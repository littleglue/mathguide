"""MathGuide — AI 数学助手（本地资料库 + 题库 + 先思路后解答）。"""

from __future__ import annotations

__version__ = "1.1.0"

APP_NAME = "MathGuide"
APP_TITLE = "AI 数学助手"
APP_SUBTITLE = "先思路 · 后解答 · 有据可依"

DEFAULT_BASE_URL = "https://api.deepseek.com"
DEFAULT_MODEL = "deepseek-chat"

# GitHub 仓库（发布脚本 tools/release.py 首次运行后会把下面的占位符替换成实际
# 的 owner/repo；也可以在「设置 → 版本与更新」里手动填写清单地址）。
GITHUB_OWNER = "littleglue"
GITHUB_REPO = "mathguide"

# 客户端默认读取的更新清单地址（GitHub Releases 的 latest 资产）。
DEFAULT_UPDATE_URL = (
    "https://github.com/{owner}/{repo}/releases/latest/download/latest.json"
).format(owner=GITHUB_OWNER or "OWNER", repo=GITHUB_REPO)

HOMEPAGE_URL = (
    f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}" if GITHUB_OWNER else ""
)
