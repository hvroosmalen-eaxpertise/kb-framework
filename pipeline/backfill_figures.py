"""
Backfill figures into pages that were ingested before EurSuRA-kb #36.

For every page under ``docs/`` whose frontmatter names its own source PDF
(``source_file``) that still exists in
``pipeline/processed/``, re-run docling on that PDF, save its figures under
``docs/assets/figures/<slug>/`` and insert (or replace) the page's marked
figures section. Page text is never rewritten and no LLM is called, so
reviewed content stays exactly as it is. Re-running is safe (idempotent).

Web pages (``.html``) get their pictures too, downloaded again from the site.
A domain page they were merged into (``source_files``) counts when no page has
them as its own source. A page that already shows saved pictures of the source is
left alone, so a site that has gone offline cannot cost it those pictures.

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
import webpage
from ingest import split_frontmatter


def _sources(fm: dict) -> list[str]:
    """Only the page's own source (``source_file``). Domain pages list merged
    PDFs under ``source_files``; those PDFs mostly also have their own report
    page, so backfilling them would duplicate whole figure galleries."""
    return [str(fm["source_file"])] if fm.get("source_file") else []


def _slug(name: str) -> str:
    return figures.figure_slug(Path(name).stem.lower().replace(" ", "-"))


def _has_saved_figures(text: str, name: str) -> bool:
    """Also true for a 1:1 copy, which has its pictures in place."""
    return f"/figures/{_slug(name)}/" in text


def plan(kb_root: Path, only: str | None):
    """``(page_path, [source_path, ...])`` for pages with processed PDFs or web pages."""
    docs = kb_root / "docs"
    processed = kb_root / "pipeline" / "processed"
    pages = []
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
        pages.append((page, fm, text))
    own = {n for _, fm, _ in pages for n in _sources(fm)}
    for page, fm, text in pages:
        names = [n for n in _sources(fm) if n.lower().endswith((".pdf", ".html"))]
        names += [str(n) for n in fm.get("source_files") or []
                  if str(n).lower().endswith(".html") and n not in own]
        sources = [processed / n for n in names if (processed / n).exists()
                   and not (n.lower().endswith(".html") and _has_saved_figures(text, n))]
        if only:
            sources = [p for p in sources if only.lower() in p.name.lower()]
        if sources:
            yield page, sources


def backfill_page(page: Path, sources: list[Path], docs: Path, fig_cfg: dict) -> int:
    text = page.read_text(encoding="utf-8")
    end = text.index("---", 3) + 3          # keep frontmatter byte-for-byte
    head, body = text[:end], text[end:]
    fm, _ = split_frontmatter(text)
    total = 0
    for src in sources:
        slug = _slug(src.name)
        out_dir = docs / "assets" / "figures" / slug
        if src.suffix.lower() == ".html":
            own = src.name in _sources(fm)
            md, meta = webpage.extract(src.read_bytes(), fm.get("source_url") if own else None)
            heading = "Figures" if own else f"Figures from {meta.get('title') or src.stem}"
            section, saved, remote = webpage.figures_section(
                md, out_dir, page, slug, heading, int(fig_cfg.get("max_per_source", 60)))
            body = figures.upsert_section(body, slug, section)
            total += saved + remote
            continue
        doc = figures.convert_for_kb(src, fig_cfg)
        figs = figures.extract_figures(doc, out_dir, fig_cfg)
        heading = "Figures" if len(sources) == 1 else f"Figures from {src.stem}"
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
    print(f"{len(todo)} page(s) with processed sources")
    for page, sources in todo:
        rel = page.relative_to(kb_root)
        if args.dry_run:
            print(f"  {rel} <- {', '.join(p.name for p in sources)}")
            continue
        try:
            n = backfill_page(page, sources, kb_root / "docs", fig_cfg)
            print(f"  {rel}: {n} figure(s)")
        except Exception as e:  # keep going; one bad source must not stop the run
            print(f"  {rel}: SKIPPED ({e})")


if __name__ == "__main__":
    main()
