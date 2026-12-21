"""Offline tests for pipeline/chat.py: Ollama is replaced by fakes."""

import json
import threading
import urllib.request
from pathlib import Path

import numpy as np
import pytest

import chat


VOCAB = ["agent", "finance", "governance", "adoption", "glossary", "roi"]


def fake_embed(texts, cfg):
    """Bag-of-words over a tiny vocabulary: deterministic and meaningful enough to rank."""
    rows = []
    for t in texts:
        t = t.lower()
        rows.append([t.count(w) for w in VOCAB] + [0.01])
    v = np.asarray(rows, dtype=np.float32)
    return v / np.linalg.norm(v, axis=1, keepdims=True)


class CountingEmbed:
    def __init__(self):
        self.calls = 0
        self.texts = 0

    def __call__(self, texts, cfg):
        self.calls += 1
        self.texts += len(texts)
        return fake_embed(texts, cfg)


def _write(p: Path, text: str):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


@pytest.fixture
def kb(tmp_path):
    docs = tmp_path / "docs"
    _write(tmp_path / "config" / "kb.yaml",
           "name: Test-kb\nchat:\n  port: 8099\n  top_k: 3\n")
    _write(docs / "index.md", "---\ntitle: Home\n---\n\n# Home\n\nWelcome.\n")
    _write(docs / "reports" / "2026" / "finance.md",
           "---\ntitle: AI in Finance\nsummary: Finance teams see ROI from AI.\n---\n\n"
           "# AI in Finance\n\n## Results\n\nFinance finance ROI.\n\n"
           "![chart](../../assets/figures/x.png)\n\n<!-- reports:begin -->\n")
    _write(docs / "domains" / "agents" / "index.md",
           "---\ntitle: AI agents\n---\n\n# AI agents\n\nAgent agent workflows. See [[Governance]].\n")
    _write(docs / "catalog.md", "# Catalog\n\nfinance agent governance\n")
    return tmp_path


def test_config_defaults_and_overrides(kb):
    cfg = chat.load_config(kb)
    assert cfg["name"] == "Test-kb"
    assert cfg["port"] == 8099 and cfg["top_k"] == 3
    assert cfg["model"] == "qwen3.5:4b"
    assert cfg["embed_model"] == "nomic-embed-text"


def test_config_without_chat_block(tmp_path):
    _write(tmp_path / "config" / "kb.yaml", "name: Bare\n")
    cfg = chat.load_config(tmp_path)
    assert cfg["port"] == chat.DEFAULT_CHAT["port"]


def test_page_url_mapping():
    assert chat.page_url("index.md") == ""
    assert chat.page_url("reports/index.md") == "reports/"
    assert chat.page_url("reports/2026/finance.md") == "reports/2026/finance/"


def test_clean_markdown_strips_noise():
    out = chat.clean_markdown("A ![img](x.png) [[T|label]] [[Plain]] [link](u) <b>bold</b> <!-- m -->")
    assert "x.png" not in out and "<b>" not in out and "<!--" not in out
    assert "label" in out and "Plain" in out and "link" in out and "bold" in out


def test_page_chunks_have_title_heading_and_summary():
    text = ("---\ntitle: T\nsummary: Short summary.\n---\n\n# T\n\nIntro.\n\n"
            "## Part\n\n" + ("word " * 400))
    chunks = chat.page_chunks("reports/2026/t.md", text, 500)
    assert chunks[0]["heading"] == "Summary" and chunks[0]["text"] == "Short summary."
    assert all(c["title"] == "T" and c["url"] == "reports/2026/t/" for c in chunks)
    part = [c for c in chunks if c["heading"] == "Part"]
    assert len(part) >= 4 and all(len(c["text"]) <= 500 for c in part)


def test_pack_splits_long_paragraph_without_losing_text():
    para = " ".join(f"w{i}" for i in range(1000))
    pieces = chat._pack(para, 300)
    assert all(len(p) <= 300 for p in pieces)
    assert " ".join(pieces).split() == para.split()


def test_title_falls_back_to_heading_then_filename():
    assert chat.page_chunks("a.md", "# Heading\n\nx", 500)[0]["title"] == "Heading"
    assert chat.page_chunks("my-page.md", "just text", 500)[0]["title"] == "my page"


def test_excluded_pages_are_not_indexed(kb):
    cfg = chat.load_config(kb)
    rels = chat.list_pages(cfg["docs"], cfg["exclude"])
    assert "catalog.md" not in rels
    assert "reports/2026/finance.md" in rels


def test_incremental_index_only_reembeds_changed_pages(kb):
    cfg = chat.load_config(kb)
    emb = CountingEmbed()
    index, stats = chat.build_index(cfg, None, emb, log=None)
    assert stats["changed"] == 3 and stats["chunks"] == len(index.chunks)
    index.save(cfg["index_dir"])

    loaded = chat.Index.load(cfg["index_dir"])
    assert loaded.files == index.files and loaded.vectors.shape == index.vectors.shape

    emb2 = CountingEmbed()
    same, stats = chat.build_index(cfg, loaded, emb2, log=None)
    assert stats["changed"] == 0 and emb2.calls == 0
    assert len(same.chunks) == len(index.chunks)

    _write(kb / "docs" / "domains" / "agents" / "index.md",
           "---\ntitle: AI agents\n---\n\n# AI agents\n\nChanged agent text.\n")
    (kb / "docs" / "index.md").unlink()
    emb3 = CountingEmbed()
    upd, stats = chat.build_index(cfg, same, emb3, log=None)
    assert stats["changed"] == 1 and stats["removed"] == 1
    assert {c["file"] for c in upd.chunks} == {"reports/2026/finance.md", "domains/agents/index.md"}
    assert any("Changed agent text" in c["text"] for c in upd.chunks)
    assert upd.vectors.shape[0] == len(upd.chunks)


def test_embed_model_change_forces_full_rebuild(kb):
    cfg = chat.load_config(kb)
    index, _ = chat.build_index(cfg, None, fake_embed, log=None)
    cfg["embed_model"] = "other-model"
    _, stats = chat.build_index(cfg, index, fake_embed, log=None)
    assert stats["changed"] == stats["pages"]


def test_answer_retrieves_relevant_chunks_and_cites(kb):
    cfg = chat.load_config(kb)
    index, _ = chat.build_index(cfg, None, fake_embed, log=None)
    seen = {}

    def fake_chat(system, user, cfg):
        seen["system"], seen["user"] = system, user
        return "Finance teams report ROI [1]."

    res = chat.answer("What ROI does finance get?", index, cfg, embed=fake_embed, chat=fake_chat)
    assert res["answer"] == "Finance teams report ROI [1]."
    assert res["citations"][0]["title"] == "AI in Finance"
    assert res["citations"][0]["url"] == "reports/2026/finance/"
    assert len(res["citations"]) == 3
    assert "Test-kb" in seen["system"]
    assert "[1] AI in Finance" in seen["user"] and "Question: What ROI" in seen["user"]


def test_answer_rejects_empty_question(kb):
    cfg = chat.load_config(kb)
    with pytest.raises(ValueError):
        chat.answer("  ", chat.Index(), cfg, embed=fake_embed, chat=lambda *a: "")


def test_service_refreshes_after_page_edit(kb):
    cfg = chat.load_config(kb)
    emb = CountingEmbed()
    svc = chat.ChatService(cfg, embed=emb, chat=lambda s, u, c: "ok", log=lambda *_: None)
    svc.refresh()
    first = emb.texts
    svc.query("agent")                      # nothing changed: only the question is embedded
    assert emb.texts == first + 1

    import os, time
    page = kb / "docs" / "domains" / "agents" / "index.md"
    page.write_text("---\ntitle: AI agents\n---\n\n# AI agents\n\nNew governance text.\n",
                    encoding="utf-8")
    future = time.time() + 5
    os.utime(page, (future, future))
    svc.query("governance")
    assert any("New governance text" in c["text"] for c in svc.index.chunks)


def test_http_api_end_to_end(kb):
    cfg = chat.load_config(kb)
    svc = chat.ChatService(cfg, embed=fake_embed, chat=lambda s, u, c: "Agents [1].",
                           log=lambda *_: None)
    svc.refresh()
    server = chat.ThreadingHTTPServer(("127.0.0.1", 0), chat.make_handler(svc))
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(base + "/health") as r:
            health = json.loads(r.read())
            assert r.headers["Access-Control-Allow-Origin"] == "*"
        assert health["name"] == "Test-kb" and health["chunks"] > 0

        req = urllib.request.Request(base + "/query", data=json.dumps({"q": "agent"}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            body = json.loads(r.read())
        assert body["answer"] == "Agents [1]."
        assert body["citations"][0]["title"] == "AI agents"

        bad = urllib.request.Request(base + "/query", data=b'{"q": ""}',
                                     headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(bad)
        assert e.value.code == 400

        opt = urllib.request.Request(base + "/query", method="OPTIONS")
        with urllib.request.urlopen(opt) as r:
            assert r.status == 204
            assert "POST" in r.headers["Access-Control-Allow-Methods"]
    finally:
        server.shutdown()
        server.server_close()


def test_ollama_unreachable_gives_clear_error(kb):
    cfg = chat.load_config(kb)
    cfg["host"] = "http://127.0.0.1:9"      # nothing listens here
    cfg["timeout"] = 2
    with pytest.raises(RuntimeError, match="Ollama unreachable"):
        chat.ollama_embed(["x"], cfg)


def test_task_prefixes_only_for_nomic():
    c = {"title": "T", "heading": "H", "text": "body"}
    nomic = {"embed_model": "nomic-embed-text"}
    bge = {"embed_model": "bge-m3"}
    assert chat._doc_text(c, nomic).startswith("search_document: T - H")
    assert chat._query_text("q", nomic) == "search_query: q"
    assert chat._doc_text(c, bge) == "T - H\nbody"
    assert chat._query_text("q", bge) == "q"
