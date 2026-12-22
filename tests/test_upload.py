"""The "Add a source" server: names, checks, jobs and who may call it."""
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import upload
import upload_autostart

PDF = b"%PDF-1.4 test"

# Stands in for ingest.py: same arguments, log lines and file moves.
FAKE_INGEST = '''
import sys, pathlib, time
a = sys.argv
kb = pathlib.Path(a[a.index("--kb") + 1]); src = pathlib.Path(a[a.index("--file") + 1])
print("x [INFO] START " + src.name, flush=True)
if "slow" in src.name: time.sleep(1)
if "crash" in src.name: sys.exit(3)
if "bad" in src.name:
    src.replace(kb / "pipeline/failed" / src.name); print(f"x [ERROR] FAILED {src.name}: broken file"); sys.exit(0)
if "scan" in src.name:
    src.replace(kb / "pipeline/needs-ocr" / src.name); print(f"x [WARN] NEEDS_OCR {src.name}: unreadable"); sys.exit(0)
print("x [INFO] WRITTEN docs\\\\reports\\\\2026\\\\" + src.stem.lower().replace(" ", "-") + ".md")
src.replace(kb / "pipeline/processed" / src.name)
print(f"x [INFO] DONE {src.name} -> x.md")
print("url=" + (a[a.index("--source-url") + 1] if "--source-url" in a else ""))
'''


@pytest.fixture
def service(tmp_path):
    script = tmp_path / "fake_ingest.py"
    script.write_text(FAKE_INGEST, encoding="utf-8")
    kb = tmp_path / "kb"
    kb.mkdir()
    return upload.UploadService(kb, upload.load_config(kb), command=[sys.executable, str(script)],
                                log=lambda *_: None)


def _finish(service, job_id):
    for _ in range(200):
        job = next(j for j in service.jobs_view() if j["id"] == job_id)
        if job["status"] not in service.ACTIVE:
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


@pytest.mark.parametrize("name, safe", [
    ("Report 2026.PDF", "Report 2026.pdf"),
    ("..\\..\\config\\kb.md", "kb.md"),
    ("../../etc/x.md", "x.md"),
    ("~$lock.docx", "lock.docx"),
    ("a#b%20[c]?.pdf", "a-b-20-c.pdf"),
    ("con.pdf", "source-con.pdf"),
])
def test_safe_name(name, safe):
    assert upload.safe_name(name) == safe


def test_safe_name_empty():
    with pytest.raises(upload.UploadError):
        upload.safe_name("../.pdf")


@pytest.mark.parametrize("name, data", [
    ("a.exe", b"MZ"), ("a.pdf", b"<html>"), ("a.docx", b"text"), ("a.md", b"\xff\xfe"), ("a.md", b"  ")])
def test_check_content_refuses(name, data):
    with pytest.raises(upload.UploadError):
        upload.check_content(name, data)


@pytest.mark.parametrize("rel, url", [
    ("reports/2026/a.md", "reports/2026/a/"), ("domains/x/index.md", "domains/x/")])
def test_page_url(rel, url):
    assert upload.page_url(rel) == url


def test_job_done_links_page(service):
    job = _finish(service, service.add("My Report.pdf", PDF)["id"])
    assert (job["status"], job["page"]) == ("done", "reports/2026/my-report/")


@pytest.mark.parametrize("name, status, error", [
    ("bad.pdf", "failed", "broken file"), ("scan.pdf", "needs-ocr", "unreadable"),
    ("crash.pdf", "failed", "exit code 3")])
def test_job_outcomes(service, name, status, error):
    job = _finish(service, service.add(name, PDF)["id"])
    assert job["status"] == status and error in job["error"]


def test_retry_takes_file_back_from_failed(service):
    first = _finish(service, service.add("bad.pdf", PDF)["id"])
    service.retry(first["id"])
    assert _finish(service, first["id"])["status"] == "failed"
    assert (service.paths["failed"] / "bad.pdf").exists()


def test_known_source_needs_overwrite(service):
    _finish(service, service.add("My Report.pdf", PDF)["id"])
    with pytest.raises(upload.UploadError) as e:
        service.add("my report.docx", b"PK\x03\x04")
    assert e.value.code == 409
    assert _finish(service, service.add("my report.pdf", PDF, overwrite=True)["id"])["status"] == "done"


def test_active_source_cannot_be_overwritten(service):
    job = service.add("slow.pdf", PDF)
    with pytest.raises(upload.UploadError):
        service.add("slow.pdf", PDF, overwrite=True)
    _finish(service, job["id"])


def test_restart_marks_open_jobs_interrupted(service):
    inbox = service.paths["inbox"] / "late.pdf"
    inbox.write_bytes(PDF)
    service.state.write_text(json.dumps([
        {"id": "a", "file": "late.pdf", "url": None, "status": "queued", "created": ""},
        {"id": "b", "file": "ok.pdf", "url": None, "status": "running", "created": ""}]))
    (service.dir / "b.log").write_text(
        "x [INFO] WRITTEN docs/reports/2026/ok.md\nx [INFO] DONE ok.pdf → ok.md\n", encoding="utf-8")
    again = upload.UploadService(service.kb_root, service.cfg, command=service.command, log=lambda *_: None)
    jobs = {j["id"]: j for j in again.jobs_view()}
    assert jobs["a"]["status"] == "interrupted"
    assert (jobs["b"]["status"], jobs["b"]["page"]) == ("done", "reports/2026/ok/")
    again.retry("a")
    assert _finish(again, "a")["status"] == "done"


# ── HTTP ────────────────────────────────────────────────────────────────────────

def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


@pytest.fixture
def api(service):
    server, base = _serve(upload.make_handler(service))
    yield base
    server.shutdown()


@pytest.fixture
def site():
    class Site(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/missing":
                return self.send_error(404)
            kind, body = {"/pdf/1234": ("application/pdf", PDF),
                          "/x.zip": ("application/zip", b"PK"),
                          "/empty": ("text/html", b"<html></html>")}[self.path]
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    server, base = _serve(Site)
    yield base
    server.shutdown()


def _post(url, data, **headers):
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_http_upload(api, service):
    code, job = _post(api + "/upload?name=a%20b.pdf", PDF, Origin="http://127.0.0.1:8002")
    assert code == 200 and job["file"] == "a b.pdf"
    assert _finish(service, job["id"])["status"] == "done"


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"}, {"Origin": "null"}, {"Host": "evil.example:8005"}])
def test_http_refuses_other_sites(api, service, headers):
    code, _ = _post(api + "/upload?name=a.pdf", PDF, **headers)
    assert code == 403 and service.jobs == []


def test_http_size_limit(api, service):
    service.cfg["max_mb"] = 0
    assert _post(api + "/upload?name=a.pdf", PDF)[0] == 413


def test_http_url(api, service, site):
    code, job = _post(api + "/url", json.dumps({"url": site + "/pdf/1234"}).encode())
    assert code == 200 and job["file"] == "1234.pdf"
    _finish(service, job["id"])
    assert f"url={site}/pdf/1234" in (service.dir / f"{job['id']}.log").read_text()


@pytest.mark.parametrize("path, code", [("/missing", 502), ("/x.zip", 415), ("/empty", 422)])
def test_http_url_errors(api, site, path, code):
    if path == "/empty":
        pytest.importorskip("trafilatura")
    assert _post(api + "/url", json.dumps({"url": site + path}).encode())[0] == code


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://x.org/a.pdf", "x", ""])
def test_http_url_scheme(api, url):
    assert _post(api + "/url", json.dumps({"url": url}).encode())[0] == 400


def test_autostart_needs_upload_block(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "kb.yaml").write_text("chat:\n  port: 1\n", encoding="utf-8")
    assert upload_autostart.start(tmp_path, "serve", log=lambda *_: None) is None
