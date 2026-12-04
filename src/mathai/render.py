"""Turn model output (Markdown + LaTeX) into readable text + styled spans.

The Tkinter text widget cannot render LaTeX, so formulas go through
:mod:`mathai.latexmath` and come out as Unicode: ``\\frac{a}{b}`` -> ``a/b``,
``x^{2}`` -> ``x²``, ``\\int`` -> ``∫``, matrices become bracketed rows.

Display formulas (``$$...$$``, ``\\[...\\]``, equation environments) are kept
apart from the prose: :func:`markdown_to_spans` emits them as a ``"math"`` span
so the GUI can centre them on their own line (the layout of a typeset book).

The original LaTeX is stored in the database untouched, so nothing is lost and
it can be copied from the chat window at any time.
"""

from __future__ import annotations

import re
from typing import Iterable

from .latexmath import render_math
from .statements import STATEMENT_RE

__all__ = [
    "latex_to_unicode",
    "markdown_to_spans",
    "fix_tk_text",
    "strip_for_title",
    "display_formulas",
]

_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_FENCE_RE = re.compile(r"```[a-zA-Z]*\n?(.*?)```", re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_HEADING_RE = re.compile(r"^(#{1,6})\s*(.+)$")

# Display math placeholders: ``\x00MB0\x00``.
_MARK = "\x00MB{}\x00"
_MARK_RE = re.compile(r"\x00MB(\d+)\x00")

_DISPLAY_PATTERNS = (
    re.compile(r"\$\$(.+?)\$\$", re.DOTALL),
    re.compile(r"\\\[(.+?)\\\]", re.DOTALL),
    re.compile(
        r"\\begin\{(equation\*?|align\*?|gather\*?|displaymath|multline\*?)\}(.+?)\\end\{\1\}",
        re.DOTALL,
    ),
)


def latex_to_unicode(text: str, *, blocks: list[str] | None = None) -> str:
    """Convert mixed Markdown/LaTeX text to readable Unicode.

    When ``blocks`` is a list, display formulas are rendered into it and left in
    the text as placeholders (so the GUI can style them as centred blocks);
    otherwise they are inlined as plain text.
    """
    text = text or ""

    code_blocks: list[str] = []

    def _keep_code(match: re.Match) -> str:
        code_blocks.append(match.group(1).strip("\n"))
        return f"\x00CODE{len(code_blocks) - 1}\x00"

    text = _FENCE_RE.sub(_keep_code, text)

    def _display(match: re.Match) -> str:
        source = match.group(1)
        if match.re is _DISPLAY_PATTERNS[2]:
            source = f"\\begin{{{match.group(1)}}}{match.group(2)}\\end{{{match.group(1)}}}"
        rendered = render_math(source)
        if blocks is None:
            return "\n" + rendered + "\n"
        blocks.append(rendered)
        return "\n" + _MARK.format(len(blocks) - 1) + "\n"

    for pattern in _DISPLAY_PATTERNS:
        text = pattern.sub(_display, text)

    # Inline math: \(...\) and $...$ (single line, no newlines).
    text = re.sub(r"\\\((.+?)\\\)", lambda m: render_math(m.group(1)), text, flags=re.DOTALL)
    text = re.sub(
        r"(?<!\\)\$([^$\n]{1,400}?)(?<!\\)\$", lambda m: render_math(m.group(1)), text
    )

    for index, code in enumerate(code_blocks):
        text = text.replace(f"\x00CODE{index}\x00", f"\n{code}\n")
    return text


def _substitute_blocks(line: str, blocks: list[str]) -> str:
    def repl(match: re.Match) -> str:
        try:
            return blocks[int(match.group(1))]
        except (IndexError, ValueError):
            return ""

    return _MARK_RE.sub(repl, line)


def markdown_to_spans(text: str) -> list[tuple[str, str]]:
    """Split rendered Markdown into ``(text, style)`` spans.

    Styles: ``""`` normal, ``"bold"``, ``"h1"``/``"h2"``/``"h3"`` headings,
    ``"code"`` monospace, ``"item"`` list bullets, ``"math"`` centred display
    formula, ``"stmt"`` the echoed problem statement.
    """
    blocks: list[str] = []
    rendered = latex_to_unicode(fix_tk_text(text), blocks=blocks)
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
        marker = _MARK_RE.fullmatch(line.strip())
        if marker:
            try:
                formula = blocks[int(marker.group(1))]
            except (IndexError, ValueError):
                formula = ""
            if formula:
                spans.append((formula + "\n", "math"))
            else:
                spans.append(("\n", ""))
            continue
        line = _substitute_blocks(line, blocks)
        # The echoed problem statement gets its own quiet, boxed paragraph.
        if STATEMENT_RE.match(line):
            spans.append((line + "\n", "stmt"))
            continue
        style = ""
        m = _HEADING_RE.match(line)
        if m:
            level = min(len(m.group(1)), 3)
            spans.append((m.group(2).strip(), f"h{level}"))
            spans.append(("\n", ""))
            continue
        if re.match(r"^\s*([-*•]|\d+[.)])\s+", line):
            line = re.sub(
                r"^\s*([-*•]|\d+[.)])\s+",
                lambda mm: ("• " if mm.group(1) in "-*•" else mm.group(1) + " "),
                line,
            )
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


def display_formulas(text: str) -> list[str]:
    """Only the display formulas of ``text`` (used by tests and previews)."""
    blocks: list[str] = []
    latex_to_unicode(fix_tk_text(text), blocks=blocks)
    return blocks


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
