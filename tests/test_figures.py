"""Figures (EurSuRA-kb #36): extraction, rendering and merge-safe splicing.
Offline: a fake docling document stands in for a real conversion."""
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

import figures


class _Pic:
    def __init__(self, w, h, caption="", page=1, desc=""):
        self._img = Image.new("RGB", (w, h), "white")
        self._caption = caption
        self.prov = [SimpleNamespace(page_no=page)]
        self.meta = SimpleNamespace(description=SimpleNamespace(text=desc)) if desc else None
        self.annotations = []

    def get_image(self, doc):
        return self._img

    def caption_text(self, doc):
        return self._caption


CFG = {**figures.DEFAULTS, "scale": 1.0, "min_px": 100}


def test_extract_skips_small_pictures_and_numbers_in_order(tmp_path: Path):
    doc = SimpleNamespace(pictures=[
        _Pic(40, 40, "logo"),
        _Pic(400, 300, "Figure 1.1 Scope 3 categories", page=3, desc="A value-chain diagram."),
        _Pic(300, 200, "", page=7),
    ])
    figs = figures.extract_figures(doc, tmp_path / "f", CFG)
    assert [f.number for f in figs] == [1, 2]
    assert figs[0].caption == "Figure 1.1 Scope 3 categories"
    assert figs[0].page == 3 and figs[0].description == "A value-chain diagram."
    assert sorted(p.name for p in (tmp_path / "f").iterdir()) == ["fig-01.png", "fig-02.png"]


def test_rerun_removes_stale_images(tmp_path: Path):
    out = tmp_path / "f"
    figures.extract_figures(SimpleNamespace(pictures=[_Pic(300, 300)] * 3), out, CFG)
    figures.extract_figures(SimpleNamespace(pictures=[_Pic(300, 300)]), out, CFG)
    assert [p.name for p in out.iterdir()] == ["fig-01.png"]


def test_render_uses_page_relative_links(tmp_path: Path):
    docs = tmp_path / "docs"
    img = docs / "assets" / "figures" / "src" / "fig-01.png"
    fig = figures.Figure(1, img, "Emission [sources]", 4, "")
    md = figures.render_section([fig], docs / "reports" / "2026" / "src.md", "src")
    assert "![Emission sources](../../assets/figures/src/fig-01.png)" in md
    assert "*Figure 1 (p. 4): Emission [sources]*" in md
    own = figures.Figure(2, img, "Figure 3.1 Value chain", 9, "")
    assert "*Figure 3.1 Value chain (p. 9)*" in figures.render_section([own], docs / "a.md", "src")
    assert md.startswith("<!-- figures:begin src -->") and "<!-- figures:end src -->" in md


def test_upsert_replaces_in_place_and_is_idempotent():
    body = "# Page\n\nText.\n"
    s1 = "<!-- figures:begin a -->\n## Figures\nOLD\n<!-- figures:end a -->\n"
    s2 = "<!-- figures:begin a -->\n## Figures\nNEW\n<!-- figures:end a -->\n"
    once = figures.upsert_section(body, "a", s1)
    twice = figures.upsert_section(once, "a", s2)
    assert "OLD" not in twice and twice.count("figures:begin a") == 1
    assert figures.upsert_section(twice, "a", s2) == twice
    assert figures.upsert_section(twice, "a", "").strip() == "# Page\n\nText."


def test_split_and_join_preserve_other_sources():
    a = "<!-- figures:begin a -->\nA\n<!-- figures:end a -->\n"
    b = "<!-- figures:begin b -->\nB\n<!-- figures:end b -->\n"
    page = "# Domain\n\nBody.\n\n" + a + "\n" + b
    body, sections = figures.split_sections(page)
    assert "figures:" not in body and list(sections) == ["a", "b"]
    rejoined = figures.join_sections("# Domain\n\nMerged body.\n", sections)
    assert rejoined.index("A") < rejoined.index("B")


def test_slug_is_url_safe():
    assert figures.figure_slug("scope3_calculation_guidance_0[1]") == "scope3_calculation_guidance_0-1"


def test_is_decorative_drops_captionless_full_page_art():
    from pipeline.figures import is_decorative
    # section-opener photo: no caption, covers 88% of its page
    assert is_decorative("", 0.88, 9, 1, 152, 0.8)


def test_is_decorative_drops_cover_and_back_cover_art():
    from pipeline.figures import is_decorative
    # cover artwork on page 1 and a small icon on the last page, no captions
    assert is_decorative("", 0.32, 1, 1, 152, 0.8)
    assert is_decorative("", 0.04, 152, 1, 152, 0.8)


def test_is_decorative_keeps_captioned_and_inner_pictures():
    from pipeline.figures import is_decorative
    # a captioned full-page picture is a real figure
    assert not is_decorative("Figure 5.1 Example", 0.9, 30, 1, 152, 0.8)
    # an uncaptioned small picture in the middle of the document is kept
    assert not is_decorative("", 0.1, 60, 1, 152, 0.8)


def test_find_libreoffice_prefers_env_then_path_then_default(tmp_path, monkeypatch):
    import shutil as _sh
    fake = tmp_path / "soffice.exe"
    fake.write_text("")
    monkeypatch.setenv("DOCLING_LIBREOFFICE_CMD", str(fake))
    assert figures.find_libreoffice() == str(fake)
    monkeypatch.delenv("DOCLING_LIBREOFFICE_CMD")
    monkeypatch.setattr(_sh, "which", lambda name: None)
    monkeypatch.setattr(figures, "_LIBREOFFICE_DEFAULTS", (str(tmp_path / "nope"), str(fake)))
    assert figures.find_libreoffice() == str(fake)
    monkeypatch.setattr(figures, "_LIBREOFFICE_DEFAULTS", ())
    assert figures.find_libreoffice() is None
    monkeypatch.setattr(_sh, "which", lambda name: "/usr/bin/soffice" if name == "soffice" else None)
    assert figures.find_libreoffice() == "/usr/bin/soffice"
