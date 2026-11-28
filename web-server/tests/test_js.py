"""The pages' JavaScript in a real browser: this server's Chrome (Edge where there is no
Chrome; on 10.13.2.3 headless Edge prints nothing), headless, on 127.0.0.1 only, with a
throwaway profile and its background networking switched off. Skipped without either.

1. tests/js/run.html runs the modules' tests and writes PASS/FAIL lines into the page.
2. The real page from the real app runs under its own CSP with no error in the console."""

import contextlib
import html
import http.server
import re
import socket
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

import pytest
import uvicorn

from app.main import STATIC

BROWSERS = (Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"))
BROWSER = next((p for p in BROWSERS if p.exists()), None)
pytestmark = pytest.mark.skipif(BROWSER is None, reason="needs Chrome or Edge")
JS_TESTS = Path(__file__).resolve().parent / "js"
QUIET = ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
         "--disable-background-networking", "--disable-component-update", "--disable-sync", "--no-pings",
         "--disable-domain-reliability", "--disable-client-side-phishing-detection", "--metrics-recording-only",
         "--disable-features=Translate,OptimizationHints,MediaRouter", "--mute-audio"]


def browser(url, profile, *extra, budget_ms=8000):
    """Load url in the headless browser; returns the finished process (stdout: the DOM, if asked).
    budget_ms: virtual time, for pages that finish loading; None for a page with an open stream
    (virtual time stands still while a request is open), which then gets real time instead."""
    wait = [f"--virtual-time-budget={budget_ms}"] if budget_ms else ["--timeout=6000"]
    return subprocess.run([str(BROWSER), *QUIET, f"--user-data-dir={profile}", *wait, *extra, url],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)


class Files(http.server.SimpleHTTPRequestHandler):
    """/static/ and /tests/js/ only, with the types browsers need for modules."""
    ROOTS = {"/static/": STATIC, "/tests/js/": JS_TESTS}
    extensions_map = {".js": "text/javascript", ".html": "text/html", ".css": "text/css", "": "application/octet-stream"}

    def translate_path(self, path):
        path = urllib.parse.unquote(urllib.parse.urlsplit(path).path)
        for prefix, root in self.ROOTS.items():
            if path.startswith(prefix):
                target = (root / path[len(prefix):]).resolve()
                if target.is_relative_to(root.resolve()) and target.is_file():
                    return str(target)
        return str(JS_TESTS / "no such file")

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def files_server():
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_the_modules_pass_their_tests_in_a_browser(tmp_path):
    with files_server() as base:
        run = browser(f"{base}/tests/js/run.html", tmp_path / "profile", "--dump-dom")
    text = html.unescape(run.stdout)
    done = re.search(r"DONE passed=(\d+) failed=(\d+)", text)
    assert done, (text[-1500:], run.stderr[-1500:])
    failures = re.findall(r"FAIL .*", text)
    assert not failures and done[2] == "0", failures
    assert int(done[1]) >= 18


@pytest.fixture
def app_url(make_app):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(make_app(), host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "uvicorn did not start"
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


def console_problems(stderr):
    """Console lines that report an error. A CSP violation reads "... violates the following
    Content Security Policy directive ..." (seen with a deliberate one, 28 Nov)."""
    return [line for line in stderr.splitlines() if "CONSOLE" in line
            and re.search(r"violates|Content Security Policy|Refused|Uncaught|Error|Failed", line)]


def test_the_page_runs_under_its_csp_without_errors(app_url, tmp_path):
    run = browser(f"{app_url}/", tmp_path / "profile", "--enable-logging=stderr", "--v=0", "--dump-dom", budget_ms=None)
    assert not console_problems(run.stderr), console_problems(run.stderr)
    dom = html.unescape(run.stdout)
    assert re.search(r'<time id="clock"[^>]*>\d\d:\d\d:\d\d</time>', dom), dom[:1500]   # the modules run
    # Chrome dumps the page at its load event, which can come before the stream's first
    # message: "connecting" or "live", never "lost". A stream the CSP blocked would show in the
    # console above; open, loss and reopen are tested in tests/js/net.test.js.
    dot = re.search(r'class="dot" data-conn="(\w+)"', dom)
    assert dot and dot[1] in ("connecting", "live"), dot and dot[0]


def test_the_console_check_sees_a_csp_violation(tmp_path):
    """The check above is not blind: an inline script under script-src 'none' is reported."""
    run = browser("data:text/html,<meta http-equiv='Content-Security-Policy' content=\"script-src 'none'\">"
                  "<script>1</script>", tmp_path / "profile", "--enable-logging=stderr", "--v=0", "--dump-dom",
                  budget_ms=None)
    assert console_problems(run.stderr), run.stderr[-500:]
