"""Knowledge-base retrieval: chunking, FTS query building, hybrid ranking.

The retrieval path is deliberately dependency-free:

1. candidate generation through SQLite FTS5 (trigram tokenizer), which handles
   Chinese substrings well;
2. local re-ranking by character-trigram cosine similarity computed from the
   token counts stored next to every chunk, so the final order reflects how much
   of the question each excerpt actually covers;
3. context assembly with numbered citations ``[1] [2]`` the model is told to
   reference.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Iterable, Sequence

from .storage import Store

_WORD_RE = re.compile(r"[A-Za-z]{2,}")
_CJK_RUN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]{2,}")
_NON_TEXT_RE = re.compile(r"[\s\u3000]+")

# Chinese concept -> token often used in books / formulas.
MATH_SYNONYMS: dict[str, tuple[str, ...]] = {
    "极限": ("lim", "limit", "趋于"),
    "导数": ("导函数", "微分", "f'(x)", "derivative"),
    "微分": ("导数", "differential"),
    "积分": ("integral", "原函数", "antiderivative"),
    "定积分": ("积分", "∫"),
    "不定积分": ("原函数", "积分"),
    "中值定理": ("拉格朗日", "柯西", "罗尔", "mean value"),
    "级数": ("收敛", "部分和", "series"),
    "幂级数": ("收敛半径", "Taylor", "泰勒"),
    "傅里叶": ("Fourier", "三角级数"),
    "矩阵": ("matrix", "行列式", "秩"),
    "行列式": ("determinant", "矩阵"),
    "特征值": ("特征向量", "eigenvalue", "对角化"),
    "二次型": ("正定", "配方", "合同"),
    "线性方程组": ("增广矩阵", "解空间", "秩"),
    "概率": ("probability", "样本空间", "随机"),
    "条件概率": ("全概率", "贝叶斯", "独立"),
    "随机变量": ("分布函数", "密度函数", "分布律"),
    "期望": ("数学期望", "均值", "expectation"),
    "方差": ("协方差", "标准差", "variance"),
    "中心极限定理": ("标准正态", "大数定律", "极限分布"),
    "重积分": ("二重积分", "三重积分", "累次积分"),
    "曲面积分": ("高斯公式", "斯托克斯", "通量"),
    "微分方程": ("通解", "特解", "初值问题"),
    "不等式": ("均值不等式", "柯西不等式", "放缩"),
    "数列": ("通项", "递推", "单调"),
    "连续": ("一致连续", "间断点", "continuity"),
    "收敛": ("发散", "单调有界", "Cauchy"),
    "泰勒": ("Taylor", "麦克劳林", "展开"),
    "洛必达": ("L'Hospital", "未定式"),
    "夹逼": ("squeeze", "两边夹"),
    "留数": ("residue", "极点", "解析"),
    "群": ("group", "子群", "同态"),
    "环": ("ring", "理想", "域"),
}

STOPWORDS = {
    "的", "了", "是", "在", "和", "与", "及", "或", "我", "你", "他", "它", "这",
    "那", "什么", "怎么", "如何", "为什么", "请问", "请", "一下", "帮", "帮忙",
    "老师", "题目", "问题", "求解", "求", "证明", "计算", "是否", "可以", "能",
    "吗", "呢", "吧", "啊", "一个", "这个", "那个", "有", "没有", "对", "把",
    "被", "让", "给", "从", "到", "用", "关于", "根据", "那么", "所以", "因为",
}


@dataclass
class Hit:
    chunk_id: int
    book_id: int
    book_title: str
    page: int | None
    heading: str
    text: str
    score: float
    bm25: float = 0.0
    cosine: float = 0.0

    @property
    def citation(self) -> str:
        page = f" 第{self.page}页" if self.page else ""
        return f"{self.book_title}{page}"


def normalize(text: str) -> str:
    """Lowercase, drop LaTeX commands/braces, collapse whitespace."""
    text = text or ""
    text = re.sub(r"\\([A-Za-z]+)", r" \1 ", text)
    text = re.sub(r"[$^_{}\\]", " ", text)
    text = _NON_TEXT_RE.sub(" ", text)
    return text.strip().lower()


def trigrams(text: str) -> Counter:
    text = normalize(text)
    counts: Counter = Counter()
    for segment in text.split():
        if len(segment) < 3:
            continue
        for i in range(len(segment) - 2):
            gram = segment[i : i + 3]
            if gram.strip():
                counts[gram] += 1
    return counts


def cosine(query: Counter, doc: Counter) -> float:
    if not query or not doc:
        return 0.0
    dot = sum(v * doc.get(k, 0) for k, v in query.items())
    if dot <= 0:
        return 0.0
    qn = math.sqrt(sum(v * v for v in query.values()))
    dn = math.sqrt(sum(v * v for v in doc.values()))
    return dot / (qn * dn + 1e-9)


def query_terms(question: str) -> list[str]:
    """Salient search terms: CJK runs, Latin words, with stopword trimming."""
    text = question or ""
    terms: list[str] = []
    for run in _CJK_RUN_RE.findall(text):
        # Keep meaningful sub-runs by splitting on stopwords greedily.
        pieces = [run]
        for stop in sorted(STOPWORDS, key=len, reverse=True):
            new: list[str] = []
            for piece in pieces:
                if stop in piece and len(piece) > len(stop) + 1:
                    new.extend([x for x in piece.split(stop) if len(x) >= 2])
                else:
                    new.append(piece)
            pieces = [p for p in new if p]
        terms.extend(p for p in pieces if len(p) >= 2)
    terms.extend(w.lower() for w in _WORD_RE.findall(text))
    # Expand with math synonyms.
    extra: list[str] = []
    for term in list(terms):
        for key, syns in MATH_SYNONYMS.items():
            if key in term or term in key:
                extra.extend(s for s in syns if len(s) >= 2)
    seen: set[str] = set()
    ordered: list[str] = []
    for term in terms + extra:
        term = term.strip()
        if term and term not in seen and term not in STOPWORDS:
            seen.add(term)
            ordered.append(term)
    return ordered[:14]


def build_fts_query(terms: Sequence[str]) -> str:
    """Build a trigram-safe FTS5 MATCH expression.

    Terms with >= 3 characters become quoted phrases (trigrams cover them);
    shorter terms (2 chars) become an AND of their characters.
    """
    parts: list[str] = []
    for term in terms:
        clean = term.replace('"', " ").strip()
        if not clean:
            continue
        if len(clean) >= 3:
            parts.append(f'"{clean}"')
        elif len(clean) == 2:
            chars = " ".join(f'"{c}"' for c in clean)
            parts.append(f"({chars})")
    if not parts:
        return ""
    return " OR ".join(parts)


class Retriever:
    def __init__(self, store: Store, *, min_score: float = 0.06) -> None:
        self.store = store
        self.min_score = min_score

    def search(
        self,
        question: str,
        *,
        top_k: int = 6,
        book_ids: Sequence[int] | None = None,
        max_per_book: int = 3,
    ) -> list[Hit]:
        question = (question or "").strip()
        if not question or self.store.count_chunks() == 0:
            return []
        terms = query_terms(question)
        qgrams = trigrams(question)

        # ---- candidate generation ---------------------------------------
        candidates: dict[int, float] = {}
        match = build_fts_query(terms)
        raw = self.store.fts_search(match, max(top_k * 8, 40)) if match else []
        bm25_map: dict[int, float] = {}
        for chunk_id, score in raw:
            bm25_map[chunk_id] = score
            candidates[chunk_id] = 1.0

        # Fallback / top-up: scan the library when FTS found little. Only viable
        # for reasonably sized libraries; otherwise stay with FTS results.
        total = self.store.count_chunks()
        if len(candidates) < top_k * 2 and total <= 6000:
            for row in self.store.iter_chunks():
                candidates[int(row["id"])] = 0.5
                if len(candidates) > 9000:
                    break

        if not candidates:
            return []

        rows = self.store.get_chunks_by_ids(list(candidates.keys()))
        hits: list[Hit] = []
        for chunk_id, row in rows.items():
            doc_grams = Counter(row["tokens"]) if row["tokens"] else trigrams(row["text"])
            cos = cosine(qgrams, doc_grams)
            bm = bm25_map.get(chunk_id, 0.0)
            # bm25 is typically negative and more negative = better; squash it.
            bm_score = 1.0 / (1.0 + math.exp(bm / 2.0)) if bm else 0.0
            score = 0.62 * cos + 0.38 * bm_score
            # Exact phrase bonus.
            flat = normalize(row["text"])
            for term in terms:
                if len(term) >= 3 and term in flat:
                    score += 0.04
                    break
            if score < self.min_score:
                continue
            hits.append(
                Hit(
                    chunk_id=chunk_id,
                    book_id=row["book_id"],
                    book_title=row["book_title"],
                    page=row["page"],
                    heading=row["heading"],
                    text=row["text"],
                    score=score,
                    bm25=bm,
                    cosine=cos,
                )
            )

        if book_ids:
            allowed = set(book_ids)
            hits = [h for h in hits if h.book_id in allowed]

        hits.sort(key=lambda h: h.score, reverse=True)
        selected: list[Hit] = []
        per_book: Counter = Counter()
        for hit in hits:
            if per_book[hit.book_id] >= max_per_book:
                continue
            per_book[hit.book_id] += 1
            selected.append(hit)
            if len(selected) >= top_k:
                break
        return selected

    def search_merged(
        self, question: str, *, top_k: int = 6, max_chars: int = 4500
    ) -> list[Hit]:
        """Neighbour-aware search: joins adjacent chunks for continuity."""
        hits = self.search(question, top_k=top_k + 2)
        merged: list[Hit] = []
        used: set[int] = set()
        for hit in hits:
            if hit.chunk_id in used:
                continue
            used.add(hit.chunk_id)
            merged.append(hit)
            if len(merged) >= top_k:
                break
        # Respect the character budget by trimming the last excerpts.
        out: list[Hit] = []
        budget = max_chars
        for hit in merged:
            cost = len(hit.text)
            if not out:
                out.append(hit)
                budget -= min(cost, 2000)
                continue
            if cost <= budget:
                out.append(hit)
                budget -= cost
                continue
            if budget > 200:
                trimmed = hit.text[:budget].rstrip() + "…"
                out.append(
                    Hit(
                        chunk_id=hit.chunk_id,
                        book_id=hit.book_id,
                        book_title=hit.book_title,
                        page=hit.page,
                        heading=hit.heading,
                        text=trimmed,
                        score=hit.score,
                        bm25=hit.bm25,
                        cosine=hit.cosine,
                    )
                )
            break
        return out


def format_context(hits: Sequence[Hit]) -> str:
    """Build the "参考资料" block injected into the system prompt."""
    if not hits:
        return ""
    parts: list[str] = []
    for index, hit in enumerate(hits, start=1):
        head = f"[{index}]《{hit.book_title}》"
        if hit.page:
            head += f" 第{hit.page}页"
        if hit.heading:
            head += f"（{hit.heading}）"
        body = hit.text.strip()
        if len(body) > 1600:
            body = body[:1600] + "…"
        parts.append(f"{head}\n{body}")
    return "\n\n---\n\n".join(parts)


def sources_payload(hits: Sequence[Hit]) -> list[dict]:
    return [
        {
            "n": index,
            "book_id": hit.book_id,
            "book": hit.book_title,
            "page": hit.page,
            "heading": hit.heading,
            "score": round(hit.score, 3),
            "excerpt": hit.text[:220],
        }
        for index, hit in enumerate(hits, start=1)
    ]


# ---------------------------------------------------------------------------
# Chunking
# ---------------------------------------------------------------------------

_HEADING_RE = re.compile(
    r"^(?:第[一二三四五六七八九十百零〇\d]+[章节节篇部]|"
    r"\d+(?:\.\d+){1,3}\s*\S|"
    r"Chapter\s+\d+|§\s*\d+|"
    r"[一二三四五六七八九十]+、\S)",
    re.IGNORECASE,
)


def looks_like_heading(line: str) -> bool:
    text = line.strip()
    if not (2 <= len(text) <= 60):
        return False
    if text.endswith(("。", "；", ";", "，", ",", "：", ":")) and len(text) > 12:
        return False
    if text.startswith("#"):
        return True
    return bool(_HEADING_RE.match(text))


def _valid_heading(line: str) -> bool:
    """Strict test used mid-text: only explicit structural headings."""
    text = line.strip()
    if not text:
        return False
    if text.startswith("#"):
        return len(text) <= 70
    if _HEADING_RE.match(text):
        return len(text) <= 50 and not re.search(r"[，。；：]", text)
    return False


@dataclass
class TextPage:
    page: int
    text: str


def chunk_pages(
    pages: Iterable[TextPage],
    *,
    chunk_size: int = 600,
    overlap: int = 100,
    max_chunks: int = 20000,
) -> list[dict]:
    """Split pages into overlapping chunks that keep the current heading.

    Paragraph boundaries are preferred; very long paragraphs are cut at
    sentence punctuation so a chunk never loses mid-sentence context silently.
    """
    chunk_size = max(300, chunk_size)
    overlap = max(0, min(overlap, chunk_size // 2))
    chunks: list[dict] = []
    heading = ""
    buf: list[str] = []
    buf_len = 0
    buf_page = 1

    def flush(page: int) -> None:
        nonlocal buf, buf_len
        text = "".join(buf).strip()
        if text:
            chunks.append(
                {
                    "ordinal": len(chunks),
                    "page": page,
                    "heading": heading,
                    "text": text,
                    "tokens": list(trigrams(text).elements()),
                }
            )
        # keep tail for overlap
        if overlap and text:
            tail = text[-overlap:]
            buf = [tail + "\n"]
            buf_len = len(tail) + 1
        else:
            buf = []
            buf_len = 0

    for page in pages:
        if len(chunks) >= max_chunks:
            break
        for raw_line in page.text.splitlines():
            line = raw_line.rstrip()
            if not line.strip():
                if buf_len:
                    buf.append("\n")
                    buf_len += 1
                continue
            heading_candidate = looks_like_heading(line)
            if heading_candidate and _valid_heading(line):
                # A new structural heading closes the current chunk once it is
                # reasonably full; short sections join their neighbours so the
                # retrieved excerpts keep useful context.
                if buf_len >= chunk_size * 0.6:
                    flush(buf_page)
                # The label describes where the chunk starts, not where it ends.
                if buf_len == 0 or not heading:
                    heading = re.sub(r"^#+\s*", "", line.strip())[:80]
                    if len(heading) > 40:
                        heading = heading[:40]
            line = line.strip()
            if buf_len == 0:
                buf_page = page.page
            # Never let a single line blow the chunk up.
            while len(line) > chunk_size:
                cut = line.rfind("。", 0, chunk_size)
                cut = cut + 1 if cut > chunk_size // 2 else chunk_size
                piece, line = line[:cut], line[cut:]
                if buf_len + len(piece) > chunk_size and buf_len:
                    flush(buf_page)
                    buf_page = page.page
                buf.append(piece)
                buf_len += len(piece)
                flush(buf_page)
                buf_page = page.page
            if buf_len + len(line) > chunk_size and buf_len > chunk_size // 3:
                flush(buf_page)
                buf_page = page.page
            # A heading owns its own line; body lines are joined with a space so
            # a split heading never fuses into the paragraph below it.
            buf.append(line + ("\n" if heading_candidate else " "))
            buf_len += len(line) + 1
        if buf_len >= chunk_size:
            flush(page.page)
    if buf_len:
        text = "".join(buf).strip()
        if text:
            chunks.append(
                {
                    "ordinal": len(chunks),
                    "page": buf_page,
                    "heading": heading,
                    "text": text,
                    "tokens": list(trigrams(text).elements()),
                }
            )
    return chunks[:max_chunks]
