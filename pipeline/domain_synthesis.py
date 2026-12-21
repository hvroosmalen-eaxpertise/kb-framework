"""
Domain synthesis: a code-owned section on each domain page with an LLM-written
synthesis of the reports filed under that domain, followed by a list of those
reports (link + summary).

For KBs whose reports are verbatim copies (``ingest.verbatim``) the reports are
never merged into domain pages. Instead, with ``ingest.domain_synthesis: true``
in ``config/kb.yaml``, every ingest regenerates the section of each domain the
new report is tagged with. Hand-written text on the domain page (its intro) is
kept: only the block between ``<!-- domain:begin -->`` and
``<!-- domain:end -->`` is replaced.

Standalone::

    python domain_synthesis.py --kb <path-to-kb> [--domain TAG]
"""

from __future__ import annotations

import argparse
import os
import re
from pathlib import Path

import yaml

BEGIN = "<!-- domain:begin -->"
END = "<!-- domain:end -->"
TOTAL_CHARS = 24000       # all excerpts together; keeps the prompt inside a 32K context
MIN_CHARS = 2000          # per report, however many reports a domain has
MAX_REPORTS = 12          # newest first
_HEADING = re.compile(r"^#{1,4}\s+(.+)$", re.M)
_STOP = set("""a an and are as at be by for from in into is it of on or that the this to with
over under its their than how what which who why when where can not no new more most""".split())
_WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]")


def _frontmatter(text: str) -> tuple[dict, str]:
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            try:
                return (yaml.safe_load(parts[1]) or {}), parts[2].strip()
            except yaml.YAMLError:
                pass
    return {}, text.strip()


def _tags(fm: dict) -> list[str]:
    doms = fm.get("domain") or []
    if isinstance(doms, str):
        doms = [doms]
    return [str(d).upper() for d in doms]


def reports_for_domain(docs_root: Path, tag: str) -> list[dict]:
    """Every report page under docs/reports/ tagged with ``tag``, newest first."""
    out = []
    for path in sorted((docs_root / "reports").rglob("*.md")):
        if path.name == "index.md":
            continue
        fm, body = _frontmatter(path.read_text(encoding="utf-8"))
        if tag.upper() not in _tags(fm):
            continue
        out.append({
            "path": path,
            "title": " ".join(str(fm.get("title") or path.stem).split()),
            "year": fm.get("source_year") or path.parent.name,
            "summary": " ".join(str(fm.get("summary") or "").split()),
            "body": re.sub(r"!\[[^\]]*\]\([^)]*\)", "", body),
        })
    out.sort(key=lambda r: (str(r["year"]), r["title"].lower()), reverse=True)
    return out


def _terms(text: str) -> set[str]:
    """Lower-case word stems (first 6 letters) without stop words."""
    return {w[:6] for w in re.findall(r"[a-z][a-z-]{2,}", text.lower()) if w not in _STOP}


def split_sections(body: str) -> list[tuple[str, str]]:
    """``(heading, text)`` per Markdown section, in document order."""
    marks = list(_HEADING.finditer(body))
    if not marks:
        return [("", body)]
    out = [("", body[:marks[0].start()])] if marks[0].start() else []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        out.append((m.group(1).strip(), body[m.start():end]))
    return out


def _looks_like_toc(text: str) -> bool:
    """A table of contents: mostly short lines ending in page numbers or dot leaders."""
    lines = [l for l in text.splitlines() if l.strip()]
    if len(lines) < 5:
        return False
    tocish = sum(bool(re.search(r"(\.{3,}|\s)\d{1,3}\s*\|?\s*$", l)) for l in lines)
    return tocish / len(lines) > 0.5


def select_excerpt(body: str, domain_terms: set[str], budget: int) -> str:
    """The sections of a report that best match the domain, up to ``budget``
    characters, kept in document order. A section scores by how many domain
    terms its heading (weighted x3) and text contain, per 1,000 characters so
    long sections do not win by size alone. Tables of contents are skipped.
    With no matching section, the start of the report is used."""
    scored = []
    for i, (heading, text) in enumerate(split_sections(body)):
        if not text.strip() or _looks_like_toc(text):
            continue
        words = re.findall(r"[a-z][a-z-]{2,}", text.lower())
        hits = sum(w[:6] in domain_terms for w in words)
        head_hits = len(_terms(heading) & domain_terms)
        score = 3 * head_hits + hits * 1000 / max(len(text), 1000)
        scored.append((score, i, text))
    picked, used = [], 0
    for score, i, text in sorted(scored, key=lambda t: -t[0]):
        if score <= 0 or used >= budget:
            break
        chunk = text[: budget - used]
        picked.append((i, chunk))
        used += len(chunk)
    if not picked:
        return body[:budget]
    return "\n\n[...]\n\n".join(t.strip() for _, t in sorted(picked))


def build_input(tag: str, title: str, description: str, reports: list[dict],
                keywords: list[str] | None = None) -> str:
    reports = reports[:MAX_REPORTS]
    domain_terms = _terms(" ".join([tag.replace("-", " "), title, description, *(keywords or [])]))
    budget = max(MIN_CHARS, TOTAL_CHARS // max(len(reports), 1))
    parts = [f"DOMAIN: {tag} — {title}", f"DESCRIPTION: {description or title}", "", "REPORTS:"]
    for r in reports:
        excerpt = select_excerpt(r.get("body", r.get("excerpt", "")), domain_terms, budget)
        parts += ["", f"=== {r['title']} ({r['year']}) ===", f"Summary: {r['summary']}",
                  "Excerpts (the parts of this report most relevant to the domain):", excerpt]
    return "\n".join(parts)


def clean_synthesis(text: str) -> str:
    """Strip what the section must not contain: frontmatter, a top-level heading,
    code fences and wikilinks (demoted to their text)."""
    text = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", text.strip())
    text = re.sub(r"\A---\n.*?\n---\n", "", text, flags=re.S)
    text = re.sub(r"\A#\s[^\n]*\n+", "", text.strip())
    text = _WIKILINK.sub(lambda m: m.group(2) or m.group(1), text)
    return text.strip()


def render_block(synthesis: str, reports: list[dict], page: Path) -> str:
    lines = [BEGIN, "", "## Synthesis", ""]
    if synthesis:
        lines += [synthesis, "",
                  f"*Generated from {len(reports[:MAX_REPORTS])} report(s); "
                  "regenerated on every ingest in this domain.*", ""]
    else:
        lines += ["_No synthesis yet._", ""]
    lines += ["## Reports", ""]
    for r in sorted(reports, key=lambda r: r["title"].lower()):
        rel = os.path.relpath(r["path"], page.parent).replace("\\", "/")
        lines += [f"### [{r['title']}]({rel})", "", r["summary"] or "_No summary yet._", ""]
    lines.append(END)
    return "\n".join(lines)


def splice(page_text: str, block: str) -> str:
    """Replace the code-owned block, or append it; text outside stays."""
    pattern = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END), re.S)
    if pattern.search(page_text):
        return pattern.sub(lambda m: block, page_text, count=1)
    return page_text.rstrip() + "\n\n" + block + "\n"


def domain_meta(kb_config: dict, tag: str) -> tuple[str, str]:
    """(title, description) for a domain from ``domain_descriptions``."""
    desc = ((kb_config or {}).get("domain_descriptions") or {}).get(tag) or ""
    if isinstance(desc, dict):
        return str(desc.get("title") or tag), str(desc.get("description") or "")
    return tag, str(desc)


def domain_keywords(kb_config: dict, tag: str) -> list[str]:
    """Optional ``keywords:`` of a domain, to steer which sections are picked."""
    desc = ((kb_config or {}).get("domain_descriptions") or {}).get(tag) or {}
    return [str(k) for k in (desc.get("keywords") or [])] if isinstance(desc, dict) else []


def regenerate(kb_root: Path, framework_path: Path, kb_config: dict,
               tags: list[str] | None = None, call=None, log=print) -> list[Path]:
    """Regenerate the block on each domain page (all domains, or ``tags``).

    ``call(system_prompt, user_content) -> str`` runs the model; by default the
    KB's ``synthesis`` enrichment backend (ingest.enrich_call).
    """
    import ingest   # local import: ingest imports this module lazily too
    domain_map = {str(k).upper(): v for k, v in ((kb_config or {}).get("domains") or {}).items()}
    if call is None:
        enrich_cfg = ingest.resolve_enrich(kb_config or {})
        prompt = ingest.load_agent_prompt(framework_path, "domain-synthesis")
        call = lambda system, user: ingest.enrich_call(  # noqa: E731
            "synthesis", system, user, enrich_cfg, label="domain-synthesis")
    else:
        prompt = ingest.load_agent_prompt(framework_path, "domain-synthesis")
    docs_root = kb_root / "docs"
    written = []
    for tag in [t.upper() for t in (tags or domain_map)]:
        rel = domain_map.get(tag)
        if not rel:
            continue
        page = docs_root / rel
        title, description = domain_meta(kb_config, tag)
        if not page.exists():
            page.parent.mkdir(parents=True, exist_ok=True)
            page.write_text(f"---\ntitle: {title}\ndomain: [{tag}]\ncontent_type: topic\n"
                            f"status: draft\n---\n\n# {title}\n\n{description}\n", encoding="utf-8")
        reports = reports_for_domain(docs_root, tag)
        synthesis = ""
        if reports:
            synthesis = clean_synthesis(call(prompt, build_input(
                tag, title, description, reports, domain_keywords(kb_config, tag))))
        page.write_text(splice(page.read_text(encoding="utf-8"), render_block(synthesis, reports, page)),
                        encoding="utf-8")
        log(f"DOMAIN_SYNTHESIS {tag}: {len(reports)} report(s) → {rel}")
        written.append(page)
    return written


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--kb", required=True)
    parser.add_argument("--domain", action="append", help="Only this domain tag (repeatable)")
    args = parser.parse_args()
    kb_root = Path(args.kb).resolve()
    cfg_file = kb_root / "config" / "kb.yaml"
    kb_config = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {}
    framework_path = (kb_root / kb_config.get("framework_path", "framework")).resolve()
    from dotenv import load_dotenv
    load_dotenv(kb_root / ".env")
    regenerate(kb_root, framework_path, kb_config, args.domain)


if __name__ == "__main__":
    main()
