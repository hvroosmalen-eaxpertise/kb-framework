"""Lint the knowledge base: a checker, not a generator.

Automated enforcement of kb-framework/rules/quality-checklist.md. Deterministic
checks (orphans, stale/dangling sources, missing cross-references) form the CI
gate; the opt-in --deep tier adds an LLM contradiction check.

Exit code: 0 if no hard failures, 1 otherwise (hard set comes from config).
"""

import re
from pathlib import Path

from query import load_articles, call_claude, load_agent_prompt, _strip_frontmatter
from ingest import resolve_enrich, enrich_call, is_verbatim_source

Finding = tuple[str, str, str]  # (kind, path, detail)

WIKILINK_RE = re.compile(r"\[\[([^\]|]+?)(?:\|[^\]]+)?\]\]")
HEADING_RE = re.compile(r"^#{2,3}\s+(.+?)\s*#*$", re.MULTILINE)
CONTRA_RE = re.compile(r"^CONTRADICTION\s+(.+?)\s+vs\s+(.+?):\s*(.+)$", re.MULTILINE)
DEFAULT_HARD_FAIL = ["ORPHAN", "STALE"]
# Code-owned blocks (<!-- reports:begin --> ... <!-- reports:end -->, domain:,
# years:, figures:) are rewritten by the pipeline, so links added there by hand
# would not survive; they are left out of the cross-reference check.
MARKER_BLOCK_RE = re.compile(r"<!--\s*([\w-]+):begin\b[^>]*-->.*?<!--\s*\1:end\b[^>]*-->", re.S)
# Headings and the text of Markdown links are not prose: a page title or a link
# to a page already points somewhere, so a term there needs no extra wikilink.
HEADING_LINE_RE = re.compile(r"(?m)^#{1,6}\s.*$")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\([^)]*\)")


def load(kb_root: Path) -> list[dict]:
    return load_articles(kb_root / "docs")


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _domain_slug_exists(docs_path: Path, slug: str) -> bool:
    return any((docs_path / sub / slug / "index.md").exists()
               for sub in ("standards", "frameworks"))


def check_dangling_sources(articles: list[dict]) -> list[Finding]:
    if not articles:
        return []
    docs_path = articles[0]["path"].parents[len(articles[0]["rel_path"].parts) - 1]
    findings: list[Finding] = []
    for a in articles:
        rel = a["rel_path"].as_posix()
        for slug in (a["frontmatter"] or {}).get("sources", []) or []:
            # `sources` holds domain-slug references; file-provenance entries (e.g.
            # "Report.pdf") belong in `source_files` and are not domain refs — skip them.
            if str(slug).lower().endswith(".pdf"):
                continue
            if not _domain_slug_exists(docs_path, slug):
                findings.append(("STALE", rel, f"source '{slug}' not found"))
    return findings


def _date(fm: dict) -> str:
    return str(fm.get("date_updated", "")) if fm else ""


def check_stale(articles: list[dict]) -> list[Finding]:
    by_slug: dict[str, str] = {}
    for a in articles:
        parts = a["rel_path"].parts
        if len(parts) == 3 and parts[0] in ("standards", "frameworks") and parts[2] == "index.md":
            by_slug[parts[1]] = _date(a["frontmatter"])
    findings: list[Finding] = []
    for a in articles:
        fm = a["frontmatter"] or {}
        own = _date(fm)
        if not own:
            continue
        for slug in fm.get("sources", []) or []:
            src = by_slug.get(slug, "")
            if src and src > own:
                findings.append(("STALE", a["rel_path"].as_posix(),
                                 f"source '{slug}' ({src}) is newer than this page ({own})"))
    return findings


def _referenced_pages(articles: list[dict]) -> set[str]:
    """rel_paths reachable as the target of some [[wikilink]] (title or glossary term)."""
    title_to_path: dict[str, str] = {}
    glossary_rel: str | None = None
    glossary_terms: set[str] = set()
    for a in articles:
        rel = a["rel_path"].as_posix()
        title = _norm(str((a["frontmatter"] or {}).get("title", "")))
        if title:
            title_to_path.setdefault(title, rel)
        if rel == "glossary.md":
            glossary_rel = rel
            for h in HEADING_RE.findall(a["text"]):
                if _norm(h) != "glossary":
                    glossary_terms.add(_norm(h))

    referenced: set[str] = set()
    for a in articles:
        for m in WIKILINK_RE.finditer(a["text"]):
            key = _norm(m.group(1))
            if key in title_to_path:
                referenced.add(title_to_path[key])
            elif glossary_rel and key in glossary_terms:
                referenced.add(glossary_rel)
    return referenced


def check_orphans(articles: list[dict], nav_paths: set[str]) -> list[Finding]:
    referenced = _referenced_pages(articles)
    findings: list[Finding] = []
    for a in articles:
        fm = a["frontmatter"] or {}
        rel = a["rel_path"].as_posix()
        if rel == "index.md" or fm.get("orphan_ok"):
            continue
        if rel in nav_paths or rel in referenced:
            continue
        findings.append(("ORPHAN", rel, "not in nav and not referenced by any wikilink"))
    return findings


def nav_paths_from_mkdocs(kb_root: Path) -> set[str]:
    import mkdocs_yaml
    mk = kb_root / "mkdocs.yml"
    if not mk.exists():
        return set()
    cfg = mkdocs_yaml.load(mk)
    found: set[str] = set()

    def walk(node):
        if isinstance(node, str):
            found.add(node)
        elif isinstance(node, list):
            for item in node:
                walk(item)
        elif isinstance(node, dict):
            for value in node.values():
                walk(value)

    walk(cfg.get("nav", []))
    return found


def _glossary_terms(articles: list[dict]) -> list[str]:
    for a in articles:
        if a["rel_path"].as_posix() == "glossary.md":
            terms = [h.strip() for h in HEADING_RE.findall(a["text"])]
            return [t for t in terms if _norm(t) != "glossary"]
    return []


def _xref_exempt(a: dict, kb_config: dict | None) -> bool:
    """Pages whose text is not written by hand: generated pages, and report
    pages that are 1:1 copies of their source (``ingest.verbatim``)."""
    fm = a["frontmatter"] or {}
    if fm.get("generated"):
        return True
    src = fm.get("source_file")
    return (str(fm.get("content_type", "")).lower() == "report" and bool(src)
            and is_verbatim_source(Path(str(src)), kb_config))


def check_missing_xrefs(articles: list[dict], ignore: set[str],
                        kb_config: dict | None = None) -> list[Finding]:
    """XREF: hand-written text mentions a glossary term without a [[wikilink]].

    Generated pages, verbatim report copies and code-owned marker blocks are
    skipped: links there would be overwritten (or would break the 1:1 copy).
    Headings and Markdown link text are not counted as mentions."""
    terms = _glossary_terms(articles)
    findings: list[Finding] = []
    for a in articles:
        rel = a["rel_path"].as_posix()
        if rel == "glossary.md" or _xref_exempt(a, kb_config):
            continue
        text = MARKER_BLOCK_RE.sub(" ", a["text"])
        text = MD_LINK_RE.sub(" ", HEADING_LINE_RE.sub(" ", text))
        plain = re.sub(r"\s+", " ", WIKILINK_RE.sub(" ", text).lower())
        for term in terms:
            n = _norm(term)
            if n in ignore:
                continue
            if re.search(rf"\b{re.escape(n)}\b", plain):
                findings.append(("XREF", rel, f"mentions '{term}' without a [[wikilink]]"))
    return findings


def _norm_term(h: str) -> str:
    """Collapse a term heading to its concept key: drop the parenthetical
    qualifier/abbreviation, punctuation, a trailing plural 's', and case."""
    h = re.sub(r"\s*\([^)]*\)", "", h)
    h = re.sub(r"[^\w\s]", "", h).strip().lower()
    h = re.sub(r"s\b", "", h)
    return re.sub(r"\s+", " ", h)


def check_glossary_hygiene(articles: list[dict], allow_scoped: set[str] | None = None) -> list[Finding]:
    """Guard the glossary against the two regressions #18 cleaned up: near-duplicate
    term entries (short-form vs ``Term (ABBREV)``/plural) and trailing whitespace
    (which splits ``Domain:`` buckets and runs compact fields together).

    ``allow_scoped`` is a set of normalised concept keys where distinct parenthetical
    scopes (e.g. ``(ESRS)`` vs ``(VSME)``) are intentional, not duplicates."""
    gloss = next((a for a in articles if a["rel_path"].as_posix() == "glossary.md"), None)
    if not gloss:
        return []
    allow_scoped = allow_scoped or set()
    findings: list[Finding] = []
    groups: dict[str, list[str]] = {}
    for term in _glossary_terms(articles):
        groups.setdefault(_norm_term(term), []).append(term)
    for key, variants in groups.items():
        if len(variants) <= 1:
            continue
        if key in allow_scoped:
            continue
        findings.append(("GLOSSDUP", "glossary.md",
                         f"near-duplicate terms: {', '.join(variants)}"))
    for i, line in enumerate(gloss["text"].split("\n"), 1):
        if line != line.rstrip():
            findings.append(("GLOSSFMT", "glossary.md",
                             f"trailing whitespace (first at line {i})"))
            break
    return findings


def check_report_type(articles: list[dict]) -> list[Finding]:
    """UNTAGGED_REPORT_TYPE (advisory): a report page (`content_type: report`)
    should carry a `report_type:` tag so the reports section can be sub-grouped
    and surfaced per-domain. This is advisory — missing values do not fail CI by
    default — so a KB opts in by adding `UNTAGGED_REPORT_TYPE` to its
    `lint.hard_fail` list only once its reports corpus is fully tagged."""
    findings: list[Finding] = []
    for a in articles:
        fm = a["frontmatter"] or {}
        if str(fm.get("content_type", "")).lower() != "report":
            continue
        if not fm.get("report_type"):
            findings.append(("UNTAGGED_REPORT_TYPE", a["rel_path"].as_posix(),
                             "report page has no report_type"))
    return findings


def check_unreviewed(articles: list[dict]) -> list[Finding]:
    """UNREVIEWED: a page with `status: published` must carry both
    `reviewed_by:` and `reviewed_on:` frontmatter — the published label is a
    promise that a reviewer has signed off on the content. Draft pages are
    exempt; generated pages (`generated: true`) are exempt because they are
    overwritten programmatically and sign-off happens on the source."""
    findings: list[Finding] = []
    for a in articles:
        fm = a["frontmatter"] or {}
        if str(fm.get("status", "")).lower() != "published":
            continue
        if fm.get("generated"):
            continue
        missing = [k for k in ("reviewed_by", "reviewed_on") if not fm.get(k)]
        if missing:
            findings.append(("UNREVIEWED", a["rel_path"].as_posix(),
                             f"status: published but missing {', '.join(missing)}"))
    return findings


def run_deterministic(kb_root: Path, config: dict) -> tuple[list[Finding], bool]:
    lint_cfg = (config or {}).get("lint", {}) or {}
    hard_kinds = set(lint_cfg.get("hard_fail", DEFAULT_HARD_FAIL))
    ignore = {_norm(t) for t in lint_cfg.get("ignore_terms", [])}
    allow_scoped = {_norm_term(t) for t in lint_cfg.get("allow_scoped_terms", [])}

    articles = load(kb_root)
    nav = nav_paths_from_mkdocs(kb_root)
    findings: list[Finding] = []
    findings += check_orphans(articles, nav)
    findings += check_dangling_sources(articles)
    findings += check_stale(articles)
    findings += check_missing_xrefs(articles, ignore, config)
    findings += check_glossary_hygiene(articles, allow_scoped)
    findings += check_unreviewed(articles)
    findings += check_report_type(articles)

    lines = [f"{k}\t{p}\t{d}" for k, p, d in findings]
    log_dir = kb_root / "logs"
    log_dir.mkdir(exist_ok=True)
    (log_dir / "lint.log").write_text("\n".join(lines) + ("\n" if lines else ""),
                                      encoding="utf-8")

    hard_failed = any(k in hard_kinds for k, _, _ in findings)
    counts: dict[str, int] = {}
    for k, _, _ in findings:
        counts[k] = counts.get(k, 0) + 1
    summary = ", ".join(f"{k}={counts[k]}" for k in sorted(counts)) or "no findings"
    print(f"lint: {summary} | hard_fail={'YES' if hard_failed else 'no'}")
    return findings, hard_failed


def run_deep(kb_root: Path, config: dict) -> list[Finding]:
    articles = load(kb_root)
    canon = [a for a in articles
             if a["rel_path"].parts[0] in ("standards", "frameworks")
             and a["rel_path"].name == "index.md"]
    if not canon:
        return []
    fw_raw = (config or {}).get("framework_path", "../kb-framework")
    fw_path = (kb_root / fw_raw).resolve()
    prompt = load_agent_prompt(fw_path, "linter")
    blocks = "\n\n---\n\n".join(
        f"# PAGE: {a['rel_path'].as_posix()}\n{_strip_frontmatter(a['text'])[:4000]}"
        for a in canon)
    reply = enrich_call("lint", prompt, blocks, resolve_enrich(config or {}), label="lint")

    findings: list[Finding] = []
    for m in CONTRA_RE.finditer(reply):
        findings.append(("CONTRADICTION", f"{m.group(1)} vs {m.group(2)}", m.group(3).strip()))
    return findings


def main() -> int:
    import argparse
    import yaml
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", required=True)
    parser.add_argument("--deep", action="store_true")
    args = parser.parse_args()

    kb_root = Path(args.kb).resolve()
    cfg_file = kb_root / "config" / "kb.yaml"
    config = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {}

    findings, hard_failed = run_deterministic(kb_root, config or {})
    if args.deep:
        deep = run_deep(kb_root, config or {})
        for k, p, d in deep:
            print(f"  {k}\t{p}\t{d}")
    return 1 if hard_failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
