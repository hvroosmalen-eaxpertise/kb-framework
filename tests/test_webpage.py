"""Web pages as sources: article extraction, safe text, local pictures."""
from pathlib import Path

import pytest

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
