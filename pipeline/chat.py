"""
"Ask the KB" chatbot: a local question-answering service over a KB's pages.

The KB's Markdown pages are cut into chunks, embedded with a local Ollama
embedding model and kept in ``<kb>/.chat-index/``. A question is embedded the
same way, the closest chunks are looked up, and a local Ollama chat model
writes an answer that cites them. Everything runs on the user's own machine;
nothing is sent to an external service.

Usage:
    python chat.py --kb <path> serve           # (re)index if needed, then serve the API
    python chat.py --kb <path> index [--full]  # build or update the index only
    python chat.py --kb <path> ask "question"  # one answer on the command line

Settings come from the KB's ``config/kb.yaml`` ``chat:`` block (see
DEFAULT_CHAT); every key is optional. The widget that talks to the API is
``assets/javascripts/kb-chat.js``.

Only the standard library and numpy are used (numpy already comes with
docling), so the chatbot needs no extra packages.
"""

import re
import sys
import json
import fnmatch
import hashlib
import argparse
import threading
import urllib.error
import urllib.request
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import yaml


DEFAULT_CHAT = {
    "host": "http://localhost:11434",   # Ollama
    "model": "qwen3.5:4b",              # writes the answers
    "embed_model": "nomic-embed-text",  # embeds chunks and questions
    "port": 8001,                       # the API listens on 127.0.0.1:<port>
    "top_k": 6,                         # chunks given to the model per question
    "num_ctx": 8192,
    "temperature": 0.2,
    "max_tokens": 1024,
    "timeout": 300,
    "chunk_chars": 1500,
    "exclude": ["catalog.md", "cross-reference-matrix.md", "tags.md"],
}

INDEX_DIR = ".chat-index"
INDEX_VERSION = 1

SYSTEM_PROMPT = """You are the assistant of the knowledge base "{name}".
Answer the question using ONLY the numbered sources below.
Cite the sources you use inline as [1], [2], and so on.
If the sources do not contain the answer, say so plainly instead of guessing.
Answer in the language of the question. Be concise but complete."""


# ── Config ──────────────────────────────────────────────────────────────────────

def load_config(kb_root: Path) -> dict:
    """The KB's `chat:` block over DEFAULT_CHAT, plus the KB name and docs dir."""
    cfg_file = kb_root / "config" / "kb.yaml"
    kb_cfg = {}
    if cfg_file.exists():
        kb_cfg = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
    chat = {**DEFAULT_CHAT, **(kb_cfg.get("chat") or {})}
    chat["name"] = kb_cfg.get("name") or kb_root.resolve().name
    chat["docs"] = kb_root / "docs"
    chat["index_dir"] = kb_root / INDEX_DIR
    return chat


# ── Pages → chunks ──────────────────────────────────────────────────────────────

FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)
HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$", re.MULTILINE)


def split_frontmatter(text: str) -> tuple[dict, str]:
    m = FRONTMATTER.match(text)
    if not m:
        return {}, text
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError:
        fm = {}
    return (fm if isinstance(fm, dict) else {}), text[m.end():]


def clean_markdown(body: str) -> str:
    """Drop what carries no meaning for retrieval: images, HTML, markers, wikilink syntax."""
    body = re.sub(r"<!--.*?-->", "", body, flags=re.DOTALL)
    body = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", body)              # images
    body = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", body)           # [text](url) -> text
    body = re.sub(r"\[\[([^\]|]+)\|([^\]]+)\]\]", r"\2", body)     # [[target|label]]
    body = re.sub(r"\[\[([^\]]+)\]\]", r"\1", body)                # [[target]]
    body = re.sub(r"</?[a-zA-Z][^>]*>", "", body)                  # HTML tags
    body = re.sub(r"[ \t]+\n", "\n", body)
    body = re.sub(r"\n{3,}", "\n\n", body)
    return body.strip()


def page_url(rel: str) -> str:
    """docs-relative .md path -> site-relative URL (MkDocs use_directory_urls)."""
    stem = rel[:-3] if rel.endswith(".md") else rel
    if stem == "index":
        return ""
    if stem.endswith("/index"):
        return stem[: -len("index")]
    return stem + "/"


def _sections(body: str) -> list[tuple[str, str]]:
    """[(heading, text)] split on Markdown headings; text before the first is ''."""
    out, last, heading = [], 0, ""
    for m in HEADING.finditer(body):
        out.append((heading, body[last:m.start()]))
        heading, last = m.group(2).strip(), m.end()
    out.append((heading, body[last:]))
    return [(h, t.strip()) for h, t in out if t.strip()]


def _pack(text: str, size: int) -> list[str]:
    """Pack paragraphs into pieces of at most ``size`` chars; split longer ones."""
    pieces, cur = [], ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        while len(para) > size:                  # an over-long paragraph or table
            cut = para.rfind("\n", 0, size)
            if cut < size // 2:
                cut = para.rfind(" ", 0, size)
            if cut < size // 2:
                cut = size
            if cur:
                pieces.append(cur)
                cur = ""
            pieces.append(para[:cut].strip())
            para = para[cut:].strip()
        if cur and len(cur) + 2 + len(para) > size:
            pieces.append(cur)
            cur = ""
        cur = f"{cur}\n\n{para}" if cur else para
    if cur:
        pieces.append(cur)
    return pieces


def page_chunks(rel: str, text: str, size: int) -> list[dict]:
    """Chunks of one page, each with the page title, nearest heading and URL."""
    fm, body = split_frontmatter(text)
    body = clean_markdown(body)
    title = str(fm.get("title") or "").strip()
    if not title:
        m = HEADING.search(body)
        title = m.group(2).strip() if m else Path(rel).stem.replace("-", " ")
    chunks = []
    summary = str(fm.get("summary") or "").strip()
    if summary:
        chunks.append({"heading": "Summary", "text": summary})
    for heading, section in _sections(body):
        for piece in _pack(section, size):
            chunks.append({"heading": heading, "text": piece})
    url = page_url(rel)
    return [{"file": rel, "title": title, "url": url, **c} for c in chunks]


def list_pages(docs: Path, exclude: list[str]) -> list[str]:
    """docs-relative paths of every Markdown page that should be indexed."""
    rels = []
    for p in sorted(docs.rglob("*.md")):
        rel = p.relative_to(docs).as_posix()
        if any(part.startswith(".") for part in rel.split("/")):
            continue
        if any(fnmatch.fnmatch(rel, pat) for pat in exclude):
            continue
        rels.append(rel)
    return rels


# ── Ollama ──────────────────────────────────────────────────────────────────────

def _post(url: str, payload: dict, timeout: float) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Ollama HTTP {e.code} at {url}: {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Ollama unreachable at {url}: {e.reason}. Is Ollama running?") from e


def ollama_embed(texts: list[str], cfg: dict) -> np.ndarray:
    """Embed texts in one call to Ollama's /api/embed; rows are L2-normalised."""
    body = _post(f"{cfg['host'].rstrip('/')}/api/embed",
                 {"model": cfg["embed_model"], "input": texts}, cfg["timeout"])
    vecs = np.asarray(body.get("embeddings") or [], dtype=np.float32)
    if vecs.shape[0] != len(texts):
        raise RuntimeError(f"Ollama returned {vecs.shape[0]} embeddings for {len(texts)} texts "
                           f"(model {cfg['embed_model']}; is it pulled?)")
    norms = np.linalg.norm(vecs, axis=1, keepdims=True)
    return vecs / np.where(norms == 0, 1, norms)


def ollama_chat(system: str, user: str, cfg: dict) -> str:
    body = _post(f"{cfg['host'].rstrip('/')}/api/chat", {
        "model": cfg["model"],
        "stream": False,
        "think": False,  # qwen3-family reasoning off: faster, and the answer is all we show
        "options": {"num_ctx": cfg["num_ctx"], "temperature": cfg["temperature"],
                    "num_predict": cfg["max_tokens"]},
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": user}],
    }, cfg["timeout"])
    content = (body.get("message") or {}).get("content") or ""
    content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    if not content:
        raise RuntimeError(f"Ollama gave an empty answer (model {cfg['model']}): {body.get('error', '')}")
    return content


# nomic-embed-text is trained with these task prefixes; other embedding models
# (bge-m3, a multilingual one that suits Dutch questions) get the plain text.
def _uses_prefixes(cfg: dict) -> bool:
    return str(cfg.get("embed_model", "")).startswith("nomic-embed")


def _doc_text(c: dict, cfg: dict) -> str:
    head = c["title"] + (f" - {c['heading']}" if c["heading"] else "")
    text = f"{head}\n{c['text']}"
    return f"search_document: {text}" if _uses_prefixes(cfg) else text


def _query_text(q: str, cfg: dict) -> str:
    return f"search_query: {q}" if _uses_prefixes(cfg) else q


# ── Index ───────────────────────────────────────────────────────────────────────

class Index:
    """Chunks + their vectors, persisted as meta.json + vectors.npy in INDEX_DIR."""

    def __init__(self, chunks=None, vectors=None, files=None, embed_model=""):
        self.chunks = chunks or []
        self.vectors = vectors if vectors is not None else np.zeros((0, 0), np.float32)
        self.files = files or {}          # rel -> sha256 of the page text
        self.embed_model = embed_model

    @classmethod
    def load(cls, index_dir: Path) -> "Index":
        meta_f, vec_f = index_dir / "meta.json", index_dir / "vectors.npy"
        if not meta_f.exists() or not vec_f.exists():
            return cls()
        meta = json.loads(meta_f.read_text(encoding="utf-8"))
        if meta.get("version") != INDEX_VERSION:
            return cls()
        vectors = np.load(vec_f)
        if len(meta["chunks"]) != vectors.shape[0]:
            return cls()
        return cls(meta["chunks"], vectors, meta["files"], meta.get("embed_model", ""))

    def save(self, index_dir: Path) -> None:
        index_dir.mkdir(parents=True, exist_ok=True)
        np.save(index_dir / "vectors.npy", self.vectors)
        (index_dir / "meta.json").write_text(json.dumps({
            "version": INDEX_VERSION, "embed_model": self.embed_model,
            "files": self.files, "chunks": self.chunks}, ensure_ascii=False), encoding="utf-8")

    def search(self, qvec: np.ndarray, k: int) -> list[tuple[float, dict]]:
        if not self.chunks:
            return []
        scores = self.vectors @ qvec
        order = np.argsort(-scores)[:k]
        return [(float(scores[i]), self.chunks[i]) for i in order]


def build_index(cfg: dict, old: Index | None = None, embed=ollama_embed,
                full: bool = False, batch: int = 32, log=print) -> tuple[Index, dict]:
    """Bring the index in line with docs/: re-embed only pages whose text changed.

    Returns the new index and counts {pages, changed, removed, chunks}.
    """
    docs = Path(cfg["docs"])
    old = old if (old and not full and old.embed_model == cfg["embed_model"]) else Index()
    rels = list_pages(docs, cfg["exclude"])
    texts = {r: (docs / r).read_text(encoding="utf-8", errors="replace") for r in rels}
    hashes = {r: hashlib.sha256(t.encode("utf-8")).hexdigest() for r, t in texts.items()}
    changed = [r for r in rels if old.files.get(r) != hashes[r]]
    removed = [r for r in old.files if r not in hashes]

    keep = [i for i, c in enumerate(old.chunks) if c["file"] in hashes and c["file"] not in changed]
    chunks = [old.chunks[i] for i in keep]
    parts = [old.vectors[keep]] if keep else []

    new_chunks = [c for r in changed for c in page_chunks(r, texts[r], cfg["chunk_chars"])]
    for start in range(0, len(new_chunks), batch):
        part = new_chunks[start:start + batch]
        parts.append(embed([_doc_text(c, cfg) for c in part], cfg))
        if log and len(new_chunks) > batch:
            log(f"  embedded {min(start + batch, len(new_chunks))}/{len(new_chunks)} chunks")
    chunks += new_chunks

    vectors = np.vstack(parts).astype(np.float32) if parts else np.zeros((0, 0), np.float32)
    index = Index(chunks, vectors, hashes, cfg["embed_model"])
    return index, {"pages": len(rels), "changed": len(changed),
                   "removed": len(removed), "chunks": len(chunks)}


def docs_changed_since(cfg: dict, index: Index) -> bool:
    """Cheap check (paths + sizes + mtimes vs the index file) for edits since indexing."""
    meta_f = Path(cfg["index_dir"]) / "meta.json"
    if not meta_f.exists():
        return True
    stamp = meta_f.stat().st_mtime
    docs = Path(cfg["docs"])
    rels = list_pages(docs, cfg["exclude"])
    if set(rels) != set(index.files):
        return True
    return any((docs / r).stat().st_mtime > stamp for r in rels)


# ── Answering ───────────────────────────────────────────────────────────────────

def build_prompt(question: str, hits: list[tuple[float, dict]]) -> str:
    blocks = []
    for n, (_, c) in enumerate(hits, 1):
        head = c["title"] + (f" - {c['heading']}" if c["heading"] else "")
        blocks.append(f"[{n}] {head}\n{c['text']}")
    return "Sources:\n\n" + "\n\n---\n\n".join(blocks) + f"\n\nQuestion: {question}"


def citations(hits: list[tuple[float, dict]]) -> list[dict]:
    """One entry per source number, in the order the prompt numbered them."""
    return [{"n": n, "title": c["title"], "heading": c["heading"], "url": c["url"],
             "file": c["file"], "score": round(s, 3)} for n, (s, c) in enumerate(hits, 1)]


def answer(question: str, index: Index, cfg: dict, top_k: int | None = None,
           embed=ollama_embed, chat=ollama_chat) -> dict:
    question = question.strip()
    if not question:
        raise ValueError("empty question")
    if not index.chunks:
        return {"answer": "The knowledge base index is empty.", "citations": []}
    qvec = embed([_query_text(question, cfg)], cfg)[0]
    hits = index.search(qvec, int(top_k or cfg["top_k"]))
    text = chat(SYSTEM_PROMPT.format(name=cfg["name"]), build_prompt(question, hits), cfg)
    return {"answer": text, "citations": citations(hits)}


# ── HTTP API ────────────────────────────────────────────────────────────────────

class ChatService:
    """Holds the index; refreshes it before a question when pages changed."""

    def __init__(self, cfg: dict, embed=ollama_embed, chat=ollama_chat, log=print):
        self.cfg, self.embed, self.chat, self.log = cfg, embed, chat, log
        self.lock = threading.Lock()
        self.index = Index.load(Path(cfg["index_dir"]))

    def refresh(self, full: bool = False) -> dict:
        with self.lock:
            if not full and self.index.chunks and not docs_changed_since(self.cfg, self.index):
                return {"changed": 0, "removed": 0, "chunks": len(self.index.chunks)}
            index, stats = build_index(self.cfg, self.index, self.embed, full=full, log=self.log)
            index.save(Path(self.cfg["index_dir"]))
            self.index = index
            if stats["changed"] or stats["removed"]:
                self.log(f"index: {stats['changed']} pages re-indexed, {stats['removed']} removed, "
                         f"{stats['chunks']} chunks")
            return stats

    def query(self, q: str, top_k=None) -> dict:
        try:
            self.refresh()
        except RuntimeError as e:          # keep answering from the old index
            self.log(f"index refresh failed: {e}")
        return answer(q, self.index, self.cfg, top_k, self.embed, self.chat)

    def health(self) -> dict:
        return {"status": "ok", "name": self.cfg["name"], "model": self.cfg["model"],
                "chunks": len(self.index.chunks), "pages": len(self.index.files)}


def make_handler(service: ChatService):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, obj: dict):
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(data)

        def do_OPTIONS(self):
            self.send_response(204)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type")
            self.end_headers()

        def do_GET(self):
            if self.path.rstrip("/") in ("", "/health"):
                return self._send(200, service.health())
            self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path.rstrip("/") not in ("/query", "/reindex"):
                return self._send(404, {"error": "not found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
                req = json.loads(self.rfile.read(length) or b"{}")
                if self.path.rstrip("/") == "/reindex":
                    return self._send(200, service.refresh(full=bool(req.get("full"))))
                self._send(200, service.query(str(req.get("q") or ""), req.get("top_k")))
            except ValueError as e:
                self._send(400, {"error": str(e)})
            except RuntimeError as e:
                self._send(503, {"error": str(e)})
            except Exception as e:  # noqa: BLE001 — report, don't drop the connection
                self._send(500, {"error": f"{type(e).__name__}: {e}"})

        def log_message(self, fmt, *args):
            pass  # quiet; errors are returned to the widget

    return Handler


def serve(cfg: dict, index_first: bool = True) -> None:
    service = ChatService(cfg)
    if index_first:
        print(f"Indexing {cfg['docs']} with {cfg['embed_model']} ...")
        try:
            stats = service.refresh()
            print(f"Index ready: {stats['chunks']} chunks")
        except RuntimeError as e:
            print(f"WARNING: indexing failed ({e}); serving the old index", file=sys.stderr)
    server = ThreadingHTTPServer(("127.0.0.1", int(cfg["port"])), make_handler(service))
    print(f"{cfg['name']} chat API on http://127.0.0.1:{cfg['port']} "
          f"(model {cfg['model']}); Ctrl+C stops it")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local 'Ask the KB' chatbot (Ollama).")
    parser.add_argument("--kb", required=True, help="Path to the KB root")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_serve = sub.add_parser("serve", help="Index if needed, then serve the API")
    p_serve.add_argument("--no-index", action="store_true", help="Skip indexing at start")
    p_serve.add_argument("--port", type=int, help="Override chat.port")
    p_index = sub.add_parser("index", help="Build or update the index")
    p_index.add_argument("--full", action="store_true", help="Re-embed every page")
    p_ask = sub.add_parser("ask", help="Answer one question on the command line")
    p_ask.add_argument("question")
    args = parser.parse_args(argv)

    cfg = load_config(Path(args.kb))
    if args.cmd == "serve":
        if args.port:
            cfg["port"] = args.port
        serve(cfg, index_first=not args.no_index)
    elif args.cmd == "index":
        old = Index.load(Path(cfg["index_dir"]))
        index, stats = build_index(cfg, old, full=args.full)
        index.save(Path(cfg["index_dir"]))
        print(f"{stats['pages']} pages, {stats['changed']} re-indexed, "
              f"{stats['removed']} removed, {stats['chunks']} chunks")
    else:
        service = ChatService(cfg)
        res = service.query(args.question)
        print(res["answer"])
        print()
        for c in res["citations"]:
            print(f"[{c['n']}] {c['title']}" + (f" - {c['heading']}" if c["heading"] else "")
                  + f"  ({c['url'] or '/'})")


if __name__ == "__main__":
    main()
