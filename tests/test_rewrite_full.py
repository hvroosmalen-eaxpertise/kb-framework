"""Chunked full-source rewrite and robust tagger parsing. Offline: enrich_call
is monkeypatched."""
from pathlib import Path

import ingest

FW = Path(__file__).resolve().parents[1]


def test_split_chunks_respects_size_and_keeps_all_text():
    text = "".join(f"## Section {i}\n\n" + ("word " * 400) + "\n\n" for i in range(10))
    chunks = ingest.split_chunks(text, 5000)
    assert all(len(c) <= 5000 for c in chunks)
    assert "".join(chunks) == text
    assert all(c.startswith("## ") for c in chunks)


def test_small_source_is_one_call(monkeypatch):
    calls = []
    monkeypatch.setattr(ingest, "enrich_call", lambda task, p, u, c, label="": calls.append(label) or "# T\n\nLead.")
    out = ingest.rewrite_full("short text", FW, "Source file: a.pdf", {"tasks": {}, "backends": {}})
    assert out == "# T\n\nLead." and calls == ["wikipedia-style"]


def test_long_source_inserts_sections_before_references(monkeypatch):
    def fake(task, prompt, user, cfg, label=""):
        if label == "wikipedia-style":
            return "# Title\n\nLead [^1].\n\n## Background\n\nB.\n\n## References\n\n[^1]: a.pdf."
        n = label.split()[1]
        return f"# Stray title\n\n## Part {n}\n\nText [^3].\n\n[^3]: invented.\n\n## See Also\n\n- x"
    monkeypatch.setattr(ingest, "enrich_call", fake)
    raw = "".join(f"## S{i}\n\n" + "x " * 3000 + "\n\n" for i in range(3))
    out = ingest.rewrite_full(raw, FW, "Source file: a.pdf",
                              {"tasks": {}, "backends": {}, "rewrite": {"chunk_chars": 7000}})
    assert out.index("## Part 2/3") < out.index("## Part 3/3") < out.index("## References")
    assert "Stray title" not in out and "invented" not in out and "[^3]" not in out
    assert out.count("## See Also") == 0 and out.count("## References") == 1


def test_max_chunks_caps_calls(monkeypatch):
    calls = []
    monkeypatch.setattr(ingest, "enrich_call", lambda t, p, u, c, label="": calls.append(label) or "# T\n\n## A\n\nx")
    raw = "".join(f"## S{i}\n\n" + "x " * 3000 + "\n\n" for i in range(5))
    ingest.rewrite_full(raw, FW, "m", {"rewrite": {"chunk_chars": 7000, "max_chunks": 2}})
    assert len(calls) == 2


def test_tagger_yaml_salvages_known_keys():
    broken = ("title: ISO Standards\nsummary: A summary.\nsource_body: # Heading: with: colons\n"
              "  [broken: yaml\ncontent_type: report\ndomain:\n  - ESRS\nstatus: draft\n")
    fm = ingest.parse_tagger_yaml(broken)
    assert fm["title"] == "ISO Standards" and fm["domain"] == ["ESRS"]
    assert fm["content_type"] == "report" and "source_body" not in fm


def test_tagger_yaml_ignores_text_after_closing_rule():
    fm = ingest.parse_tagger_yaml("title: T\ncontent_type: report\n---\nNot: [yaml")
    assert fm == {"title": "T", "content_type": "report"}


def test_compact_tables_only_touches_table_rows():
    text = "Prose  with   spaces\n    code  block\n| a      | b     |\n|--------|-------|\n"
    out = ingest.compact_tables(text)
    assert out == "Prose  with   spaces\n    code  block\n| a | b |\n|---|---|\n"


def test_failed_section_is_split_and_a_failing_half_skipped(monkeypatch):
    calls = []

    def fake(task, prompt, user, cfg, label=""):
        calls.append(label)
        if label == "wikipedia-style":
            return "# Title\n\nLead.\n\n## References\n\n[^1]: a.pdf."
        if label in ("wikipedia-section 2/3", "wikipedia-section 2/3 half 2"):
            raise RuntimeError("ollama backend HTTP 500: token repeat limit reached")
        return f"## Out {label}\n\nText."
    monkeypatch.setattr(ingest, "enrich_call", fake)
    raw = "".join(f"## S{i}\n\n" + ("x " * 1500 + "\n\n") * 2 for i in range(3))
    out = ingest.rewrite_full(raw, FW, "m", {"rewrite": {"chunk_chars": 7000}})
    assert "wikipedia-section 2/3 half 1" in calls and "wikipedia-section 2/3 half 2" in calls
    assert "## Out wikipedia-section 2/3 half 1" in out
    assert "## Out wikipedia-section 3/3" in out


def test_failing_lead_chunk_still_fails(monkeypatch):
    def fake(task, prompt, user, cfg, label=""):
        raise RuntimeError("down")
    monkeypatch.setattr(ingest, "enrich_call", fake)
    import pytest
    with pytest.raises(RuntimeError):
        ingest.rewrite_full("short", FW, "m", {})
