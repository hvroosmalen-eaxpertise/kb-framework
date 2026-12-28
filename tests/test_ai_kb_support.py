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


# ── verbatim sources ─────────────────────────────────────────────────────────

def test_is_verbatim_source_is_opt_in_per_kb():
    docx = Path("a.docx")
    assert not ingest.is_verbatim_source(docx, {})
    assert not ingest.is_verbatim_source(docx, None)
    assert ingest.is_verbatim_source(docx, {"ingest": {"verbatim": ["docx"]}})
    assert ingest.is_verbatim_source(Path("B.DOCX"), {"ingest": {"verbatim": [".docx"]}})
    assert not ingest.is_verbatim_source(Path("a.pdf"), {"ingest": {"verbatim": ["docx"]}})


def test_build_article_verbatim_keeps_text_and_only_tags(monkeypatch):
    calls = []

    def fake_claude(system_prompt, user_content, **k):
        calls.append(system_prompt)
        return "title: T\ncontent_type: report\ndomain: []\nstatus: draft\n"

    monkeypatch.setattr(ingest, "call_claude", fake_claude)
    monkeypatch.setattr(ingest, "rewrite_full",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("no rewrite")))
    body = "# Framework\n\nAll eight areas, every action point.\n"
    article_md, fm = ingest.build_article({}, body, body, FW, "meta", ingest.resolve_enrich({}),
                                           {"domains": {}}, verbatim=True)
    assert article_md == body
    assert fm["title"] == "T"
    assert len(calls) == 1                      # the tagger only


# ── inline images (verbatim sources) ─────────────────────────────────────────

import figures


class _Img:
    def __init__(self, w, h): self.width, self.height = w, h
    def save(self, path, format=None): Path(path).write_bytes(b"png")


class _Pic:
    def __init__(self, img, caption=""): self._img, self._cap = img, caption
    def get_image(self, doc): return self._img
    def caption_text(self, doc): return self._cap


class _Doc:
    pages = None
    def __init__(self, pics): self.pictures = pics


def test_inline_images_puts_pictures_back_in_place(tmp_path: Path):
    md = "# T\n\nBefore.\n\n<!-- image -->\n\nMiddle.\n\n<!-- image -->\n\nAfter <!-- image -->\n"
    doc = _Doc([_Pic(_Img(400, 300), "Process flow"), _Pic(_Img(16, 16)), _Pic(_Img(500, 500))])
    page = tmp_path / "docs" / "reports" / "2026" / "a.md"
    out_dir = tmp_path / "docs" / "assets" / "figures" / "a"
    result = figures.inline_images(md, doc, out_dir, page, {"min_px": 120})
    assert "![Process flow](../../assets/figures/a/fig-01.png)\n\n*Process flow*" in result
    assert "fig-02.png" in result.split("After")[1]      # the icon was skipped, numbering continues
    assert "<!-- image -->" not in result
    assert result.index("Before") < result.index("fig-01") < result.index("Middle")
    assert sorted(p.name for p in out_dir.iterdir()) == ["fig-01.png", "fig-02.png"]


def test_extract_docx_keeps_images_inline(tmp_path: Path):
    pytest.importorskip("docling")
    docx_mod = pytest.importorskip("docx")
    PIL = pytest.importorskip("PIL.Image")
    png = tmp_path / "pic.png"; PIL.new("RGB", (300, 200), "red").save(png)
    d = docx_mod.Document()
    d.add_paragraph("Text before the diagram.")
    d.add_picture(str(png))
    d.add_paragraph("Text after the diagram.")
    src = tmp_path / "b.docx"; d.save(src)
    md = ingest.extract_docx(src)
    assert figures.IMAGE_PLACEHOLDER in md
    page = tmp_path / "docs" / "reports" / "2026" / "b.md"
    out = figures.inline_images(md, figures.convert_docx(str(src)),
                                tmp_path / "docs" / "assets" / "figures" / "b", page, {"min_px": 120})
    assert "../../assets/figures/b/fig-01.png" in out
    assert out.index("before") < out.index("fig-01") < out.index("after")


# ── year overview with summaries ─────────────────────────────────────────────

def test_upsert_year_summary_adds_sorts_and_replaces(tmp_path: Path):
    docs = tmp_path
    year_dir = docs / "reports" / "2026"; year_dir.mkdir(parents=True)
    ingest.upsert_year_summary(docs, "2026", year_dir / "b.md", "Beta", "About beta.")
    ingest.upsert_year_summary(docs, "2026", year_dir / "a.md", "Alpha", "About alpha.")
    ingest.upsert_year_summary(docs, "2026", year_dir / "b.md", "Beta", "New beta summary.")
    text = (year_dir / "index.md").read_text(encoding="utf-8")
    assert text.startswith("---\ntitle: Reports — 2026")
    assert text.index("[Alpha](a.md)") < text.index("[Beta](b.md)")
    assert "New beta summary." in text and "About beta." not in text
    assert text.count("### [") == 2


def test_upsert_year_summary_keeps_hand_written_text(tmp_path: Path):
    index = tmp_path / "reports" / "2025" / "index.md"
    index.parent.mkdir(parents=True)
    index.write_text("---\ntitle: R\n---\n\n# R\n\nMy own intro.\n", encoding="utf-8")
    ingest.upsert_year_summary(tmp_path, "2025", index.parent / "x.md", "X", "Sum.")
    text = index.read_text(encoding="utf-8")
    assert "My own intro." in text and "### [X](x.md)\n\nSum." in text


def test_glossary_written_without_trailing_whitespace(tmp_path: Path, monkeypatch):
    paths = {"docs": tmp_path}
    monkeypatch.setattr(ingest, "enrich_call",
                        lambda *a, **k: "### Agent   \n\n**Definition:** A thing.  \n\n---\n")
    monkeypatch.setattr(ingest, "load_agent_prompt", lambda fw, n: n)
    ingest.enrich_glossary(paths, FW, "body", "meta", tmp_path / "log", {})
    assert not any(l != l.rstrip() for l in (tmp_path / "glossary.md").read_text(encoding="utf-8").split("\n"))


def test_parse_tagger_yaml_keeps_source_year_only():
    fm = ingest.parse_tagger_yaml("title: T\nsource_year: 2025\nsource_body: X\nsource_file: f.pdf\n")
    assert fm["source_year"] == 2025
    assert "source_body" not in fm and "source_file" not in fm


@pytest.mark.parametrize("value", ["0", "''", "unknown", "3025"])
def test_parse_tagger_yaml_drops_implausible_source_year(value):
    assert "source_year" not in ingest.parse_tagger_yaml(f"title: T\nsource_year: {value}\n")


def test_year_pages_are_linked_from_reports_index(tmp_path: Path):
    reports = tmp_path / "reports"; reports.mkdir()
    (reports / "index.md").write_text("---\ntitle: Reports\n---\n\n# Reports\n\nIntro.\n", encoding="utf-8")
    ingest.ensure_year_index(tmp_path, "2025")
    ingest.ensure_year_index(tmp_path, "2026")
    ingest.ensure_year_index(tmp_path, "2026")
    text = (reports / "index.md").read_text(encoding="utf-8")
    assert "Intro." in text
    assert text.count("[2026](2026/index.md)") == 1
    assert text.index("[2026]") < text.index("[2025]")


# ── SDGs only where a KB uses them ───────────────────────────────────────────

import query


def test_uses_sdg():
    assert ingest.uses_sdg({})                                   # legacy KB
    assert ingest.uses_sdg({"domains": {"ESRS": "x", "SDG": "y"}})  # EurSuRA
    assert not ingest.uses_sdg({"domains": {}})                  # AI-kb
    assert not ingest.uses_sdg({"domains": {"GREEN-SOFTWARE": "x"}})
    assert ingest.uses_sdg({"domains": {}, "sdg": True})
    assert query.uses_sdg({"domains": {}}) is False


def test_tagger_prompt_drops_sdg_for_kbs_without_sdgs():
    assert "sdg" not in ingest.tagger_prompt(FW, {"domains": {}}).lower()
    assert "sdg: []" in ingest.tagger_prompt(FW, {"domains": {"SDG": "x"}})


def test_cross_ref_without_sdg_column(tmp_path: Path):
    page = tmp_path / "docs" / "reports" / "a.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntitle: A\ndomain: []\ntopics: [agents]\n---\n\nBody.\n", encoding="utf-8")
    query.build_cross_ref(tmp_path, sdg=False)
    text = (tmp_path / "docs" / "cross-reference-matrix.md").read_text(encoding="utf-8")
    assert "| Article | Domain | Topics |" in text and "SDG" not in text
    assert "| [A](reports/a.md) |  | agents |" in text


def test_parse_tagger_yaml_survives_unquoted_colon_in_title():
    fm = ingest.parse_tagger_yaml(
        "title: KPMG Global AI in Finance: The Decision Advantage\n"
        "summary: A survey: what CFOs say about \"AI\".\n"
        "content_type: report\ndomain: []\nsource_year: 2026\n"
        "topics:\n  - ai-in-finance\n  - cfo\nstatus: draft\n")
    assert fm["title"] == "KPMG Global AI in Finance: The Decision Advantage"
    assert fm["summary"] == 'A survey: what CFOs say about "AI".'
    assert fm["source_year"] == 2026
    assert fm["topics"] == ["ai-in-finance", "cfo"]


def test_parse_tagger_yaml_keeps_quoted_values():
    fm = ingest.parse_tagger_yaml('title: "Already: quoted"\ncontent_type: report\n')
    assert fm["title"] == "Already: quoted"


# ── domain synthesis (verbatim KBs) ──────────────────────────────────────────

import domain_synthesis as ds


def _report(docs: Path, year: str, name: str, title: str, domains: str, summary: str):
    p = docs / "reports" / year / f"{name}.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"---\ntitle: {title}\ndomain: {domains}\nsummary: {summary}\n"
                 f"source_year: {year}\n---\n\n# {title}\n\n![x](../../a.png)\n\nBody of {name}.\n",
                 encoding="utf-8")
    return p


def test_tagger_prompt_lists_domain_descriptions():
    prompt = ingest.tagger_prompt(FW, {"domains": {"ADOPTION": "a.md", "AGENTS": "b.md"},
                                       "domain_descriptions": {"ADOPTION": "AI in organisations",
                                                               "AGENTS": {"title": "Agents",
                                                                          "description": "AI agents"}}})
    assert "- domain: one or more of ADOPTION | AGENTS" in prompt
    assert "  - ADOPTION: AI in organisations" in prompt and "  - AGENTS: AI agents" in prompt


def test_domain_synthesis_regenerates_block_and_keeps_intro(tmp_path: Path):
    docs = tmp_path / "docs"
    _report(docs, "2026", "mck", "State of AI", "[ADOPTION]", "Adoption grows.")
    _report(docs, "2025", "bcg", "Adoption Puzzle", "[ADOPTION, LANDSCAPE]", "Few scale.")
    _report(docs, "2026", "idx", "AI Index", "[LANDSCAPE]", "Index.")
    page = docs / "domains" / "adoption" / "index.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntitle: AI adoption\n---\n\n# AI adoption\n\nMy intro.\n", encoding="utf-8")
    cfg = {"domains": {"ADOPTION": "domains/adoption/index.md"},
           "domain_descriptions": {"ADOPTION": {"title": "AI adoption", "description": "AI in organisations"}}}
    seen = []

    def call(system, user):
        seen.append(user)
        return "# Title to drop\n\nBoth reports see growth; see [[State of AI]].\n"

    ds.regenerate(tmp_path, FW, cfg, call=call, log=lambda m: None)
    text = page.read_text(encoding="utf-8")
    assert "My intro." in text
    assert "Both reports see growth; see State of AI." in text and "Title to drop" not in text
    assert "### [Adoption Puzzle](../../reports/2025/bcg.md)\n\nFew scale." in text
    assert "AI Index" not in text                           # other domain
    assert "=== State of AI (2026) ===" in seen[0] and "![x]" not in seen[0] and "Body of mck." in seen[0]
    # second run replaces the block instead of appending
    ds.regenerate(tmp_path, FW, cfg, call=lambda s, u: "Updated.", log=lambda m: None)
    text = page.read_text(encoding="utf-8")
    assert text.count(ds.BEGIN) == 1 and "Updated." in text and "Both reports" not in text


def test_domain_synthesis_creates_missing_page(tmp_path: Path):
    _report(tmp_path / "docs", "2026", "a", "A", "[AGENTS]", "S.")
    cfg = {"domains": {"AGENTS": "domains/agents/index.md"},
           "domain_descriptions": {"AGENTS": {"title": "AI agents", "description": "Agents and engineering"}}}
    ds.regenerate(tmp_path, FW, cfg, call=lambda s, u: "One source.", log=lambda m: None)
    text = (tmp_path / "docs" / "domains" / "agents" / "index.md").read_text(encoding="utf-8")
    assert text.startswith("---\ntitle: AI agents\ndomain: [AGENTS]\ncontent_type: topic")
    assert "One source." in text


def test_select_excerpt_picks_matching_chapters_and_skips_toc():
    toc = "## Contents\n\n" + "\n".join(f"Chapter {i} .......... {i*10}" for i in range(1, 9))
    body = (toc + "\n\n## Chapter 1: Research and Development\n\n" + "Models and compute. " * 200
            + "\n\n## Chapter 7: Policy and Governance\n\n"
            + "The EU AI Act sets rules for regulation and governance of AI. " * 40
            + "\n\n## Chapter 8: Education\n\n" + "Schools and students. " * 200)
    terms = ds._terms("GOVERNANCE AI governance and regulation EU AI Act ethics responsible")
    out = ds.select_excerpt(body, terms, 2500)
    assert out.startswith("## Chapter 7: Policy and Governance")
    assert "Contents" not in out and "Schools" not in out
    assert len(out) <= 2500 + 20


def test_select_excerpt_falls_back_to_start():
    assert ds.select_excerpt("Plain text without matches.", {"zzzzzz"}, 10) == "Plain text"


def test_build_input_spreads_the_budget(tmp_path: Path):
    reports = [{"title": f"R{i}", "year": 2026, "summary": "S", "body": "x " * 20000} for i in range(3)]
    text = ds.build_input("AGENTS", "AI agents", "agents", reports)
    assert text.count("=== R") == 3
    assert len(text) < ds.TOTAL_CHARS + 2000


def test_tagger_prompt_adds_the_kbs_report_types():
    prompt = ingest.tagger_prompt(FW, {"domains": {"ADOPTION": "x"},
                                       "report_types": ["survey", "statistics"]})
    assert 'report_type: ""' in prompt
    assert "- report_type: for a report, one of survey | statistics" in prompt
    assert "report_type" not in ingest.tagger_prompt(FW, {"domains": {"ADOPTION": "x"}})


def test_cross_ref_and_sdg_summary_accept_null_lists(tmp_path: Path):
    page = tmp_path / "docs" / "reports" / "a.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntitle: A\ncontent_type: report\ndomain: VSME\nsdg: null\ntopics: null\n---\n\nBody.\n",
                    encoding="utf-8")
    query.build_cross_ref(tmp_path, sdg=True)
    text = (tmp_path / "docs" / "cross-reference-matrix.md").read_text(encoding="utf-8")
    assert "| [A](reports/a.md) | VSME |  |  |" in text
    query.build_sdg_summary(tmp_path)


# ── topics written as plain text by a local model ──────────────────────────────

@pytest.mark.parametrize("value, expected", [
    ("ghg-emissions scopes emission-factors", ["ghg-emissions", "scopes", "emission-factors"]),
    ("climate change, scope 3; reporting", ["climate change", "scope 3", "reporting"]),
    ("[ghg, 2026]", ["ghg", "2026"]),
    ("null", []),
])
def test_parse_tagger_yaml_makes_topics_a_list(value, expected):
    fm = ingest.parse_tagger_yaml(f"title: T\ncontent_type: standard\ntopics: {value}\n")
    assert fm["topics"] == expected


def test_parse_tagger_yaml_without_topics_adds_none():
    assert "topics" not in ingest.parse_tagger_yaml("title: T\n")


def test_merge_frontmatter_accepts_topics_as_text():
    # `can only concatenate list (not "str") to list` failed the ingest after the merge.
    fm = ingest.merge_frontmatter({"topics": ["ghg", "scopes"]}, {"topics": "scopes boundaries"}, "a.html")
    assert fm["topics"] == ["ghg", "scopes", "boundaries"]
    fm = ingest.merge_frontmatter({"topics": "ghg scopes"}, {"topics": ["boundaries"]}, "a.html")
    assert fm["topics"] == ["ghg", "scopes", "boundaries"]
