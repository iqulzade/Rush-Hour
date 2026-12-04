"""Headless Chrome driven through its DevTools protocol, standard library only, for the page
tests: true phone emulation (Chrome's own window is never narrower than about 500 px),
waiting for a condition in the page, screenshots, and the console's errors and CSP reports.

Chrome binds the debugging port to 127.0.0.1; it lives as long as one Session, with a
throwaway profile and background networking switched off."""

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

BROWSERS = (Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
            Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
            Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),          # macOS
            *(Path(p) for p in map(shutil.which, ("google-chrome", "google-chrome-stable",   # Linux
                                                  "chromium", "chromium-browser")) if p))
BROWSER = next((p for p in BROWSERS if p.exists()), None)
QUIET = ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check", "--disable-extensions",
         "--disable-background-networking", "--disable-component-update", "--disable-sync", "--no-pings",
         "--disable-domain-reliability", "--disable-client-side-phishing-detection", "--metrics-recording-only",
         "--disable-features=Translate,OptimizationHints,MediaRouter", "--mute-audio", "--hide-scrollbars"]
if sys.platform.startswith("linux"):     # as root in a container, or where user namespaces are
    QUIET.append("--no-sandbox")         # locked: it only ever opens our own pages on 127.0.0.1
PHONE = {"width": 390, "height": 844, "deviceScaleFactor": 2, "mobile": True}
PROJECTOR = {"width": 1280, "height": 800, "deviceScaleFactor": 1, "mobile": False}


class WebSocket:
    """Just enough of RFC 6455 for one DevTools connection (text frames, client masking)."""

    def __init__(self, url):
        u = urlsplit(url)
        self.sock = socket.create_connection((u.hostname, u.port), timeout=60)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {u.path} HTTP/1.1\r\nHost: {u.hostname}:{u.port}\r\nUpgrade: websocket\r\n"
                           f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            head += self.sock.recv(1)
        assert b" 101 " in head.split(b"\r\n")[0], head
        self.buffer = b""

    def _read(self, n):
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("closed")
            self.buffer += chunk
        out, self.buffer = self.buffer[:n], self.buffer[n:]
        return out

    def send(self, text):
        data = text.encode()
        n = len(data)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + n.to_bytes(2, "big")
                                if n < 65536 else bytes([0x80 | 127]) + n.to_bytes(8, "big"))
        mask = os.urandom(4)
        self.sock.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def recv(self):
        message = b""
        while True:
            b0, b1 = self._read(2)
            n = b1 & 0x7F
            if n == 126:
                n = int.from_bytes(self._read(2), "big")
            elif n == 127:
                n = int.from_bytes(self._read(8), "big")
            message += self._read(n)
            if b0 & 0x80:
                return message.decode("utf-8")


def _port(port_file):
    """The DevTools port Chrome wrote, or None while it has not (yet) written it. Windows refuses
    to open a file that Chrome is still writing (PermissionError): then too, it is None."""
    try:
        first = port_file.read_text().split()[:1]
    except OSError:
        return None
    return int(first[0]) if first and first[0].isdigit() else None


class Session:
    """One headless Chrome with one page. send() waits for its answer; events are kept."""

    def __init__(self, start_timeout=30.0):
        self.dir = Path(tempfile.mkdtemp(prefix="cdp-"))
        self.proc = subprocess.Popen([str(BROWSER), *QUIET, "--remote-debugging-port=0",
                                      f"--user-data-dir={self.dir}", "about:blank"],
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        port_file = self.dir / "DevToolsActivePort"
        deadline = time.monotonic() + start_timeout
        while (port := _port(port_file)) is None:
            assert time.monotonic() < deadline, "the browser did not start"
            time.sleep(0.1)
        pages = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list"))
        self.ws = WebSocket(next(p for p in pages if p["type"] == "page")["webSocketDebuggerUrl"])
        self.n, self.events = 0, []
        for domain in ("Page", "Runtime", "Log"):
            self.send(f"{domain}.enable")

    def send(self, method, **params):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.n:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})
            self.events.append(msg)

    def evaluate(self, expression, gesture=False):
        """The expression's value. gesture: run it as a user's action (full screen, for one,
        is refused otherwise)."""
        r = self.send("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True,
                      userGesture=gesture)
        return r.get("result", {}).get("value")

    def open(self, url, device=PHONE, wait_for="true", timeout=15.0):
        """Load url as `device`; True once the JS expression wait_for is true, False on timeout."""
        self.send("Emulation.setDeviceMetricsOverride", **device)
        self.send("Emulation.setTouchEmulationEnabled", enabled=device["mobile"])
        self.send("Page.navigate", url=url)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.evaluate(f"document.readyState === 'complete' && !!({wait_for})"):
                return True
            time.sleep(0.2)
        return False

    def screenshot(self, path, full_page=True):
        if full_page:
            size = self.send("Page.getLayoutMetrics")["cssContentSize"]
            shot = self.send("Page.captureScreenshot", format="png", captureBeyondViewport=True,
                             clip={"x": 0, "y": 0, "width": size["width"], "height": size["height"], "scale": 1})
        else:
            shot = self.send("Page.captureScreenshot", format="png")
        Path(path).write_bytes(base64.b64decode(shot["data"]))

    def problems(self):
        """Console errors and warnings, uncaught exceptions, and CSP or network reports so far."""
        out = []
        for e in self.events:
            method, p = e.get("method"), e.get("params", {})
            if method == "Runtime.consoleAPICalled" and p["type"] in ("error", "warning", "assert"):
                out.append("console: " + " ".join(str(a.get("value", a.get("description", ""))) for a in p["args"]))
            elif method == "Runtime.exceptionThrown":
                out.append("exception: " + p["exceptionDetails"].get("exception", {}).get("description", "")[:300])
            elif method == "Log.entryAdded" and p["entry"]["level"] in ("error", "warning"):
                out.append(f"log ({p['entry']['source']}): {p['entry']['text'][:300]}")
        return out

    def close(self):
        try:
            self.send("Browser.close")
        except Exception:
            pass
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        shutil.rmtree(self.dir, ignore_errors=True)
