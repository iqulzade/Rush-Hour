"""N phones load the page and its files at once, as a class does when the QR goes up (PASS/FAIL
lines). It reads no secret and changes nothing.

    web-server\\.venv\\Scripts\\python web-server\\tools\\load_page.py [--phones 31] [--charts] [--local]

A phone loads the page and every file it may need: styles, scripts, fonts and the icon, about
0.2 MB. With --charts it also loads ECharts, which the Live tab's chart needs (1.1 MB more).
Like a browser, each phone asks for up to 6 files at a time, each phone on connections of its
own. Every file must arrive byte for byte as deploy\\web.ps1 ships HEAD
(check_online.page_files()). Cloudflare caches none of them, so every byte comes through the
tunnel from this server. --local asks the service on 127.0.0.1:8000 instead.
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

import httpx

WEB = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(WEB), str(WEB / "tools")]
from check_online import TLS, Report, page_files                  # noqa: E402
from public_dns import use_public_dns                             # noqa: E402

AT_ONCE = 6                        # a browser's connections to one name (HTTP/1.1)
LIMIT_S = 10                       # every phone has the page and all its files within this
CHARTS = "/static/vendor/echarts-6.1.0.min.js"


def phone_files(files, charts):
    """What a phone loads of (path, bytes) `files`: never the licence texts, ECharts only with
    `charts`."""
    return [(p, b) for p, b in files if not p.endswith(".txt") and (charts or p != CHARTS)]


async def one_phone(client, files):
    """(seconds until its last file, [(path, problem)]): every file, AT_ONCE at a time."""
    todo, bad, began = iter(files), [], time.monotonic()

    async def fetch():
        for path, body in todo:               # shared: each file is asked for once
            try:
                r = await client.get(path)
            except httpx.HTTPError as err:
                bad.append((path, type(err).__name__))
                continue
            if r.status_code != 200:
                bad.append((path, r.status_code))
            elif r.content != body:
                bad.append((path, "not the committed bytes"))

    await asyncio.gather(*(fetch() for _ in range(AT_ONCE)))
    return time.monotonic() - began, bad


async def load(phones, files, new_client, report):
    """`phones` phones load `files` at once; new_client() gives each its own client."""
    clients = [new_client() for _ in range(phones)]
    began = time.monotonic()
    try:
        results = await asyncio.gather(*(one_phone(c, files) for c in clients))
    finally:
        await asyncio.gather(*(c.aclose() for c in clients))
    took = max(time.monotonic() - began, 1e-3)        # Windows' clock steps by about 15 ms
    times = sorted(t for t, _ in results)
    bad = [problem for _, problems in results for problem in problems]
    size = sum(len(body) for _, body in files)
    report.check(not bad, f"{phones} phones got all {len(files)} files ({size / 1e6:.2f} MB each), "
                          f"byte for byte {bad[:3] or ''}".rstrip())
    report.info(f"{size * phones / 1e6:.1f} MB in {took:.1f} s: {size * phones / 1e6 / took:.1f} MB/s")
    report.check(times[-1] <= LIMIT_S, f"each phone had them in {times[len(times) // 2]:.1f} s (median), "
                                       f"{times[-1]:.1f} s at most (limit {LIMIT_S} s)")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--phones", type=int, default=31)
    parser.add_argument("--charts", action="store_true", help="also ECharts, as on the Live tab")
    parser.add_argument("--local", action="store_true", help="the service on 127.0.0.1:8000, not Cloudflare")
    parser.add_argument("--public-host", default="rush.baysarb.com")
    args = parser.parse_args()
    if args.local:
        url = "http://127.0.0.1:8000"
    else:
        url = f"https://{args.public_host}"
        use_public_dns(args.public_host)
    files = phone_files(page_files(), args.charts)
    report = Report()
    asyncio.run(load(args.phones, files, lambda: httpx.AsyncClient(
        base_url=url, headers={"Host": args.public_host}, verify=TLS, timeout=60), report))
    print("All checks passed." if not report.failures else f"{report.failures} check(s) FAILED.")
    return 1 if report.failures else 0


if __name__ == "__main__":
    sys.exit(main())
