# Design: Verbatim report pages and per-KB tagging

- **Status:** implemented (PRs #10–#14)
- **Date:** 2026-12-17
- **Scope:** `pipeline/ingest.py`, `pipeline/figures.py`, `pipeline/query.py`, `pipeline/bootstrap.py`
- **Driver:** AI-kb, a KB of AI articles and reports that keeps every source 1:1

## Problem

The framework was built for EurSuRA-kb, a sustainability KB in which every source is
rewritten Wikipedia-style by a model and merged into domain pages. A new KB of AI
documents (AI-kb) showed four gaps:

1. The tagger prompt listed sustainability domains and SDGs for every KB.
2. Only `.pdf` and `.md` could be ingested, no Word.
3. The local model's rewrite (qwen3:8b on a 6 GB GPU) dropped about half of a
   Word document and took more than 8 minutes per source.
4. The year overview page in the nav (`reports/<year>/index.md`) was never created,
   and the Reports page did not link to it.

## Requirement (from the AI-kb owner)

Every ingest produces a 1:1 copy of the document as a report page, including its
diagrams and pictures. A reports overview page holds a short summary of each report.

## Design

All behaviour is opt-in per KB through `config/kb.yaml`, so EurSuRA-kb is unchanged.

| Concern | Mechanism | Config |
|---|---|---|
| Tags per KB | `tagger_prompt()` builds the `domain` line from the KB's `domains:` keys; `domains: {}` → `domain: []` | `domains:` |
| SDGs | `uses_sdg()`: on with `sdg: true`, an `SDG` domain, or no `domains` key (legacy) | `sdg:` |
| Word | `.docx` via docling (`figures.convert_docx`, cached); `~$*.docx` lock files skipped | — |
| 1:1 copy | `build_article(verbatim=True)` keeps the extracted text; only the tagger runs; always `content_type: report` | `ingest.verbatim: [docx, pdf]` |
| Pictures in place | `figures.inline_images` replaces docling's `<!-- image -->` placeholders, in reading order, with saved PNGs and captions; only pictures below `min_px` are dropped | `figures.min_px` |
| Year overview | `ensure_year_index` creates the page; `upsert_year_summary` keeps a sorted list of report link + summary between `<!-- reports:begin/end -->` | `ingest.year_summaries: true` |
| Reports page | `_link_year_from_reports_index` keeps year links between `<!-- years:begin/end -->` on `reports/index.md`, if that page exists | — |
| Robust tagging | unquoted `key: a: b` scalars are quoted before parsing; implausible `source_year` (e.g. 0) is dropped | — |

Code-owned blocks always sit between marker comments; hand-written text outside the
markers is never touched, so re-ingesting a source replaces only its own entry.

## Approaches considered

- **Keep rewriting, fix the model.** A bigger or paid model (Claude) would lose less,
  but still paraphrases the owner's text and costs time or money per source. Rejected
  for AI-kb; still the default for EurSuRA-kb.
- **Verbatim, model only for metadata (chosen).** Faithful by construction, about
  2 minutes per source plus the glossary, and the summary still comes from the tagger.
- **Figures section (EurSuRA #36) vs inline.** The Figures section is right for
  rewritten pages, where the original position is gone. For a 1:1 copy the pictures
  go back where they stood.

## Known limits

- Word charts and SmartArt need LibreOffice (`soffice`) for docling to render them;
  without it ingest logs `IMAGES_PARTIAL` and keeps the embedded pictures only.
- PDF conversion errors stay visible in a verbatim copy: a garbled heading over a
  chart, a missing chart, or a figure number that docling took from the next figure
  (seen in the 425-page AI Index Report: 18 of 113 checked figures).
- Pictures smaller than `min_px` are dropped as icons, so the copy is not strictly 1:1.
- Word headers and footers are not carried over.
