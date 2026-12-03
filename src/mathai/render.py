"""Turn model output (Markdown + LaTeX) into readable text + styled spans.

The Tkinter text widget cannot render LaTeX, so formulas go through
:mod:`mathai.latexmath` and come out as Unicode: ``\\frac{a}{b}`` -> ``a/b``,
``x^{2}`` -> ``x²``, ``\\int`` -> ``∫``, matrices become bracketed rows.

The original LaTeX is stored in the database untouched, so nothing is lost and
it can be copied from the chat window at any time.
"""

from __future__ import annotations

import re
from typing import Iterable

from .latexmath import render_math

__all__ = ["latex_to_unicode", "markdown_to_spans", "fix_tk_text", "strip_for_title"]

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_FENCE_RE = re.compile(r"```[a-zA-Z]*\n?(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_HEADING_RE = re.compile(r"^(#{1,6})\s*(.+)$")


def latex_to_unicode(text: str) -> str:
    """Convert mixed Markdown/LaTeX text to readable Unicode."""
    text = text or ""

    # Protect fenced code from math conversion.
    code_blocks: list[str] = []

    def _keep_code(m: re.Match) -> str:
        code_blocks.append(m.group(1).strip("\n"))
        return f"\x00CODE{len(code_blocks) - 1}\x00"

    text = _FENCE_RE.sub(_keep_code, text)

    # Display math: $$...$$, \[...\], \begin{equation}...\end{equation}
    text = re.sub(
        r"\$\$(.+?)\$\$", lambda m: "\n" + render_math(m.group(1)) + "\n", text, flags=re.DOTALL
    )
    text = re.sub(
        r"\\\[(.+?)\\\]", lambda m: "\n" + render_math(m.group(1)) + "\n", text, flags=re.DOTALL
    )
    text = re.sub(
        r"\\begin\{(equation\*?|align\*?|gather\*?|displaymath)\}(.+?)\\end\{\1\}",
        lambda m: "\n" + render_math(f"\\begin{{{m.group(1)}}}{m.group(2)}\\end{{{m.group(1)}}}") + "\n",
        text,
        flags=re.DOTALL,
    )

    # Inline math: \(...\) and $...$ (single, no newlines).
    text = re.sub(r"\\\((.+?)\\\)", lambda m: render_math(m.group(1)), text, flags=re.DOTALL)
    text = re.sub(
        r"(?<!\\)\$([^$\n]{1,400}?)(?<!\\)\$", lambda m: render_math(m.group(1)), text
    )

    # Occasional model output uses \[ ... \] inline; already handled above.

    # Inline code back to literal (kept as-is).
    for index, code in enumerate(code_blocks):
        text = text.replace(f"\x00CODE{index}\x00", f"\n{code}\n")
    return text


def markdown_to_spans(text: str) -> list[tuple[str, str]]:
    """Split rendered Markdown into ``(text, style)`` spans.

    Styles: ``""`` normal, ``"bold"``, ``"h1"``/``"h2"``/``"h3"`` headings,
    ``"code"`` monospace, ``"item"`` list bullets.
    """
    rendered = latex_to_unicode(fix_tk_text(text))
    spans: list[tuple[str, str]] = []
    in_code = False
    for raw_line in rendered.split("\n"):
        line = raw_line.rstrip()
        if line.startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            spans.append((line + "\n", "code"))
            continue
        style = ""
        m = _HEADING_RE.match(line)
        if m:
            level = min(len(m.group(1)), 3)
            spans.append((m.group(2).strip(), f"h{level}"))
            spans.append(("\n", ""))
            continue
        if re.match(r"^\s*([-*•]|\d+[.)])\s+", line):
            line = re.sub(r"^\s*([-*•]|\d+[.)])\s+", lambda mm: ("• " if mm.group(1) in "-*•" else mm.group(1) + " "), line)
            style = "item"
        # horizontal rule
        if re.fullmatch(r"\s*([-*_])\1{2,}\s*", line):
            spans.append(("─" * 40 + "\n", "hr"))
            continue
        # Split bold / inline code inside the line.
        pos = 0
        for bm in _BOLD_RE.finditer(line):
            if bm.start() > pos:
                spans.append((line[pos : bm.start()], style))
            spans.append((bm.group(1), "bold"))
            pos = bm.end()
        tail = line[pos:]
        if tail:
            cpos = 0
            for cm in _INLINE_CODE_RE.finditer(tail):
                if cm.start() > cpos:
                    spans.append((tail[cpos : cm.start()], style))
                spans.append((cm.group(1), "code"))
                cpos = cm.end()
            if cpos < len(tail):
                spans.append((tail[cpos:], style))
        spans.append(("\n", ""))
    if spans and spans[-1] == ("\n", ""):
        spans.pop()
    return spans


def fix_tk_text(text: str) -> str:
    return (text or "").replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")


def strip_for_title(text: str, limit: int = 26) -> str:
    """A compact session / problem title from the first user message.

    Formulas are rendered to Unicode instead of being dropped, so
    "求极限 $\\lim ...$" keeps its math in the title.
    """
    flat = re.sub(r"```.*?```", " ", text or "", flags=re.DOTALL)
    flat = latex_to_unicode(flat)
    flat = re.sub(r"\\(?:left|right|begin|end)\{[^}]*\}", " ", flat)
    flat = re.sub(r"<[^>]+>", " ", flat)
    flat = re.sub(r"[#>*_`~|]", " ", flat)
    flat = re.sub(r"\s+", " ", flat).strip()
    flat = flat.lstrip("一二三四五六七八九十、. 0123456789)（(：" )
    flat = flat.lstrip("：:，,。；;")
    if not flat:
        return "新对话"
    if len(flat) > limit:
        cut = flat[:limit]
        for sep in ("。", "；", "，", ",", ";", "?"):
            pos = cut.rfind(sep)
            if pos >= limit // 2:
                cut = cut[:pos]
                break
        flat = cut.rstrip("，。；：,;: ") + "…"
    return flat
