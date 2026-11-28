"""The pages (build step 5): served from web-server/static and web-server/admin with their own
CSP, no file outside those folders reachable, and the admin page only on the admin name."""

import re

import pytest
from conftest import AUTH, TOKEN, ready
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import ADMIN, STATIC, create_app
from app.security import PAGE_CSP

PUBLIC, ADMIN_NAME = "rush.test", "127.0.0.1"
METHODS = ("GET", "POST", "PUT", "DELETE", "HEAD", "OPTIONS")
HTML = sorted(STATIC.rglob("*.html")) + sorted(ADMIN.rglob("*.html"))


@pytest.fixture
def local(make_app):
    with TestClient(make_app()) as client:
        yield client


@pytest.fixture
def service(tmp_path, clock):
    settings = Settings(nats_password="p" * 20, admin_token=TOKEN, cookie_key=bytes(range(32)),
                        db_path=tmp_path / "rush.db", cookie_secure=True, public_host=PUBLIC,
                        admin_host=ADMIN_NAME, durable="rush-service")
    app = create_app(settings, clock_us=clock, background=False)
    ready(app.state.game)
    with TestClient(app) as client:
        yield client


def page_headers_ok(r):
    assert r.headers["content-security-policy"] == PAGE_CSP
    assert r.headers.get_list("cache-control") == ["no-cache"]
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "screen-wake-lock=(self)" in r.headers["permissions-policy"]


# ---- the public page and its files ------------------------------------------------------

def test_the_page_is_index_html_with_its_own_policy(local):
    r = local.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert r.content == (STATIC / "index.html").read_bytes()
    page_headers_ok(r)
    assert r.headers["etag"]                                     # a phone asks again cheaply


@pytest.mark.parametrize("path, kind", [
    ("/static/js/app.js", "text/javascript"), ("/static/css/site.css", "text/css"),
    ("/static/fonts/courier-prime-400-latin.woff2", "font/woff2"), ("/static/favicon.svg", "image/svg+xml"),
    ("/static/vendor/echarts-6.1.0.min.js", "text/javascript"), ("/static/fonts/caladea-OFL.txt", "text/plain"),
])
def test_files_have_their_types_whatever_windows_says(local, path, kind):
    r = local.get(path)
    assert r.status_code == 200 and r.headers["content-type"].split(";")[0] == kind
    page_headers_ok(r)


@pytest.mark.parametrize("path", [
    "/static/", "/static/js/", "/static/../app/config.py", "/static/..%2fapp%2fconfig.py",
    "/static/%2e%2e/%2e%2e/web-server/secrets/dev.env", "/static/..%5c..%5cweb-server%5csecrets%5cdev.env",
    "/static/admin/index.html", "/index.html/../app/main.py",
    "/secrets/dev.env", "/app/config.py", "/data/rush.db", "/static/nothing.js",
])
def test_nothing_outside_the_folders_and_no_listings(local, path):
    r = local.get(path)
    assert r.status_code == 404, (path, r.status_code)
    assert "RUSH_" not in r.text and "import" not in r.text


def test_the_data_routes_keep_their_own_policy(local):
    r = local.get("/api/state")
    assert r.headers["content-security-policy"] == "default-src 'none'; frame-ancestors 'none'"
    assert r.headers.get_list("cache-control") == ["no-store"] and "permissions-policy" not in r.headers


# ---- the HTML itself ------------------------------------------------------------------------

@pytest.mark.parametrize("path", HTML, ids=lambda p: p.name)
def test_no_inline_code_and_nothing_from_elsewhere(path):
    """The CSP forbids inline scripts and styles; a page that used them would break."""
    html = path.read_text(encoding="utf-8")
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html), "an inline script"
    assert not re.search(r"<style\b|\sstyle=|\son[a-z]+=", html, re.I), "an inline style or handler"
    assert not re.search(r"(src|href)=\"(https?:)?//", html), "a file from another site"


# ---- the admin page --------------------------------------------------------------------------

def test_the_admin_page_locally(local):
    r = local.get("/admin", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"].endswith("/admin/")
    r = local.get("/admin/")
    assert r.status_code == 200 and "Rush Hour" in r.text
    page_headers_ok(r)


def test_the_admin_page_only_on_the_admin_name(service):
    missing = service.get(f"http://{PUBLIC}/api/nothing").json()
    for path in ("/admin", "/admin/", "/admin/index.html", "/%61dmin/", "/admin%2Findex.html",
                 "/static/../admin/index.html"):         # clients turn the last into /admin/index.html
        for method in METHODS:
            r = service.request(method, f"http://{PUBLIC}{path}", headers=AUTH)
            assert r.status_code == 404, (method, path, r.status_code)
        assert service.get(f"http://{PUBLIC}{path}").json() == missing
    assert service.get(f"http://{ADMIN_NAME}/admin/").status_code == 200
    assert service.get(f"http://{ADMIN_NAME}:8000/admin/").status_code == 200


def test_the_admin_page_never_through_cloudflare(service):
    r = service.get(f"http://{ADMIN_NAME}/admin/", headers={"CF-Connecting-IP": "203.0.113.9"})
    assert r.status_code == 404


def test_the_join_qr_links_the_public_name_and_the_admin_files_stay_local(service):
    r = service.get(f"http://{ADMIN_NAME}/api/admin/qr", headers=AUTH).json()
    assert r["link"] == f"https://{PUBLIC}/#game&pin={r['link'][-6:]}"
    assert service.get(f"http://{PUBLIC}/api/admin/qr", headers=AUTH).status_code == 404
    for path, kind in (("/admin/admin.js", "text/javascript"), ("/admin/admin-view.js", "text/javascript"),
                       ("/admin/admin.css", "text/css")):
        assert service.get(f"http://{PUBLIC}{path}").status_code == 404
        local = service.get(f"http://{ADMIN_NAME}{path}")
        assert local.status_code == 200 and local.headers["content-type"].startswith(kind)


def test_the_public_page_in_service_mode(service):
    r = service.get(f"http://{PUBLIC}/")
    assert r.status_code == 200 and r.headers["strict-transport-security"] == "max-age=86400"
    page_headers_ok(r)
    assert service.get("http://evil.test/").status_code == 400                   # names still checked
