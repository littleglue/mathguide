"""Regression tests for tools/release.py (offline, no network, no uploads).

Run with:  python tests/test_release.py
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import release  # noqa: E402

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


def main() -> int:
    # --- source file selection -------------------------------------------
    files = release.iter_source_files()
    names = {p.relative_to(release.ROOT).as_posix() for p in files}
    check("collects src", "src/mathai/app.py" in names)
    check("collects tools", "tools/release.py" in names)
    check("collects ci workflow", ".github/workflows/ci.yml" in names)
    check("excludes dist", not any(n.startswith("dist/") for n in names))
    check("excludes build work", not any(n.startswith("build/_work") for n in names))
    check("excludes pycache", not any("__pycache__" in n for n in names))
    check("excludes db", not any(n.endswith(".db") for n in names))
    check("excludes spec old", not any(n.endswith(".old") for n in names))

    # --- version parsing / manifest ---------------------------------------
    version = release.read_version()
    check("read_version", version.count(".") == 2, version)
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp) / "fake.exe"
        exe.write_bytes(b"payload" * 100)
        manifest = release.build_manifest(version, exe, "https://example.com/a.exe", "notes")
        check("manifest version", manifest["version"] == version)
        check("manifest sha", len(manifest["sha256"]) == 64)
        check("manifest size", manifest["size"] == exe.stat().st_size)
        check("manifest url", manifest["url"].endswith(".exe"))
        json.dumps(manifest)  # serialisable

    # --- version bump round-trip on a copy --------------------------------
    tracked = [release.PKG_INIT, release.ROOT / "pyproject.toml", release.ROOT / "build" / "version_gui.txt"]
    saved = {p: p.read_text(encoding="utf-8") for p in tracked}
    try:
        release.bump_version("9.8.7")
        check("bump init", '9.8.7' in release.PKG_INIT.read_text(encoding="utf-8"))
        check("bump pyproject",
              'version = "9.8.7"' in (release.ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        gui = (release.ROOT / "build" / "version_gui.txt").read_text(encoding="utf-8")
        check("bump version_gui", "9.8.7" in gui and "9, 8, 7, 0" in gui, gui[:0])
    finally:
        for path, content in saved.items():
            path.write_text(content, encoding="utf-8")

    # --- GitHub client with a local mock API ------------------------------
    import http.server
    import socketserver
    import threading

    calls: list[tuple[str, str, dict]] = []

    class MockAPI(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            calls.append(("GET", self.path, {}))
            if self.path == "/user":
                self._json({"login": "tester"})
            elif self.path == "/repos/tester/mathguide":
                self._json({"html_url": "https://github.com/tester/mathguide", "default_branch": "main"})
            elif "/git/commits/main" in self.path:
                self._json({"sha": "c0", "commit": {"tree": {"sha": "t0"}}})
            elif self.path.endswith("/releases/tags/v1.1.0"):
                self.send_error(404)
            else:
                self.send_error(404)

        def do_POST(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            calls.append(("POST", self.path, json.loads(body or b"{}")))
            if self.path.endswith("/git/blobs"):
                self._json({"sha": "b1"})
            elif self.path.endswith("/git/trees"):
                self._json({"sha": "t1"})
            elif self.path.endswith("/git/commits"):
                self._json({"sha": "c1"})
            elif self.path.endswith("/git/refs"):
                self._json({"ref": "refs/heads/main"})
            elif self.path.endswith("/releases"):
                self._json({"id": 7, "html_url": "https://example/r", "upload_url": "https://uploads/x{?name,label}"})
            else:
                self._json({"ok": True})

        def do_PATCH(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            calls.append(("PATCH", self.path, json.loads(body or b"{}")))
            if self.path.endswith("/git/refs/heads/main"):
                self._json({"ref": "refs/heads/main"})
            else:
                self._json({"ok": True})

        def do_PUT(self):  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length)
            calls.append(("PUT", self.path, json.loads(body or b"{}")))
            self._json({"ok": True})

        def _json(self, obj: dict) -> None:
            raw = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):  # silence
            pass

    with socketserver.TCPServer(("127.0.0.1", 0), MockAPI) as httpd:
        port = httpd.server_address[1]
        release.API = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            api = release.GitHub("dummy-token").bind("tester", "mathguide")
            me = api.me()
            check("api auth", me.login == "tester")
            info = api.repo_info("tester", "mathguide")
            check("api repo exists", info is not None and info.get("default_branch") == "main")
            missing = api.repo_info("tester", "nope")
            check("api missing repo", missing is None)
            tree = api.create_tree({"a.txt": "b1"}, base_tree="t0")
            check("api tree", tree == "t1")
            commit = api.create_commit("msg", tree, ["c0"])
            check("api commit", commit == "c1")
            api.set_main_ref(commit, exists=True)
            check("api ref patch", any(m == "PATCH" and "git/refs" in p for m, p, _ in calls))
            check("api release 404", api.release_by_tag("v1.1.0") is None)
        finally:
            httpd.shutdown()
            release.API = "https://api.github.com"

    print(f"\n=== {PASS} passed, {FAIL} failed ===")
    for item in FAILURES:
        print(" -", item)
    return 0 if FAIL == 0 else 1


def test_empty_repo_init() -> int:
    """Empty repositories reject /git/blobs with 409; init via Contents API."""
    import http.server
    import socketserver
    import threading

    state = {"initialized": False, "commits": []}

    class Mock(http.server.BaseHTTPRequestHandler):
        def _send(self, code, obj=None):
            raw = json.dumps(obj or {}).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/repos/o/empty/commits/main":
                if state["initialized"]:
                    self._send(200, {"sha": state["commits"][-1], "commit": {"tree": {"sha": "t0"}}})
                else:
                    self._send(409, {"message": "Git Repository is empty."})
            elif self.path == "/repos/o/empty/contents/README.md":
                self._send(200 if state["initialized"] else 404, {"sha": "r1"})
            else:
                self._send(404, {})

        def do_PUT(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            state["initialized"] = True
            state["commits"].append("init1")
            self._send(201, {"content": {"sha": "r1"}, "commit": {"sha": "init1"}})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            if self.path.endswith("/git/blobs"):
                self._send(409 if not state["initialized"] else 201, {"sha": "b1"})
            elif self.path.endswith("/git/trees"):
                self._send(201, {"sha": "t1"})
            elif self.path.endswith("/git/commits"):
                state["commits"].append("c2")
                self._send(201, {"sha": "c2"})
            elif self.path.endswith("/git/refs"):
                self._send(201, {})
            else:
                self._send(404, {})

        def do_PATCH(self):
            n = int(self.headers.get("Content-Length") or 0)
            self.rfile.read(n)
            self._send(200, {})

        def log_message(self, *a):
            pass

    with socketserver.TCPServer(("127.0.0.1", 0), Mock) as httpd:
        port = httpd.server_address[1]
        release.API = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            api = release.GitHub("x").bind("o", "empty")
            commit = release.publish_source(api, "release: test")
            check("empty repo init commit", commit == "c2", commit)
            check("empty repo initialized via contents", state["initialized"])
        finally:
            httpd.shutdown()
            release.API = "https://api.github.com"
    return 0


if __name__ == "__main__":
    # Run the standalone empty-repo regression before the main suite so both
    # results are accounted for; main() prints its own summary.
    test_rc = test_empty_repo_init()
    rc = main()
    if test_rc != 0:
        rc = 1
    raise SystemExit(rc)
