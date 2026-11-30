"""
Backfill figures into pages that were ingested before EurSuRA-kb #36.

For every page under ``docs/`` whose frontmatter names its own source PDF
(``source_file``) that still exists in
``pipeline/processed/``, re-run docling on that PDF, save its figures under
``docs/assets/figures/<slug>/`` and insert (or replace) the page's marked
figures section. Page text is never rewritten and no LLM is called, so
reviewed content stays exactly as it is. Re-running is safe (idempotent).

Usage:
    python backfill_figures.py --kb <path>                 # all pages
    python backfill_figures.py --kb <path> --only <name>   # pages whose source matches
    python backfill_figures.py --kb <path> --dry-run       # list what would change
"""

import argparse
import sys
from pathlib import Path

import yaml

import figures
from ingest import split_frontmatter


def _sources(fm: dict) -> list[str]:
    """Only the page's own source (``source_file``). Domain pages list merged
    PDFs under ``source_files``; those PDFs mostly also have their own report
    page, so backfilling them would duplicate whole figure galleries."""
    return [str(fm["source_file"])] if fm.get("source_file") else []


def plan(kb_root: Path, only: str | None):
    """Yield ``(page_path, [pdf_path, ...])`` for pages with processed PDFs."""
    docs = kb_root / "docs"
    processed = kb_root / "pipeline" / "processed"
    for page in sorted(docs.rglob("*.md")):
        text = page.read_text(encoding="utf-8")
        if not text.startswith("---"):
            continue
        try:
            fm, _ = split_frontmatter(text)
        except yaml.YAMLError:
            continue
        if fm.get("generated"):
            continue
        pdfs = [processed / n for n in _sources(fm)
                if n.lower().endswith(".pdf") and (processed / n).exists()]
        if only:
            pdfs = [p for p in pdfs if only.lower() in p.name.lower()]
        if pdfs:
            yield page, pdfs


def backfill_page(page: Path, pdfs: list[Path], docs: Path, fig_cfg: dict) -> int:
    text = page.read_text(encoding="utf-8")
    end = text.index("---", 3) + 3          # keep frontmatter byte-for-byte
    head, body = text[:end], text[end:]
    total = 0
    for pdf in pdfs:
        slug = figures.figure_slug(pdf.stem.lower().replace(" ", "-"))
        doc = figures.convert_for_kb(pdf, fig_cfg)
        figs = figures.extract_figures(doc, docs / "assets" / "figures" / slug, fig_cfg)
        heading = "Figures" if len(pdfs) == 1 else f"Figures from {pdf.stem}"
        body = figures.upsert_section(body, slug, figures.render_section(figs, page, slug, heading))
        total += len(figs)
    page.write_text(head + "\n\n" + body.lstrip("\n"), encoding="utf-8")
    return total


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", required=True)
    ap.add_argument("--only", help="Substring of a source file name")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    kb_root = Path(args.kb).resolve()
    cfg_file = kb_root / "config" / "kb.yaml"
    kb_config = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {}
    fig_cfg = figures.resolve_figures(kb_config)

    todo = list(plan(kb_root, args.only))
    print(f"{len(todo)} page(s) with processed source PDFs")
    for page, pdfs in todo:
        rel = page.relative_to(kb_root)
        if args.dry_run:
            print(f"  {rel} <- {', '.join(p.name for p in pdfs)}")
            continue
        try:
            n = backfill_page(page, pdfs, kb_root / "docs", fig_cfg)
            print(f"  {rel}: {n} figure(s)")
        except Exception as e:  # keep going; one bad PDF must not stop the run
            print(f"  {rel}: SKIPPED ({e})")


if __name__ == "__main__":
    main()
