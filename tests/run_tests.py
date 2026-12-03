"""Offline checks for the MathGuide core (no network needed).

Run:  python tests\run_tests.py
"""

from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

PASS = 0
FAIL = 0
FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        FAILURES.append(f"{name} {detail}")
        print(f"  FAIL {name} {detail}")


def test_render() -> None:
    from mathai.render import latex_to_unicode, markdown_to_spans

    cases = [
        (r"$\frac{a}{b}$", "a/b"),
        (r"$x^{2} + y_{1}$", "x² + y₁"),
        (r"$\int_0^1 x^2\,dx = \frac{1}{3}$", "∫₀¹ x² dx = 1/3"),
        (r"$\sqrt{x^2+1}$", "√(x²+1)"),
        (r"$\alpha \leq \beta \Rightarrow \gamma$", "α ≤ β ⇒ γ"),
        (r"$\lim_{n\to\infty} a_n = 0$", "lim_(n→∞) aₙ = 0"),
        (r"$\mathbb{R}^n$", "ℝⁿ"),
        (r"$f'(x) = \frac{f(b)-f(a)}{b-a}$", "f′(x) = (f(b)-f(a))/(b-a)"),
        (r"$$\int_a^b f(x)\,dx$$", "∫ₐᵇ f(x) dx"),
    ]
    for src, expected_part in cases:
        out = latex_to_unicode(src)
        check(f"render {src[:28]}", expected_part in out, f"got={out!r}")

    env = latex_to_unicode(r"$\begin{pmatrix} a & b \\ c & d \end{pmatrix}$")
    check("render matrix", "(" in env and "a" in env and "c" in env, repr(env))
    cases_env = latex_to_unicode(r"$f(x)=\begin{cases} x & x>0 \\ -x & x\le 0\end{cases}$")
    check("render cases", "x>0" in cases_env and "-x" in cases_env, repr(cases_env))
    bold = latex_to_unicode("**定理** 与 $e^{i\\pi}$")
    check("render bold text", "定理" in bold and "e" in bold and "π" in bold)
    check("render no raw frac", "\\frac" not in latex_to_unicode(r"$\frac{1}{2}$"))
    spans = markdown_to_spans("## 一、思路\n**关键**：设 $g(x)=f(x)-\\frac{x}{2}$")
    styles = {s for _, s in spans}
    check("spans styles", {"h2", "bold"} <= styles, str(styles))
    check("spans no latex", all("\\frac" not in t for t, _ in spans))


def test_chunking() -> None:
    from mathai.retrieval import TextPage, chunk_pages, looks_like_heading, trigrams

    pages = [
        TextPage(1, "第一章 极限\n" + "极限的定义是数学分析的基础。" * 20),
        TextPage(2, "第一节 连续\n" + "连续函数的性质包括有界性与最值定理。" * 20),
    ]
    chunks = chunk_pages(pages, chunk_size=300, overlap=50)
    check("chunk count > 1", len(chunks) > 1, str(len(chunks)))
    check("chunk heading kept", any("极限" in c["heading"] or "连续" in c["heading"] for c in chunks))
    check("chunk has page", all(c["page"] in (1, 2) for c in chunks))
    check("chunk size bounded", max(len(c["text"]) for c in chunks) < 800)
    check("heading detection", looks_like_heading("第3章 多元函数") and looks_like_heading("2.1 极限的定义"))
    check("not heading", not looks_like_heading("这是一个很长的普通句子，用来测试标题判断是否会误判，它不应该被当作标题。"))
    check("trigrams", len(trigrams("极限的定义")) > 0)


def test_store_and_retrieval() -> None:
    from mathai.retrieval import Retriever
    from mathai.storage import Store

    tmp = tempfile.mkdtemp()
    store = Store(Path(tmp) / "t.db")
    try:
        check("fts enabled", store.fts_enabled)
        check("taxonomy seeded", len(store.list_types()) >= 10)

        book_id = store.add_book("数学分析原理", "C:/fake/rudin.pdf", "pdf")
        chunks = [
            {"ordinal": 0, "page": 12, "heading": "极限", "text": "拉格朗日中值定理：若函数 f 在闭区间 [a,b] 上连续，在开区间 (a,b) 内可导，则存在 ξ∈(a,b) 使得 f'(ξ)=(f(b)-f(a))/(b-a)。", "tokens": []},
            {"ordinal": 1, "page": 30, "heading": "级数", "text": "正项级数的比较判别法：若 0≤a_n≤b_n，且 Σb_n 收敛，则 Σa_n 收敛。", "tokens": []},
            {"ordinal": 2, "page": 55, "heading": "不定积分", "text": "换元积分法：令 u=g(x)，则 ∫f(g(x))g'(x)dx=∫f(u)du。", "tokens": []},
        ]
        # Fill tokens like the indexer does.
        from mathai.retrieval import trigrams

        for c in chunks:
            c["tokens"] = list(trigrams(c["text"]).elements())
        store.add_chunks(book_id, chunks)

        retriever = Retriever(store)
        hits = retriever.search("拉格朗日中值定理怎么用", top_k=3)
        check("retrieval finds MVT", bool(hits) and "中值定理" in hits[0].text, str(len(hits)))
        hits2 = retriever.search("级数比较判别法", top_k=3)
        check("retrieval finds series", bool(hits2) and "比较判别法" in hits2[0].text, str(len(hits2)))
        hits3 = retriever.search("换元积分", top_k=3)
        check("retrieval finds substitution", bool(hits3) and "换元" in hits3[0].text)
        hits4 = retriever.search("量子力学薛定谔方程", top_k=3)
        check("retrieval rejects off-topic", not hits4 or hits4[0].score < 0.2, str(hits4[:1]))

        from mathai.retrieval import format_context, sources_payload

        ctx = format_context(hits[:2])
        check("context has citation", "[1]" in ctx and "数学分析原理" in ctx)
        payload = sources_payload(hits[:1])
        check("sources payload", payload and payload[0]["page"] == 12)

        # problems CRUD
        pid = store.add_problem(
            title="证明拉格朗日中值定理",
            statement="设 f 在 [a,b] 连续、(a,b) 可导…",
            category="高等数学",
            ptype="中值定理",
            difficulty="进阶",
            method="构造辅助函数 + 罗尔定理",
            tags=["中值定理", "辅助函数"],
            mastery="未掌握",
        )
        p = store.get_problem(pid)
        check("problem add", p is not None and p.title.startswith("证明"))
        check("problem tags", p.tags == ["中值定理", "辅助函数"])
        store.update_problem(pid, mastery="已掌握", note="会了")
        check("problem update", store.get_problem(pid).mastery == "已掌握")
        found = store.list_problems(keyword="罗尔")
        check("problem search", any(x.id == pid for x in found))
        stats = store.count_problems()
        check("problem stats", stats["total"] == 1 and stats["mastered"] == 1)
        md = store.export_problems_markdown()
        check("markdown export", "拉格朗日" in md and "答案" not in md)
        js = store.export_problems_json()
        check("json export", "problems" in js and "中值定理" in js)

        # sessions
        s = store.create_session("测试会话")
        m = store.add_message(s.id, "user", "求解极限", mode="approach", sources=[{"n": 1}])
        check("message add", m.id > 0)
        msgs = store.list_messages(s.id)
        check("message list", len(msgs) == 1 and msgs[0].mode == "approach")
        check("message sources", msgs[0].sources[0]["n"] == 1)
        store.rename_session(s.id, "改名")
        check("session rename", store.get_session(s.id).title == "改名")
        store.delete_session(s.id)
        check("session delete", not store.list_messages(s.id))

        # type management
        store.add_type("高等数学", "反常积分")
        check("add type", any(t["name"] == "反常积分" for t in store.list_types("高等数学")))
        cats = store.list_categories()
        check("categories", "高等数学" in cats)
    finally:
        store.close()
        import shutil
        import time

        for _ in range(5):
            try:
                shutil.rmtree(tmp)
                break
            except PermissionError:
                time.sleep(0.2)


def test_text_extractors() -> None:
    from mathai.books import extract_book, read_text_file

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        md = tmp_path / "笔记.md"
        md.write_text("# 第一章 极限\n极限的定义。\n\n# 第二章 导数\n导数的定义。", encoding="utf-8")
        book = extract_book(md)
        check("md extract", len(book.pages) >= 2 and "极限" in book.pages[0].text)
        txt = tmp_path / "a.txt"
        txt.write_text("中值定理的应用。", encoding="utf-8")
        check("txt extract", "中值定理" in extract_book(txt).pages[0].text)

        # EPUB built on the fly
        import zipfile

        epub = tmp_path / "book.epub"
        with zipfile.ZipFile(epub, "w") as zf:
            zf.writestr("mimetype", "application/epub+zip")
            zf.writestr(
                "META-INF/container.xml",
                '<?xml version="1.0"?><container><rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>',
            )
            zf.writestr(
                "OEBPS/content.opf",
                '<package><manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>'
                '</manifest><spine><itemref idref="c1"/></spine></package>',
            )
            zf.writestr(
                "OEBPS/c1.xhtml",
                "<html><body><h1>级数</h1><p>收敛判别法。</p></body></html>",
            )
        eb = extract_book(epub)
        check("epub extract", bool(eb.pages) and "级数" in eb.pages[0].text, str([p.text for p in eb.pages]))

        # DOCX via raw-xml fallback (python-docx may be absent)
        docx = tmp_path / "d.docx"
        with zipfile.ZipFile(docx, "w") as zf:
            zf.writestr("word/document.xml", "<w:document><w:body><w:p><w:r><w:t>矩阵的特征值</w:t></w:r></w:p></w:body></w:document>")
        db = extract_book(docx)
        check("docx extract", bool(db.pages) and "特征值" in db.pages[0].text, str([p.text for p in db.pages]))

        check("read_gbk", "中文" in _write_gbk(tmp_path))


def _write_gbk(tmp: Path) -> str:
    from mathai.books import read_text_file

    p = tmp / "gbk.txt"
    p.write_bytes("中文测试".encode("gbk"))
    return read_text_file(p)


def test_api_helpers() -> None:
    from mathai.api import strip_ocr_markup, chat_url

    check("chat url", chat_url("https://api.deepseek.com") == "https://api.deepseek.com/chat/completions")
    check("chat url full", chat_url("https://x/chat/completions") == "https://x/chat/completions")
    raw = "<|ref|>极限<|/ref|><|box|>[[1,2,3,4]]<|/box|> 定义"
    check("ocr strip", "极限" in strip_ocr_markup(raw) and "<|" not in strip_ocr_markup(raw))


def test_prompts() -> None:
    from mathai import prompts

    sp = prompts.build_system_prompt(mode="approach")
    check("prompt approach", "只给思路" in sp and "不要" in sp)
    sp2 = prompts.build_system_prompt(mode="solve", context="[1]《书》第3页\n内容")
    check("prompt solve + ctx", "完整解答" in sp2 and "参考资料" in sp2)
    up = prompts.build_user_prompt("求极限", mode="approach")
    check("user prompt", "求极限" in up and "思路" in up)


def test_config() -> None:
    from mathai.config import Settings

    s = Settings.from_dict({"temperature": "a", "retrieve_top_k": 999, "chunk_assistant": 1})
    check("config clamp", s.retrieve_top_k == 20 and 0 <= s.temperature <= 2)
    check("config defaults", s.model and s.base_url.startswith("http"))


def test_updater() -> None:
    import hashlib
    import http.server
    import json
    import os
    import socketserver
    import tempfile
    import threading
    import time
    from pathlib import Path

    from mathai import updater

    # --- version arithmetic -------------------------------------------------
    check("version parse", updater.parse_version("v1.2.3") == (1, 2, 3, ""))
    check("version prerelease", updater.parse_version("1.2.3-beta.1") == (1, 2, 3, "beta.1"))
    check("version newer patch", updater.is_newer("1.2.3", "1.2.2"))
    check("version newer minor", updater.is_newer("1.10.0", "1.9.9"))
    check("version same", not updater.is_newer("1.2.3", "1.2.3"))
    check("version older", not updater.is_newer("1.2.2", "1.2.3"))
    check("release beats prerelease", updater.is_newer("1.0.0", "1.0.0-rc1"))
    check("prerelease not newer", not updater.is_newer("1.0.0-rc1", "1.0.0"))
    check("manifest parse", updater.parse_manifest(
        {"version": "v1.3.0", "url": "https://example.com/a.exe", "sha256": "AB", "size": 12}
    ).version == "1.3.0")
    try:
        updater.parse_manifest({"version": "", "url": "x"})
        check("manifest requires version", False)
    except updater.UpdateError:
        check("manifest requires version", True)
    try:
        updater.parse_manifest({"version": "1.0.0"})
        check("manifest requires url", False)
    except updater.UpdateError:
        check("manifest requires url", True)

    # --- apply-update script -----------------------------------------------
    script = updater.build_apply_script(
        Path("C:/tmp/new.exe"), Path("C:/app/AI数学助手.exe"), 4242, "C:/app"
    )
    check("apply script waits pid", "PID eq 4242" in script)
    check("apply script backs up", "BACKUP" in script and ".old" in script)
    check("apply script restarts", "--updated" in script and "start" in script)
    check("apply script quotes", '"%TARGET%"' in script)

    # --- local HTTP server for manifest + download -------------------------
    root_dir = Path(tempfile.mkdtemp())
    payload = b"MZ-fake-installer" * 64
    payload_sha = hashlib.sha256(payload).hexdigest()
    (root_dir / "app.exe").write_bytes(payload)
    manifests = {
        "newer.json": {"version": "9.9.9", "url": "", "sha256": payload_sha, "size": len(payload),
                       "notes": "test release", "published_at": "2026-12-03T00:00:00Z"},
        "same.json": {"version": "1.1.0", "url": "", "sha256": payload_sha, "size": len(payload)},
        "older.json": {"version": "0.9.0", "url": "", "sha256": payload_sha, "size": len(payload)},
    }
    for name, data in manifests.items():
        (root_dir / name).write_text(json.dumps(data), encoding="utf-8")
    (root_dir / "bad.json").write_text("{not json", encoding="utf-8")

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root_dir), **kwargs)

        def log_message(self, *args):  # silence
            pass

    with socketserver.TCPServer(("127.0.0.1", 0), Handler) as httpd:
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        try:
            # fill the download url now that the port is known
            for name, data in manifests.items():
                data["url"] = f"{base}/app.exe"
                (root_dir / name).write_text(json.dumps(data), encoding="utf-8")

            info = updater.check_for_update(
                f"{base}/newer.json", current="1.1.0", use_cache=False
            )
            check("check finds update", info is not None and info.version == "9.9.9", repr(info))
            stale = updater.check_for_update(f"{base}/same.json", current="1.1.0", use_cache=False)
            check("check same version", stale is None)
            old = updater.check_for_update(f"{base}/older.json", current="1.1.0", use_cache=False)
            check("check never downgrades", old is None)
            try:
                updater.check_for_update(f"{base}/bad.json", current="1.1.0", use_cache=False)
                check("check bad json raises", False)
            except updater.UpdateError:
                check("check bad json raises", True)

            dest = Path(tempfile.mkdtemp()) / f"installer-{time.time_ns()}.exe"
            seen: list[tuple[int, int]] = []
            got = updater.download_update(info, dest=dest, progress=lambda a, b: seen.append((a, b)))
            check("download ok", got.is_file() and got.read_bytes() == payload)
            check("download progress", bool(seen) and seen[-1][0] == len(payload))

            bad_info = updater.UpdateInfo(version="9.9.9", url=f"{base}/app.exe", sha256="0" * 64,
                                          size=len(payload))
            try:
                updater.download_update(bad_info, dest=Path(tempfile.mkdtemp()) / "x.exe")
                check("download sha mismatch rejected", False)
            except updater.UpdateError:
                check("download sha mismatch rejected", True)

            cancel = threading.Event()
            cancel.set()
            try:
                updater.download_update(info, dest=Path(tempfile.mkdtemp()) / "y.exe", cancel=cancel)
                check("download cancel", False)
            except updater.UpdateError:
                check("download cancel", True)
        finally:
            httpd.shutdown()

    # --- non https must be refused -----------------------------------------
    try:
        updater.check_for_update("http://example.com/latest.json", use_cache=False)
        check("reject plain http", False)
    except updater.UpdateError:
        check("reject plain http", True)

    # --- apply in dry-run only (no exe replacement) ------------------------
    fake_new = root_dir / "new.exe"
    fake_new.write_bytes(b"new")
    try:
        script_path = updater.apply_update(
            fake_new, dry_run=True, staging=Path(tempfile.mkdtemp())
        )
        check("apply dry-run writes script", script_path.is_file())
    except Exception as exc:  # noqa: BLE001
        check("apply dry-run writes script", False, str(exc))


def main() -> int:
    tests = [
        ("render", test_render),
        ("chunking", test_chunking),
        ("store+retrieval", test_store_and_retrieval),
        ("text extractors", test_text_extractors),
        ("api helpers", test_api_helpers),
        ("prompts", test_prompts),
        ("config", test_config),
        ("updater", test_updater),
    ]
    for name, fn in tests:
        print(f"\n[{name}]")
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            global FAIL
            FAIL += 1
            FAILURES.append(f"{name}: {exc}")
            import traceback

            traceback.print_exc()
    print(f"\n=== {PASS} passed, {FAIL} failed ===")
    if FAILURES:
        print("Failures:")
        for item in FAILURES:
            print(" -", item)
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
