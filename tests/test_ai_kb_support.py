"""Per-KB tagger domains, Word (.docx) sources and the per-year reports
overview page (needed by AI-kb, a KB with its own, non-sustainability tags)."""
from pathlib import Path

import pytest

import ingest

FW = Path(__file__).resolve().parents[1]
LEGACY_LINE = "- domain: one or more of ESRS | CSRD | EU-Taxonomy | SDG | GRI | TCFD | ISSB"


# ── tagger_prompt ────────────────────────────────────────────────────────────

def test_tagger_prompt_without_domains_key_is_unchanged():
    assert ingest.tagger_prompt(FW, {}) == ingest.load_agent_prompt(FW, "tagger")
    assert LEGACY_LINE in ingest.tagger_prompt(FW, None)


def test_tagger_prompt_uses_the_kbs_own_domains():
    prompt = ingest.tagger_prompt(FW, {"domains": {
        "GREEN-SOFTWARE": "standards/green-software/index.md",
        "DIGITAL-COMPETENCE": "frameworks/digcomp/index.md"}})
    assert "- domain: one or more of GREEN-SOFTWARE | DIGITAL-COMPETENCE" in prompt
    assert "ESRS" not in prompt


def test_tagger_prompt_eursura_keeps_its_tags():
    eursura = {"ESRS": "", "CSRD": "", "CSDDD": "", "SFDR": "", "ISSB": "", "EU-TAXONOMY": "",
               "VSME": "", "GHG": "", "GRI": "", "TCFD": "", "SDG": ""}
    prompt = ingest.tagger_prompt(FW, {"domains": eursura})
    for tag in ("ESRS", "CSRD", "EU-TAXONOMY", "SDG", "GRI", "TCFD", "ISSB"):
        assert tag in prompt


def test_tagger_prompt_empty_domains_means_no_domain():
    prompt = ingest.tagger_prompt(FW, {"domains": {}})
    assert "- domain: always []" in prompt
    assert "ESRS" not in prompt


def test_tagger_prompt_description_replaces_sustainability_audience():
    prompt = ingest.tagger_prompt(FW, {"domains": {}, "description": "AI Knowledge Base"})
    assert "for a knowledge base on: AI Knowledge Base" in prompt
    assert "sustainability knowledge base" not in prompt


def test_build_article_passes_kb_config_to_the_tagger(monkeypatch):
    prompts = []

    def fake_claude(system_prompt, user_content, **k):
        prompts.append(system_prompt)
        return "content_type: report\ndomain: []\nstatus: draft\n"

    monkeypatch.setattr(ingest, "call_claude", fake_claude)
    monkeypatch.setattr(ingest, "rewrite_full", lambda *a, **k: "Body.")
    ingest.build_article({}, "raw", "raw", FW, "meta", ingest.resolve_enrich({}),
                         {"domains": {"LLM": "x.md"}})
    assert "- domain: one or more of LLM" in prompts[-1]


# ── Word sources ─────────────────────────────────────────────────────────────

def test_discover_sources_picks_up_docx_but_not_word_lock_files(tmp_path: Path):
    for name in ("a.pdf", "b.docx", "c.md", "~$b.docx", "d.txt"):
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in ingest.discover_sources(tmp_path, None)] == ["a.pdf", "b.docx", "c.md"]


def test_extract_content_dispatches_docx(tmp_path: Path, monkeypatch):
    docx = tmp_path / "src.docx"; docx.write_bytes(b"PK")
    monkeypatch.setattr(ingest, "extract_docx", lambda p: "WORD")
    assert ingest.extract_content(docx) == "WORD"


def test_extract_docx_real_document(tmp_path: Path):
    pytest.importorskip("docling")
    docx_mod = pytest.importorskip("docx")
    d = docx_mod.Document()
    d.add_heading("Agents", level=1)
    d.add_paragraph("An agent uses tools in a loop.")
    path = tmp_path / "a.docx"; d.save(path)
    md = ingest.extract_docx(path)
    assert "Agents" in md and "tools in a loop" in md


# ── per-year overview page ───────────────────────────────────────────────────

def test_update_nav_creates_missing_year_index(tmp_path: Path):
    docs = tmp_path / "docs"
    page = docs / "reports" / "2025" / "a.md"
    page.parent.mkdir(parents=True); page.write_text("x", encoding="utf-8")
    mk = tmp_path / "mkdocs.yml"
    mk.write_text("site_name: T\nnav:\n- Home: index.md\n- Reports:\n  - Overview: reports/index.md\n",
                  encoding="utf-8")
    ingest._update_nav(mk, page, docs, "A", {"content_type": "report", "source_year": 2025})
    index = docs / "reports" / "2025" / "index.md"
    assert index.exists()
    assert "Reports — 2025" in index.read_text(encoding="utf-8")
    assert "reports/2025/index.md" in mk.read_text(encoding="utf-8")


def test_ensure_year_index_keeps_existing_page(tmp_path: Path):
    index = tmp_path / "reports" / "2026" / "index.md"
    index.parent.mkdir(parents=True); index.write_text("hand-written", encoding="utf-8")
    ingest.ensure_year_index(tmp_path, "2026")
    assert index.read_text(encoding="utf-8") == "hand-written"
