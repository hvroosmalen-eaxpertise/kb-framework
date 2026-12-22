"""
"Add a source": a small local server behind the wiki's upload page.

The page (``assets/javascripts/kb-upload.js``) sends a document or a web
address. The server puts the source in ``pipeline/inbox/`` and runs
``ingest.py`` on it, one source at a time, and reports the progress.

Usage:
    python upload.py --kb <path> serve [--port N]

Settings come from the KB's ``config/kb.yaml`` ``upload:`` block (see
DEFAULT_UPLOAD); every key is optional.

API (127.0.0.1 only):
    GET  /health                       name, accepted file types, size limit
    GET  /jobs                         recent jobs, newest first
    POST /upload?name=F[&overwrite=1]  the request body is the file
    POST /url    {url, overwrite?}     download a document or web page
    POST /retry  {id}                  run a failed or interrupted job again

This server changes the KB, so unlike the chat API it only accepts requests
from pages served on this machine: another web site open in the browser
cannot add sources.
"""

import re
import os
import sys
import json
import uuid
import argparse
import datetime
import threading
import subprocess
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from queue import Queue
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

import yaml

import webpage
from ingest import SOURCE_SUFFIXES, resolve_paths

DEFAULT_UPLOAD = {
    "port": 8005,          # the API listens on 127.0.0.1:<port>
    "max_mb": 100,         # largest document accepted
    "download_timeout": 60,
}

KEEP_JOBS = 50
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
CONTENT_TYPES = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "text/html": ".html",
    "application/xhtml+xml": ".html",
    "text/markdown": ".md",
}
# Text in ingest.py's output -> what the page shows while a job runs.
STEPS = [
    ("START ", "Reading the document"),
    ("EXTRACTED ", "Writing title, summary and tags"),
    ("WRITTEN ", "Updating the glossary"),
    ("DONE ", "Updating overviews and domain pages"),
    ("BUILD_START", "Building the site"),
    ("BUILD_OK", "Finishing"),
]


class UploadError(Exception):
    """A request that cannot be accepted; ``code`` is the HTTP status."""

    def __init__(self, message: str, code: int = 400):
        super().__init__(message)
        self.code = code


def load_config(kb_root: Path) -> dict:
    cfg_file = kb_root / "config" / "kb.yaml"
    kb_cfg = {}
    if cfg_file.exists():
        kb_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
    return {**DEFAULT_UPLOAD, **(kb_cfg.get("upload") or {}),
            "name": kb_cfg.get("name") or kb_root.resolve().name}


# ── Names and content ───────────────────────────────────────────────────────────

def safe_name(name: str) -> str:
    """A plain file name that is valid on Windows and usable in a URL."""
    name = unicodedata.normalize("NFC", str(name)).replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r'[\x00-\x1f\x7f<>:"|?*#%&\[\]]+', "-", name)
    stem, dot, suffix = name.rpartition(".")
    if not dot:
        stem, suffix = name, ""
    stem = re.sub(r"\s+", " ", stem).strip(" .~$-")[:120].strip(" .-")
    if not stem:
        raise UploadError("The file has no usable name.")
    if re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", stem):
        stem = f"source-{stem}"
    return f"{stem}.{suffix.lower()}" if suffix else stem


def slug(name: str) -> str:
    """The page name ingest.py derives from a file name."""
    return Path(name).stem.lower().replace(" ", "-")


def check_content(name: str, data: bytes) -> None:
    """Refuse a file that is not what its extension says."""
    suffix = Path(name).suffix
    if suffix not in SOURCE_SUFFIXES:
        raise UploadError(f"This file type is not supported. Use {', '.join(SOURCE_SUFFIXES)}.", 415)
    if not data.strip():
        raise UploadError("The file is empty.")
    ok = True
    if suffix == ".pdf":
        ok = b"%PDF-" in data[:1024]
    elif suffix == ".docx":
        ok = data.startswith(b"PK\x03\x04")
    elif suffix == ".md":
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            ok = False
    if not ok:
        raise UploadError(f"The content of this file is not a valid {suffix} document.", 415)


def page_url(rel: str) -> str:
    """docs-relative .md path -> site-relative URL (MkDocs use_directory_urls)."""
    return re.sub(r"(^|/)index$", r"\1", rel.removesuffix(".md")).rstrip("/") + "/"


# ── Download ────────────────────────────────────────────────────────────────────

def download(url: str, max_bytes: int, timeout: int) -> tuple[str, bytes, str]:
    """Fetch a web address: ``(file name, content, final url)``."""
    if not webpage.is_web_url(url):
        raise UploadError("Enter a full web address that starts with http:// or https://.")
    req = urllib.request.Request(url, headers={
        "User-Agent": webpage.USER_AGENT,
        "Accept": "text/html,application/pdf,text/markdown;q=0.9,*/*;q=0.5"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
            final, headers = resp.geturl(), resp.headers
    except urllib.error.HTTPError as e:
        raise UploadError(f"The site answered with HTTP {e.code}. If the page needs a login or "
                          "blocks downloads, save it as PDF and upload that.", 502) from e
    except (OSError, ValueError) as e:
        raise UploadError(f"Could not reach this address: {getattr(e, 'reason', e)}", 502) from e
    if len(data) > max_bytes:
        raise UploadError(f"The document is larger than {max_bytes // 2**20} MB.", 413)

    name = headers.get_filename() or unquote(urlsplit(final).path).rstrip("/").rsplit("/", 1)[-1]
    known = Path(name).suffix.lower()
    if data[:1024].lstrip().startswith(b"%PDF-"):
        suffix = ".pdf"
    else:
        suffix = CONTENT_TYPES.get(headers.get_content_type(), "")
        if not suffix and known in SOURCE_SUFFIXES:
            suffix = known
        elif headers.get_content_type() == "text/plain" and known == ".md":
            suffix = ".md"
    if not suffix:
        raise UploadError(f"This address gives a {headers.get_content_type()} file, which is not "
                          f"supported. Use {', '.join(SOURCE_SUFFIXES)}.", 415)

    if suffix == ".html":
        charset = headers.get_content_charset()
        if charset:                          # the file loses the HTTP header, so store UTF-8
            try:
                data = data.decode(charset).encode("utf-8")
            except (LookupError, UnicodeDecodeError):
                pass
        _, meta = _readable(data, final)
        stem = re.sub(r"[^\w]+", "-", meta.get("title", "").lower()).strip("-")[:80].strip("-")
        stem = stem or slug(name) or urlsplit(final).hostname
    else:
        stem = name[:-len(known)] if known in SOURCE_SUFFIXES else name
    return safe_name((stem or "document") + suffix), data, final


def _readable(data: bytes, url: str) -> tuple[str, dict]:
    try:
        return webpage.extract(data, url)
    except RuntimeError as e:
        text = str(e)
        raise UploadError(text[0].upper() + text[1:] + ".", 422) from e


# ── Jobs ────────────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


class UploadService:
    """The job list and the single worker that runs ingest.py."""

    ACTIVE = ("queued", "running")

    def __init__(self, kb_root: Path, cfg: dict, command=None, log=print):
        self.kb_root, self.cfg, self.log = Path(kb_root).resolve(), cfg, log
        self.paths = resolve_paths(self.kb_root)
        self.dir = self.paths["logs"] / "uploads"
        for d in (self.dir, *(self.paths[k] for k in ("inbox", "processed", "failed", "needs_ocr"))):
            d.mkdir(parents=True, exist_ok=True)
        self.command = command or [sys.executable, "-u",
                                   str(Path(__file__).resolve().parent / "ingest.py")]
        self.lock = threading.RLock()
        self.queue: Queue = Queue()
        self.state = self.dir / "jobs.json"
        try:
            self.jobs = json.loads(self.state.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self.jobs = []
        for job in self.jobs:
            # The previous server stopped with this job open. Its ingest may still be
            # finishing, so it is not restarted by itself; jobs_view() looks where the file is.
            if job["status"] in self.ACTIVE:
                job["status"] = "interrupted"
        threading.Thread(target=self._work, daemon=True).start()

    def _save(self) -> None:
        tmp = self.state.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.jobs, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.state)

    def _log_file(self, job: dict) -> Path:
        return self.dir / f"{job['id']}.log"

    def _output(self, job: dict) -> str:
        try:
            return self._log_file(job).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    # ── Adding ──────────────────────────────────────────────────────────────────

    def add(self, name: str, data: bytes, url: str | None = None, overwrite: bool = False) -> dict:
        name = safe_name(name)
        check_content(name, data)
        with self.lock:
            same = slug(name)
            if any(j["status"] in self.ACTIVE and slug(j["file"]) == same for j in self.jobs):
                raise UploadError(f"“{name}” is already being added.", 409)
            existing = next((p.name for key in ("processed", "inbox")
                             for p in self.paths[key].iterdir()
                             if p.is_file() and slug(p.name) == same), None)
            if existing and not overwrite:
                raise UploadError(f"“{existing}” is already in this knowledge base.", 409)
            for p in self.paths["inbox"].iterdir():       # an older copy that never got ingested
                if p.is_file() and slug(p.name) == same:
                    p.unlink()
            tmp = self.dir / f"{uuid.uuid4().hex}.part"
            tmp.write_bytes(data)
            os.replace(tmp, self.paths["inbox"] / name)
            job = {"id": uuid.uuid4().hex[:12], "file": name, "url": url, "status": "queued",
                   "created": _now()}
            self.jobs.append(job)
            self._trim()
            self._save()
        self.queue.put(job["id"])
        return self._view(job)

    def add_url(self, url: str, overwrite: bool = False) -> dict:
        name, data, final = download(url.strip(), int(self.cfg["max_mb"]) * 2**20,
                                     int(self.cfg["download_timeout"]))
        return self.add(name, data, final, overwrite)

    def retry(self, job_id: str) -> dict:
        with self.lock:
            job = next((j for j in self.jobs if j["id"] == job_id), None)
            if job is None:
                raise UploadError("This job is no longer known.", 404)
            self._settle(job)
            if job["status"] not in ("failed", "interrupted"):
                raise UploadError("Only a failed or interrupted job can run again.", 409)
            inbox, failed = (self.paths[k] / job["file"] for k in ("inbox", "failed"))
            if not inbox.exists():
                if not failed.exists():
                    raise UploadError("The file is gone. Add it again.", 410)
                os.replace(failed, inbox)
            job.update(status="queued", error=None)
            self._save()
        self.queue.put(job_id)
        return self._view(job)

    def _trim(self) -> None:
        for job in self.jobs[:-KEEP_JOBS]:
            if job["status"] not in self.ACTIVE:
                self.jobs.remove(job)
                self._log_file(job).unlink(missing_ok=True)

    # ── Running ─────────────────────────────────────────────────────────────────

    def _work(self) -> None:
        while True:
            job_id = self.queue.get()
            job = next((j for j in self.jobs if j["id"] == job_id), None)
            if job is None:
                continue
            try:
                self._run(job)
            except Exception as e:  # noqa: BLE001 — the worker must survive any job
                with self.lock:
                    job.update(status="failed", error=f"{type(e).__name__}: {e}", finished=_now())
                    self._save()

    def _run(self, job: dict) -> None:
        with self.lock:
            job.update(status="running", started=_now(), finished=None, error=None)
            self._save()
        self.log(f"ingest: {job['file']}")
        cmd = [*self.command, "--kb", str(self.kb_root),
               "--file", str(self.paths["inbox"] / job["file"])]
        if job.get("url"):
            cmd += ["--source-url", job["url"]]
        # Output goes to a file, not a pipe: when this server stops, a running ingest
        # can still finish instead of failing on its next print.
        with open(self._log_file(job), "w", encoding="utf-8") as out:
            code = subprocess.run(cmd, cwd=str(self.kb_root), stdin=subprocess.DEVNULL, stdout=out,
                                  stderr=subprocess.STDOUT,
                                  env={**os.environ, "PYTHONIOENCODING": "utf-8"}).returncode
        with self.lock:
            job["finished"] = _now()
            if not self._settle(job):
                job.update(status="failed", error=f"ingest.py stopped with exit code {code}")
            self._save()
        self.log(f"ingest: {job['file']} -> {job['status']}")

    def _settle(self, job: dict) -> bool:
        """Set the outcome of a finished job. ingest.py reports it by where it
        leaves the source (its exit code is 0 even when a source failed)."""
        if job["status"] not in ("running", "interrupted"):
            return True
        text = self._output(job)
        if (self.paths["inbox"] / job["file"]).exists() or not text:
            return False                                 # not finished
        if f"DONE {job['file']} " in text:
            m = re.search(r"\[INFO\] WRITTEN docs[\\/](.+\.md)\s*$", text, re.M)
            job.update(status="done", error=None,
                       page=page_url(m.group(1).replace("\\", "/")) if m else None)
            return True
        m = re.search(r"\[\w+\] (NEEDS_OCR|FAILED) .*?: (.+)$", text, re.M)
        if m:
            job.update(status="needs-ocr" if m.group(1) == "NEEDS_OCR" else "failed",
                       error=m.group(2).strip())
            return True
        return False

    # ── Reporting ───────────────────────────────────────────────────────────────

    def _view(self, job: dict) -> dict:
        view = dict(job)
        if job["status"] == "running":
            text = self._output(job)
            view["step"] = next((label for marker, label in reversed(STEPS) if marker in text),
                                "Starting")
        return view

    def jobs_view(self) -> list[dict]:
        with self.lock:
            for job in self.jobs:
                if job["status"] == "interrupted" and self._settle(job):
                    self._save()
            return [self._view(j) for j in reversed(self.jobs)]

    def health(self) -> dict:
        return {"status": "ok", "name": self.cfg["name"], "accept": list(SOURCE_SUFFIXES),
                "max_mb": int(self.cfg["max_mb"])}


# ── HTTP API ────────────────────────────────────────────────────────────────────

def _is_local(address: str) -> bool:
    try:
        return urlsplit(address).hostname in LOCAL_HOSTS
    except ValueError:
        return False


def make_handler(service: UploadService):
    class Handler(BaseHTTPRequestHandler):
        def _allowed(self) -> bool:
            """Browsers always send Origin with a cross-site request; Host guards
            against a foreign name that resolves to this machine."""
            origin = self.headers.get("Origin")
            return (_is_local("//" + (self.headers.get("Host") or ""))
                    and (origin is None or _is_local(origin)))

        def _headers(self, code: int, length: int = 0) -> None:
            self.send_response(code)
            origin = self.headers.get("Origin")
            if origin and _is_local(origin):
                self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Content-Length", str(length))

        def _send(self, code: int, obj: dict) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._headers(code, len(data))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.end_headers()
            self.wfile.write(data)

        def _body(self, limit: int) -> bytes:
            try:
                length = int(self.headers.get("Content-Length") or "")
            except ValueError:
                raise UploadError("Content-Length is missing.", 411) from None
            if not 0 <= length <= limit:
                raise UploadError(f"The document is larger than {limit // 2**20} MB.", 413)
            data = self.rfile.read(length)
            if len(data) != length:
                raise UploadError("The upload was cut off.")
            return data

        def _json(self) -> dict:
            try:
                req = json.loads(self._body(2**20) or b"{}")
            except ValueError as e:
                raise UploadError(f"Invalid JSON: {e}") from e
            if not isinstance(req, dict):
                raise UploadError("Expected a JSON object.")
            return req

        def _handle(self, action) -> None:
            if not self._allowed():
                return self._send(403, {"error": "Only pages on this computer may use this server."})
            try:
                result = action(urlsplit(self.path))
                self._send(200, result) if result is not None else self._send(
                    404, {"error": "not found"})
            except UploadError as e:
                self._send(e.code, {"error": str(e)})
            except Exception as e:  # noqa: BLE001 — report, don't drop the connection
                self._send(500, {"error": f"{type(e).__name__}: {e}"})

        def do_OPTIONS(self):
            self._headers(204 if self._allowed() else 403)
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self):
            self._handle(lambda url: {"/health": service.health,
                                      "/jobs": lambda: {"jobs": service.jobs_view()}}.get(
                                          url.path, lambda: None)())

        def do_POST(self):
            self._handle(self._post)

        def _post(self, url):
            if url.path == "/upload":
                query = parse_qs(url.query)
                data = self._body(int(service.cfg["max_mb"]) * 2**20)
                return service.add((query.get("name") or [""])[0], data,
                                   overwrite=query.get("overwrite") == ["1"])
            if url.path == "/url":
                req = self._json()
                return service.add_url(str(req.get("url") or ""), req.get("overwrite") is True)
            if url.path == "/retry":
                return service.retry(str(self._json().get("id") or ""))
            return None

        def log_message(self, fmt, *args):
            pass  # quiet; errors are returned to the page

    return Handler


def serve(kb_root: Path, port: int | None = None) -> None:
    cfg = load_config(kb_root)
    port = int(port or cfg["port"])
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(UploadService(kb_root, cfg)))
    print(f"{cfg['name']} upload API on http://127.0.0.1:{port}; Ctrl+C stops it")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local 'Add a source' server for a KB.")
    parser.add_argument("--kb", required=True, help="Path to the KB root")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_serve = sub.add_parser("serve", help="Serve the upload API")
    p_serve.add_argument("--port", type=int, help="Override upload.port")
    args = parser.parse_args(argv)
    serve(Path(args.kb), args.port)


if __name__ == "__main__":
    main()
