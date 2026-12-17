# Design: Figures from PDF sources

- **Status:** implemented (`pipeline/figures.py`, `pipeline/pdf_clean.py`, `pipeline/backfill_figures.py`)
- **Date:** 2026-12-01
- **Scope:** `kb-framework/pipeline/figures.py`, `pipeline/pdf_clean.py`, `pipeline/ingest.py`
- **Tracks:** EurSuRA-kb issue #36 ("keep the figures from PDFs")

## Problem

docling detects pictures while converting a PDF, but its plain Markdown export
replaces each one with an `<!-- image -->` placeholder. The figures were lost,
and the text layer also carried artwork labels (icon numbers, legends) that a
viewer never shows, plus doubled list bullets.

## Design

1. **Conversion.** `figures.convert_pdf` runs docling once per PDF with
   `generate_picture_images` on, at `scale` (default 2.0). The result is cached so
   the text and the figures come from one run.
2. **Clean-up before anything reads the document.**
   `pdf_clean.drop_hidden_text` compares PyMuPDF's clipped text with its unclipped
   text. Text that sits only in hidden spans is deleted, and hidden labels glued
   onto visible items are cut out. `pdf_clean.normalize_list_markers` removes the
   bullet glyph that docling stores both as a marker and in the text.
3. **Selection.** A picture is kept when:
   - it is at least `min_px` points on each side (logos and icons are skipped);
   - it has a caption, or it is not decoration. Decoration is a captionless picture
     that covers at least `full_page` (default 0.8) of its page, or sits on the first
     or last page. Those are section-opener photos, cover art and back-cover icons.
   - the count stays within `max_per_source`.
4. **Output.** Kept pictures are written as `docs/assets/figures/<slug>/fig-NN.png`.
   The page gets one code-owned **Figures** section, wrapped in
   `<!-- figures:begin/end <slug> -->` markers, so re-ingest and backfill replace it
   in place.
5. **LLM independence.** The section is appended by code, never written by a model.
   A domain merge lifts the sections out before the rewrite and restores them after.

## Rationale

- Dropping decoration by rule, rather than asking a model, keeps the result
  deterministic and free of model time.
- Captioned pictures are never dropped, so real figures are not lost to the rule.
- Cover and back-cover art is recognised by position and the absence of a caption.
  On the GHG Scope 3 Standard the rule drops 14 of 74 detected pictures: 12 section
  photos, the cover art and the back-cover icon. Logos were already removed by the
  size limit.

## Limits

- The position rule is a heuristic. A captionless real figure on the first or last
  page would be dropped. Captioned figures are unaffected.
- Figure files are not compressed. A photo-heavy PDF can add tens of megabytes to
  the repository. Saving as JPEG at a smaller size is the next option.
- Telling photos from diagrams is not done. Counting raster images and vector
  drawings with PyMuPDF is quick, but the counts are noisy (repeated logos and
  tiles), so the selection uses the rules above.

## Tests

`tests/test_figures.py` covers the decoration rule (`is_decorative`): full-page
captionless art is dropped, cover art is dropped, captioned pictures and
mid-document pictures are kept. `tests/test_pdf_clean.py` covers the text clean-up.

## Update 2026-12-17: inline pictures for verbatim sources

KBs that keep sources 1:1 (`ingest.verbatim`, see
[`2026-12-17-verbatim-reports-design.md`](2026-12-17-verbatim-reports-design.md))
do not get a Figures section. `figures.inline_images` puts each picture back at
its `<!-- image -->` placeholder, in reading order, with its caption. Only the
`min_px` rule applies there; the decoration rules do not, because the copy should
match the document. Word documents go through `figures.convert_docx`.

Limits seen on the first AI-kb sources (a 425-page PDF among them):

- a figure number taken from the neighbouring figure (18 of 113 checked);
- small multiples below `min_px` missing;
- a chart docling did not detect as a picture (missing), and a garbled heading
  above a chart;
- Word charts and SmartArt need LibreOffice to render (`IMAGES_PARTIAL` warning).

