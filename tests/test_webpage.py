"""Web pages as sources: article extraction, safe text, local pictures."""
from pathlib import Path

import pytest

import backfill_figures
import ingest
import webpage

pytest.importorskip("trafilatura")

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20
TEXT = "The first thing to know is that the model picks a tool and reads the result of it. " * 3
PAGE = f"""<!DOCTYPE html><html lang="en"><head><title>Agents in Practice | Blog</title>
<meta property="og:title" content="Agents in Practice">
<meta property="article:published_time" content="2025-03-04"></head><body>
<nav><a href="/">Home menu</a></nav><article><h1>Agents in Practice</h1><p>{TEXT}</p>
<p>Never write &lt;script&gt;alert(1)&lt;/script&gt; or [[Some Link]] in the text of a page.</p>
<img src="img/loop.png" alt="Agent loop"><p>{TEXT}</p></article>
<footer>Cookie settings</footer></body></html>""".encode()


def test_extract_article_and_metadata():
    md, meta = webpage.extract(PAGE, "https://example.org/blog/agents")
    assert md.startswith("# Agents in Practice")
    assert "Home menu" not in md and "Cookie settings" not in md
    assert "![Agent loop](https://example.org/blog/img/loop.png)" in md
    assert meta == {"title": "Agents in Practice", "source_year": 2025,
                    "source_url": "https://example.org/blog/agents"}


def test_extract_neutralises_html_and_wikilinks():
    md, _ = webpage.extract(PAGE, "https://example.org/blog/agents")
    assert "<script" not in md and "&lt;script>" in md
    assert "[[" not in md
    assert webpage._neutralise("`<b>` <b>\n") == "`<b>` &lt;b>\n"
    assert webpage._neutralise("[x](javascript:alert)") == "x"


def test_extract_without_article_fails():
    with pytest.raises(RuntimeError, match="no article text"):
        webpage.extract(b"<html><body><div id=app></div></body></html>", "https://example.org")


def test_localise_images(tmp_path: Path):
    page = tmp_path / "docs" / "reports" / "2025" / "a.md"
    out = tmp_path / "docs" / "assets" / "figures" / "a"

    def fetch(url):
        if "gone" in url:
            raise OSError("404")
        return PNG if "ok" in url else b"<svg/>"

    md = "![a](https://x.org/ok.png) ![a](https://x.org/ok.png) ![b](https://x.org/gone.png) ![c](https://x.org/c.svg)"
    new, saved, remote = webpage.localise_images(md, out, page, fetch=fetch)
    assert new.count("](../../assets/figures/a/fig-01.png)") == 2
    assert "(https://x.org/gone.png)" in new and "(https://x.org/c.svg)" in new
    assert (saved, remote) == (1, 2)
    assert (out / "fig-01.png").read_bytes() == PNG


def test_ingest_html_verbatim(tmp_path: Path, monkeypatch):
    paths = ingest.resolve_paths(tmp_path)
    for p in ("inbox", "processed", "failed", "docs", "logs"):
        paths[p].mkdir(parents=True)
    (tmp_path / "mkdocs.yml").write_text("site_name: T\nnav:\n- Home: index.md\n", encoding="utf-8")
    src = paths["inbox"] / "agents.html"
    src.write_bytes(PAGE)
    monkeypatch.setattr(ingest, "_tag", lambda *a, **k: {
        "title": "Wrong", "source_year": 1999, "content_type": "report", "domain": [], "status": "draft"})
    monkeypatch.setattr(ingest, "enrich_glossary", lambda *a, **k: None)
    monkeypatch.setattr(webpage.localise_images, "__defaults__", (60, lambda url: PNG))

    out = ingest.ingest_source(src, paths, Path("."), {"domains": {}, "ingest": {"verbatim": ["html"]}},
                               "https://example.org/blog/agents")
    fm, body = ingest.split_frontmatter(out.read_text(encoding="utf-8"))
    assert out == paths["docs"] / "reports" / "2025" / "agents.md"
    assert (fm["title"], fm["source_url"]) == ("Agents in Practice", "https://example.org/blog/agents")
    assert "../../assets/figures/agents/fig-01.png" in body
    assert (paths["processed"] / "agents.html").exists()


# ── Figures section for rewritten web pages ──────────────────────────────────

def _kb(tmp_path):
    paths = ingest.resolve_paths(tmp_path)
    for p in ("inbox", "processed", "failed", "docs", "logs"):
        paths[p].mkdir(parents=True)
    (tmp_path / "mkdocs.yml").write_text("site_name: T\nnav:\n- Home: index.md\n", encoding="utf-8")
    return paths


def _rewriting_llm(monkeypatch, seen, content_type="report", domain=()):
    def rewrite(existing_fm, body, raw, *a, **k):
        seen.append(raw)
        return "# Agents\n\nRewritten.\n", {"title": "Agents", "content_type": content_type,
                                            "domain": list(domain), "status": "draft"}
    monkeypatch.setattr(ingest, "build_article", rewrite)
    monkeypatch.setattr(ingest, "enrich_glossary", lambda *a, **k: None)
    monkeypatch.setattr(webpage.localise_images, "__defaults__", (60, lambda url: PNG))


def test_figures_section_saves_images_and_links_the_rest(tmp_path: Path):
    page = tmp_path / "docs" / "a.md"
    out = tmp_path / "docs" / "assets" / "figures" / "a"
    md = ("![Loop](https://x.org/ok.png) text ![Loop](https://x.org/ok.png)\n\n"
          "`![no](https://x.org/code.png)`\n\n![Map](https://x.org/map.svg)\n")
    section, saved, remote = webpage.figures_section(
        md, out, page, "a", "Figures", fetch=lambda url: PNG if "ok" in url else b"<svg/>")
    assert section.count("![Loop](assets/figures/a/fig-01.png)") == 1
    assert "*Figure 1: Loop*" in section
    assert "![Map](https://x.org/map.svg)" in section
    assert "code.png" not in section
    assert (saved, remote) == (1, 1)


def test_figures_section_is_empty_without_images(tmp_path: Path):
    assert webpage.figures_section("text", tmp_path / "f", tmp_path / "a.md", "a", "Figures") == ("", 0, 0)


def test_ingest_rewritten_html_gets_figures_section(tmp_path: Path, monkeypatch):
    paths, seen = _kb(tmp_path), []
    src = paths["inbox"] / "agents.html"
    src.write_bytes(PAGE)
    _rewriting_llm(monkeypatch, seen)
    out = ingest.ingest_source(src, paths, Path("."), {"domains": {}}, "https://example.org/blog/agents")
    text = out.read_text(encoding="utf-8")
    assert "## Figures" in text
    assert "![Agent loop](../../assets/figures/agents/fig-01.png)" in text
    assert "![" not in seen[0]      # the model does not get picture links to copy


def test_ingest_html_merged_into_domain_page_gets_figures_section(tmp_path: Path, monkeypatch):
    paths, seen = _kb(tmp_path), []
    src = paths["inbox"] / "agents.html"
    src.write_bytes(PAGE)
    _rewriting_llm(monkeypatch, seen, "standard", ["GHG"])
    page = paths["docs"] / "standards" / "ghg" / "index.md"
    page.parent.mkdir(parents=True)
    page.write_text("---\ntitle: GHG\n---\n\nOld.\n", encoding="utf-8")
    monkeypatch.setattr(ingest, "domain_index_path", lambda *a, **k: page)
    monkeypatch.setattr(ingest, "decide_placement", lambda *a, **k: None)
    monkeypatch.setattr(ingest, "merge_into_domain", lambda *a, **k: "Merged.\n")
    ingest.ingest_source(src, paths, Path("."), {"domains": {}}, "https://example.org/blog/agents")
    text = page.read_text(encoding="utf-8")
    assert "Merged." in text and "## Figures from Agents in Practice" in text
    assert "![Agent loop](../../assets/figures/agents/fig-01.png)" in text


def test_figures_can_be_turned_off_for_html(tmp_path: Path, monkeypatch):
    paths, seen = _kb(tmp_path), []
    src = paths["inbox"] / "agents.html"
    src.write_bytes(PAGE)
    _rewriting_llm(monkeypatch, seen)
    out = ingest.ingest_source(src, paths, Path("."), {"domains": {}, "figures": {"enabled": False}},
                               "https://example.org/blog/agents")
    assert "![" not in out.read_text(encoding="utf-8")


def _backfill_kb(tmp_path, monkeypatch, fm):
    docs = tmp_path / "docs"
    (tmp_path / "pipeline" / "processed").mkdir(parents=True)
    docs.mkdir()
    (tmp_path / "pipeline" / "processed" / "agents.html").write_bytes(
        PAGE.replace(b"img/loop.png", b"https://example.org/img/loop.png"))
    page = docs / "a.md"
    page.write_text(f"---\n{fm}---\n\nReviewed text.\n", encoding="utf-8")
    monkeypatch.setattr(webpage.localise_images, "__defaults__", (60, lambda url: PNG))
    return page


@pytest.mark.parametrize("fm, heading", [
    ("source_file: agents.html\nsource_url: https://example.org/blog/agents\n", "## Figures\n"),
    ("source_files:\n- x.pdf\n- agents.html\n",
     "## Figures from Agents in Practice\n"),
])
def test_backfill_adds_web_figures(tmp_path: Path, monkeypatch, fm, heading):
    page = _backfill_kb(tmp_path, monkeypatch, fm)
    todo = list(backfill_figures.plan(tmp_path, None))
    assert [(p, [s.name for s in srcs]) for p, srcs in todo] == [(page, ["agents.html"])]
    assert backfill_figures.backfill_page(*todo[0], tmp_path / "docs", {}) == 1
    text = page.read_text(encoding="utf-8")
    assert text.startswith(f"---\n{fm}---\n\nReviewed text.\n")
    assert heading in text and "](assets/figures/agents/fig-01.png)" in text


def test_backfill_leaves_saved_web_figures_alone(tmp_path: Path, monkeypatch):
    # A second run could find the site offline and lose the pictures already saved.
    page = _backfill_kb(tmp_path, monkeypatch, "source_file: agents.html\n")
    page.write_text(page.read_text(encoding="utf-8") + "\n![x](assets/figures/agents/fig-01.png)\n",
                    encoding="utf-8")
    assert list(backfill_figures.plan(tmp_path, None)) == []


def test_backfill_skips_merged_source_that_has_its_own_page(tmp_path: Path, monkeypatch):
    own = _backfill_kb(tmp_path, monkeypatch, "source_file: agents.html\n")
    (tmp_path / "docs" / "b.md").write_text(
        "---\nsource_files:\n- agents.html\n---\n\nText.\n", encoding="utf-8")
    assert [p for p, _ in backfill_figures.plan(tmp_path, None)] == [own]
