"""Problem-statement helpers (pure text, no GUI, easy to unit-test).

The tutor is asked to start the first answer of a new problem with a single
line ``题面：<...>``.  That echoed statement is the canonical problem text: it
is what the transcript shows, what the problem bank stores and what the
duplicate detector compares.

Everything here is tolerant: odd model output simply yields ``""`` and the
caller falls back to the text the user typed (or to the OCR result).
"""

from __future__ import annotations

import hashlib
import json
import re

PLACEHOLDER = "（图片题目）"

STATEMENT_RE = re.compile(
    r"^\s*(?:[#>*\-\s]*)?(?:\*\*)?\s*题\s*面\s*(?:\*\*)?\s*[:：]\s*(?P<text>.+?)\s*$"
)
_PLACEHOLDER_RE = re.compile(r"^\s*[（(]\s*图片题目\s*[)）]\s*$")

# ``### 练习 1（基础）`` / ``### 变式 2`` / ``### 巩固 1`` ...
EXERCISE_HEAD_RE = re.compile(
    r"^#{2,4}[ \t]*(?P<label>(?:练习|变式|巩固|提升|易错|例题)\s*\d*[^\n]*)$", re.MULTILINE
)
ANSWER_HEAD_RE = re.compile(
    r"^#{1,4}[ \t]*(?:[一二三四五六七八九十]+[、.．]\s*)?答案[^\n]*$", re.MULTILINE
)

_HEADING_RE = re.compile(r"^#{1,4}[ \t]*(.+?)\s*$", re.MULTILINE)
_DASH_RULE_RE = re.compile(r"(?m)^[ \t]*---[ \t]*$")
_KEEP_RE = re.compile(r"[a-z0-9\u4e00-\u9fff]+")
MIN_FINGERPRINT_CHARS = 12


def is_placeholder(text: str) -> bool:
    """True for the ``（图片题目）`` marker stored for image-only turns."""
    return bool(_PLACEHOLDER_RE.match(text or ""))


def statement_from(answer: str, limit: int = 3000) -> str:
    """Extract the ``题面：...`` line the model was asked to emit."""
    for line in (answer or "").splitlines()[:14]:
        match = STATEMENT_RE.match(line)
        if not match:
            continue
        text = match.group("text").strip().strip("*").strip()
        if text and not is_placeholder(text):
            return text[:limit]
    return ""


def strip_statement(answer: str) -> tuple[str, str]:
    """Return ``(statement, answer_without_that_line)``."""
    lines = (answer or "").splitlines()
    for index, line in enumerate(lines[:14]):
        match = STATEMENT_RE.match(line)
        if not match:
            continue
        statement = match.group("text").strip().strip("*").strip()
        rest = "\n".join(lines[:index] + lines[index + 1 :])
        rest = re.sub(r"^\s*\n", "", rest)
        return statement, rest.strip("\n")
    return "", (answer or "")


# ---------------------------------------------------------------------------
# Fingerprints (duplicate detection)
# ---------------------------------------------------------------------------

def normalize_statement(text: str) -> str:
    """A comparison-friendly form: no markup, no punctuation, no spaces.

    LaTeX command names are kept (only the backslash goes away) so that formula
    heavy statements still have enough signal to be told apart.
    """
    text = (text or "").lower()
    text = text.replace("\\(", " ").replace("\\)", " ").replace("\\[", " ").replace("\\]", " ")
    text = re.sub(r"\$+", " ", text)
    text = re.sub(r"\\([a-z]+)", r"\1", text)       # \lim -> lim, \frac -> frac
    text = re.sub(r"[\^_{}]", "", text)             # script / group markers
    return "".join(_KEEP_RE.findall(text))


def problem_fingerprint(text: str) -> str:
    """Stable id for "the same problem"; empty when the text is too short.

    Short statements ("求极限") are intentionally *not* deduplicated: they would
    collapse unrelated problems into one row.
    """
    normalized = normalize_statement(text)
    if len(normalized) < MIN_FINGERPRINT_CHARS:
        return ""
    return hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------------------
# Exercises ("举一反三" output)
# ---------------------------------------------------------------------------

def _exercise_blocks(text: str) -> list[str]:
    """Split a part into per-exercise blocks (the heading line is dropped)."""
    blocks: list[str] = []
    matches = list(EXERCISE_HEAD_RE.finditer(text or ""))
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        blocks.append(text[start:end].strip())
    return blocks


def _first_field(block: str, names: tuple[str, ...]) -> str:
    pattern = (
        r"^\s*(?:\*\*)?\s*(?:" + "|".join(names) + r")\s*(?:\*\*)?\s*[:：]\s*(?P<v>.+)$"
    )
    for line in block.splitlines():
        match = re.match(pattern, line)
        if match:
            return match.group("v").strip().strip("*").strip()
    return ""


def _statement_of(block: str) -> str:
    value = _first_field(block, ("题面", "题目"))
    if value:
        return value
    for line in block.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "提示", "答案", "（提示")):
            continue
        return line
    return ""


def parse_exercises(answer: str) -> list[dict]:
    """Turn a "举一反三" answer into ``[{label, statement, hint, answer}]``."""
    text = answer or ""
    answer_head = ANSWER_HEAD_RE.search(text)
    questions = text[: answer_head.start()] if answer_head else text
    answers_part = text[answer_head.end() :] if answer_head else ""

    blocks = _exercise_blocks(questions)
    answers = _exercise_blocks(answers_part)
    items: list[dict] = []
    for index, block in enumerate(blocks):
        statement = _statement_of(block)
        # Keep short formulas ("求 $1+1$。" normalises to very few characters).
        if len((statement or "").strip()) < 4:
            continue
        hint = ""
        for line in block.splitlines():
            if "提示" in line:
                hint = re.sub(
                    r"^\s*[\-*>]*\s*(?:\*\*)?\s*提示\s*(?:\*\*)?\s*[:：]?", "", line
                ).strip()
                if hint:
                    break
        answer_text = ""
        if index < len(answers):
            answer_text = answers[index].strip()
            answer_text = re.sub(
                r"^\s*(?:\*\*)?\s*(?:答案|解)\s*(?:\*\*)?\s*[:：]\s*", "", answer_text
            ).strip()
        items.append(
            {
                "label": f"练习 {len(items) + 1}",
                "statement": statement,
                "hint": hint,
                "answer": answer_text,
            }
        )
    return items


# ---------------------------------------------------------------------------
# Local import ("可在本地导入问题，格式与对话输入一致")
# ---------------------------------------------------------------------------

def split_problem_blocks(text: str) -> list[str]:
    """Split pasted problems: ``---`` rules, else ``## `` headings, else one."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    if _DASH_RULE_RE.search(text):
        blocks = [part.strip() for part in _DASH_RULE_RE.split(text)]
    else:
        headings = list(_HEADING_RE.finditer(text))
        if len(headings) >= 2:
            blocks = []
            for index, match in enumerate(headings):
                end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
                body = text[match.start() : end].strip()
                if body:
                    blocks.append(body)
        else:
            blocks = [text]
    cleaned: list[str] = []
    seen: set[str] = set()
    for block in blocks:
        block = block.strip().strip("-").strip()
        if not block:
            continue
        key = problem_fingerprint(block) or block[:80]
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(block)
    return cleaned


def block_to_fields(block: str) -> dict:
    """``标题/答案/解答`` markers inside one pasted block, all optional."""
    lines = block.splitlines()
    title = ""
    statement_lines: list[str] = []
    answer: list[str] = []
    solution: list[str] = []
    section = "statement"
    for line in lines:
        stripped = line.strip()
        title_match = re.match(r"^\s*(?:\*\*)?\s*标题\s*(?:\*\*)?\s*[:：]\s*(.+)$", stripped)
        if title_match and not title:
            title = title_match.group(1).strip()
            continue
        answer_match = re.match(r"^\s*(?:\*\*)?\s*答案\s*(?:\*\*)?\s*[:：]\s*(.*)$", stripped)
        if answer_match:
            section = "answer"
            inline = answer_match.group(1).strip()
            if inline:
                answer.append(inline)
            continue
        solution_match = re.match(r"^\s*(?:\*\*)?\s*解答\s*(?:\*\*)?\s*[:：]\s*(.*)$", stripped)
        if solution_match:
            section = "solution"
            inline = solution_match.group(1).strip()
            if inline:
                solution.append(inline)
            continue
        if section == "statement":
            statement_lines.append(line)
        elif section == "answer":
            answer.append(line)
        else:
            solution.append(line)
    statement = "\n".join(statement_lines).strip()
    return {
        "title": title,
        "statement": statement or block.strip(),
        "answer": "\n".join(answer).strip(),
        "solution": "\n".join(solution).strip(),
    }


# ---------------------------------------------------------------------------
# JSON helpers (models are asked for a single JSON object / array)
# ---------------------------------------------------------------------------

def _clean_fence(text: str) -> str:
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    return text


def parse_json_object(raw: str) -> dict | None:
    """Tolerant JSON object parser for model replies."""
    text = _clean_fence(raw)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None
    try:
        obj = json.loads(text[start : end + 1])
    except (ValueError, TypeError):
        return None
    return obj if isinstance(obj, dict) else None


def parse_json_array(raw: str) -> list:
    """Tolerant JSON array parser (AI problem splitting)."""
    text = _clean_fence(raw)
    start = text.find("[")
    end = text.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    try:
        data = json.loads(text[start : end + 1])
    except (ValueError, TypeError):
        return []
    return data if isinstance(data, list) else []
