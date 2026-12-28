"""
Ingestion pipeline: source (PDF or Markdown) → enriched Markdown → docs folder.

Raw sources (PDFs, or MD without frontmatter) are rewritten Wikipedia-style and
tagged. Authored MD (carrying its own leading frontmatter) is preserved verbatim,
with the tagger only filling missing required fields.

Usage:
    python ingest.py --kb <path-to-kb>            # process all .pdf/.docx/.md/.html in inbox/
    python ingest.py --kb <path> --file <source>  # process one source
    python ingest.py --kb <path> --file <source> --source-url <url>  # and record where it came from
"""

import os
import re
import sys
import json
import shutil
import argparse
import datetime
import subprocess
from pathlib import Path

import anthropic
import yaml
from dotenv import load_dotenv

import usage
import mkdocs_yaml
import figures
import ollama_start
import webpage

# ── Paths ──────────────────────────────────────────────────────────────────────

def resolve_paths(kb_root: Path):
    return {
        "inbox":     kb_root / "pipeline" / "inbox",
        "processed": kb_root / "pipeline" / "processed",
        "failed":    kb_root / "pipeline" / "failed",
        "needs_ocr": kb_root / "pipeline" / "needs-ocr",
        "docs":      kb_root / "docs",
        "logs":      kb_root / "logs",
        "config":    kb_root / "config" / "kb.yaml",
    }

# ── Logging ────────────────────────────────────────────────────────────────────

def log(log_file: Path, level: str, message: str):
    timestamp = datetime.datetime.now().isoformat(timespec="seconds")
    entry = f"{timestamp} [{level}] {message}\n"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with open(log_file, "a", encoding="utf-8") as f:
        f.write(entry)
    print(entry.strip())

# ── PDF extraction ─────────────────────────────────────────────────────────────

def extract_markdown(pdf_path: Path, fig_cfg: dict | None = None) -> str:
    """Convert PDF to raw Markdown.

    Primary: docling (preserves tables as pipe tables, keeps heading hierarchy
    and reading order). Last-resort fallback: pypdf plain text, so an
    environment without docling still ingests at today's quality. See
    EurSuRA-kb/specs/2026-10-22-pdf-extractor-eval-results.md for the
    comparison that picked docling.

    The docling run keeps picture images (EurSuRA-kb #36) and is cached, so
    ``figures.extract_figures`` reuses the same conversion instead of paying
    for a second one.
    """
    try:
        doc = figures.convert_for_kb(pdf_path, fig_cfg or figures.DEFAULTS)
        return doc.export_to_markdown()
    except ImportError:
        pass

    try:
        import pypdf
        reader = pypdf.PdfReader(str(pdf_path))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n\n".join(pages)
    except ImportError:
        pass

    raise RuntimeError("No PDF extraction tool available. Install docling or pypdf.")


def extract_content(src_path: Path, fig_cfg: dict | None = None) -> str:
    """Raw Markdown for a source, dispatched by extension.

    `.pdf` → docling/pypdf extraction; `.docx` → docling; `.md` → the file
    *is* the content; `.html` → its article text; anything else is unsupported and routed to failed/ by
    the caller.
    """
    suffix = src_path.suffix.lower()
    if suffix == ".pdf":
        return extract_markdown(src_path, fig_cfg)
    if suffix == ".docx":
        return extract_docx(src_path)
    if suffix == ".md":
        return src_path.read_text(encoding="utf-8")
    if suffix == ".html":
        return webpage.extract(src_path.read_bytes())[0]
    raise RuntimeError(f"Unsupported source type: {src_path.suffix} ({src_path.name})")


SOURCE_SUFFIXES = (".pdf", ".docx", ".md", ".html")


def extract_docx(docx_path: Path) -> str:
    """Convert a Word (.docx) document to Markdown with docling, which keeps
    headings and tables. There is no fallback: without docling the source
    fails loud to pipeline/failed/."""
    try:
        doc = figures.convert_docx(str(docx_path))
    except ImportError as e:
        raise RuntimeError("Word (.docx) sources need docling: pip install docling") from e
    return doc.export_to_markdown()


def discover_sources(inbox: Path, file_arg: str | None):
    """Sources to ingest: a single --file, else every .pdf, .docx, .md and .html in the inbox.
    Word lock files (``~$name.docx``) are skipped."""
    if file_arg:
        return [Path(file_arg)]
    return sorted(p for suffix in SOURCE_SUFFIXES for p in inbox.glob(f"*{suffix}")
                  if not p.name.startswith("~$"))


# English function words that are near-ubiquitous in real prose but essentially
# absent from mojibake (a broken font/ToUnicode map maps glyphs to junk codepoints).
_READABLE_MARKERS = (" the ", " and ", " of ", " to ", " that ", " is ", " in ")


class NeedsOCRError(RuntimeError):
    """PDF extraction yielded unusable text (image-only or broken font map).

    Carried as its own type so the ingest exception handler can route the
    source to pipeline/needs-ocr/ instead of pipeline/failed/, keeping OCR
    candidates separable from genuine ingest errors.
    """


def extraction_looks_readable(text: str, min_ratio: float = 1 / 500) -> bool:
    """Cheap guard against unusable extraction *before* any enrichment spend.

    Catches both failure modes a char-count check misses on its own: an image-only
    PDF (near-empty text) and a broken-font PDF (high char count but mojibake).
    Real English runs ~1 marker per 50-90 chars; mojibake ~1 per 13000. A 1/500
    threshold sits well inside that gap.
    """
    if not text.strip():
        return False
    low = text.lower()
    hits = sum(low.count(m) for m in _READABLE_MARKERS)
    return hits >= len(low) * min_ratio

# ── Claude enrichment ──────────────────────────────────────────────────────────

def load_agent_prompt(framework_path: Path, agent_name: str) -> str:
    agent_file = framework_path / "agents" / f"{agent_name}.md"
    text = agent_file.read_text(encoding="utf-8")
    # Extract the content between the first ```...``` block as the system prompt
    import re
    match = re.search(r"```\n(.*?)```", text, re.DOTALL)
    return match.group(1).strip() if match else text

def call_claude(system_prompt: str, user_content: str, model="claude-sonnet-4-6",
                label: str = "") -> str:
    client = anthropic.Anthropic()
    message = client.messages.create(
        model=model,
        max_tokens=4096,
        system=system_prompt,
        messages=[{"role": "user", "content": user_content}]
    )
    usage.record(model, message.usage, label)
    return message.content[0].text


# ── Enrichment backend dispatch ─────────────────────────────────────────────────
#
# Each enrichment call (tagger, rewrite, merge, glossary) is routed to a backend
# by config. The built-in default is all-Claude, so a KB with no `enrich:` block
# behaves exactly as before. See config/kb.yaml `enrich:` to opt into local Ollama.

DEFAULT_ENRICH = {
    "backends": {"claude": {"model": "claude-sonnet-4-6"}},
    "tasks": {"tagger": "claude", "rewrite": "claude",
              "merge": "claude", "glossary": "claude"},
}


def resolve_enrich(kb_config: dict) -> dict:
    """Deep-merge a KB's `enrich:` block over the all-Claude default.

    A missing block, or missing keys within it, resolve to Claude — the change
    is opt-in and never alters behaviour for a KB that says nothing.
    """
    cfg = kb_config.get("enrich") or {}
    return {
        "backends": {**DEFAULT_ENRICH["backends"], **(cfg.get("backends") or {})},
        "tasks": {**DEFAULT_ENRICH["tasks"], **(cfg.get("tasks") or {})},
        "rewrite": dict(cfg.get("rewrite") or {}),
    }


def _strip_think(text: str) -> str:
    """Remove qwen3-style <think>...</think> chain-of-thought from model output."""
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def call_ollama(system_prompt: str, user_content: str, model: str,
                host: str = "http://localhost:11434", num_ctx: int = 8192,
                temperature: float = 0.1, timeout: int = 1200,
                label: str = "") -> str:
    """Local enrichment via Ollama's /api/chat. Fails loud (no silent fallback).

    When Ollama is not running on this machine, it is started first.

    Guards against silent context truncation: if the prompt alone would fill most
    of ``num_ctx``, we raise rather than let Ollama quietly drop the overflow.

    ``timeout`` is the HTTP request timeout in seconds (default 1200 = 20 min).
    Large PDFs or slow hardware may need it raised; set per-KB in the
    ``enrich.backends.ollama.timeout`` config key.
    """
    import urllib.request
    import urllib.error

    approx_in_tokens = (len(system_prompt) + len(user_content)) // 4
    if approx_in_tokens > int(num_ctx * 0.7):
        raise RuntimeError(
            f"ollama input ~{approx_in_tokens} tok exceeds 70% of num_ctx={num_ctx} "
            f"({label}, model={model}); raise num_ctx or shorten input to avoid "
            f"silent truncation")

    payload = {
        "model": model,
        "stream": False,
        "think": False,  # disable qwen3 reasoning; we also strip <think> defensively
        "options": {"num_ctx": num_ctx, "temperature": temperature},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_content},
        ],
    }
    req = urllib.request.Request(
        f"{host.rstrip('/')}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    def send() -> dict:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())

    try:
        try:
            body = send()
        except urllib.error.URLError as e:
            if not ollama_start.can_start(host, e.reason):
                raise
            try:
                ollama_start.start(host)
            except RuntimeError as failed:
                raise RuntimeError(
                    f"ollama backend unreachable at {host} ({label}): {failed}") from e
            body = send()
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise RuntimeError(
            f"ollama backend HTTP {e.code} ({label}, model={model}): {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(
            f"ollama backend unreachable at {host} ({label}): {e.reason}") from e

    content = (body.get("message") or {}).get("content")
    if not content:
        raise RuntimeError(
            f"ollama backend empty response ({label}, model={model}): "
            f"{body.get('error', body)}")
    return _strip_think(content)


def enrich_call(task: str, system_prompt: str, user_content: str,
                enrich_cfg: dict, label: str = "") -> str:
    """Route one enrichment call to its configured backend (Claude or Ollama)."""
    backend_name = enrich_cfg["tasks"].get(task, "claude")
    backend = enrich_cfg["backends"].get(backend_name)
    if backend is None:
        raise RuntimeError(f"enrich task '{task}' → unknown backend '{backend_name}'")
    # Dispatch by backend *type*, not exact name, so a KB can define several
    # backends of the same kind (e.g. `ollama` and `ollama-xl`). Type comes from
    # an explicit `type:` key, else the name prefix (`claude`/`ollama`).
    btype = str(backend.get("type") or backend_name).lower()
    if btype.startswith("claude"):
        return call_claude(system_prompt, user_content,
                           model=backend.get("model", "claude-sonnet-4-6"),
                           label=label or task)
    if btype.startswith("ollama"):
        return call_ollama(system_prompt, user_content,
                           model=backend["model"],
                           host=backend.get("host", "http://localhost:11434"),
                           num_ctx=backend.get("num_ctx", 8192),
                           temperature=backend.get("temperature", 0.1),
                           timeout=backend.get("timeout", 1200),
                           label=label or task)
    raise RuntimeError(
        f"enrich task '{task}' → unsupported backend type '{btype}' (backend '{backend_name}')")

def determine_output_path(docs_root: Path, frontmatter: dict, source_name: str) -> Path:
    content_type = frontmatter.get("content_type", "report")
    domains = frontmatter.get("domain", [])
    year = str(frontmatter.get("source_year", datetime.datetime.now().year))

    if content_type == "standard":
        domain = domains[0].lower().replace("-", "") if domains else "standards"
        return docs_root / "standards" / domain / f"{source_name}.md"
    elif content_type == "directive":
        return docs_root / "standards" / "csrd" / f"{source_name}.md"
    elif content_type == "framework":
        domain = domains[0].lower().replace("-", "") if domains else "frameworks"
        return docs_root / "frameworks" / domain / f"{source_name}.md"
    elif content_type == "report":
        return docs_root / "reports" / year / f"{source_name}.md"
    else:
        return docs_root / f"{source_name}.md"

# ── Domain merge (Layer 1) ──────────────────────────────────────────────────────

MERGEABLE_TYPES = {"standard", "directive", "framework"}
# Types the tagger may return (agents/tagger.md); anything else becomes a report.
KNOWN_TYPES = MERGEABLE_TYPES | {"report", "term", "model"}


def split_frontmatter(text: str):
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            return (yaml.safe_load(parts[1]) or {}), parts[2].strip()
    return {}, text.strip()


# ── Raw-vs-authored fork (Markdown sources) ───────────────────────────────────

# Minimum frontmatter the downstream routing (domain merge) and lint need. An
# authored MD that supplies all of these skips the tagger entirely.
REQUIRED_FM = ("content_type", "domain", "status")


def has_required_fm(fm: dict) -> bool:
    return all(fm.get(k) for k in REQUIRED_FM)


def parse_source_frontmatter(raw_content: str):
    """Split leading frontmatter from extracted content.

    Returns ``(fm, body, malformed)``. Malformed YAML in the leading block is
    not fatal: the source is treated as raw (``fm == {}``, original content
    preserved) and ``malformed`` is True so the caller can log a warning.
    """
    try:
        fm, body = split_frontmatter(raw_content)
        return fm, body, False
    except yaml.YAMLError:
        return {}, raw_content.strip(), True


def uses_sdg(kb_config: dict | None) -> bool:
    """Whether a KB tracks UN SDGs (the sdg field, SDG column, sdg-summary page).

    True when ``sdg: true`` is set, or when the KB's ``domains`` include SDG.
    A KB without a ``domains`` key keeps the legacy behaviour (True); one that
    lists domains without SDG (e.g. AI-kb) does not use SDGs.
    """
    cfg = kb_config or {}
    if "sdg" in cfg:
        return bool(cfg["sdg"])
    if "domains" not in cfg:
        return True
    return any(str(k).upper() == "SDG" for k in (cfg.get("domains") or {}))


_TAGGER_DOMAIN_LINE = re.compile(r"^- domain: .*$", re.M)
_TAGGER_AUDIENCE = "for a sustainability knowledge base"


def tagger_prompt(framework_path: Path, kb_config: dict | None = None) -> str:
    """The tagger system prompt, tailored to the KB being ingested.

    The allowed ``domain`` tags come from the KB's own ``config/kb.yaml``
    ``domains:`` map, so each KB gets its own tags. A KB with ``domains: {}``
    gets ``domain: []`` (everything becomes a report). A KB without a
    ``domains`` key keeps the prompt exactly as written in agents/tagger.md.
    The KB's ``description`` replaces the generic "sustainability" audience.
    An optional ``report_types:`` list adds a ``report_type`` field with those
    values, so new report pages arrive already typed.
    """
    prompt = load_agent_prompt(framework_path, "tagger")
    kb_config = kb_config or {}
    if "domains" in kb_config:
        tags = list(kb_config.get("domains") or {})
        line = ("- domain: one or more of " + " | ".join(tags) if tags else
                "- domain: always [] (this knowledge base has no domains yet)")
        descriptions = kb_config.get("domain_descriptions") or {}
        if tags and descriptions:
            def _desc(t):
                d = descriptions.get(t) or ""
                return d.get("description", "") if isinstance(d, dict) else str(d)
            line += ("; choose only those the article substantively covers, where:\n"
                     + "\n".join(f"  - {t}: {_desc(t)}" for t in tags if _desc(t)))
        prompt = _TAGGER_DOMAIN_LINE.sub(lambda m: line, prompt, count=1)
    report_types = [str(t) for t in (kb_config.get("report_types") or [])]
    if report_types:
        prompt = prompt.replace('content_type: ""\n', 'content_type: ""\nreport_type: ""\n', 1)
        prompt = re.sub(r"(?m)^(- content_type: .*\n)", lambda m: m.group(1) + (
            "- report_type: for a report, one of " + " | ".join(report_types)
            + "; otherwise leave it empty\n"), prompt, count=1)
    if not uses_sdg(kb_config):
        prompt = re.sub(r"(?m)^(sdg: \[\]|- sdg: .*)\n", "", prompt)
    if kb_config.get("description"):
        prompt = prompt.replace(_TAGGER_AUDIENCE,
                                f"for a knowledge base on: {kb_config['description']}")
    return prompt


def _tag(framework_path: Path, source_meta: str, text: str, enrich_cfg: dict,
         kb_config: dict | None = None) -> dict:
    """Run the tagger agent and parse its YAML, mirroring the legacy fallback."""
    tag_prompt = tagger_prompt(framework_path, kb_config)
    fm_yaml = enrich_call("tagger", tag_prompt, f"{source_meta}\n\n---\n\n{text[:6000]}",
                          enrich_cfg, label="tagger")
    fm_yaml = fm_yaml.strip().lstrip("---").strip()
    # Local models sometimes wrap YAML in a ```yaml fence; strip it before parsing.
    fm_yaml = re.sub(r"^```(?:yaml)?\s*|\s*```$", "", fm_yaml.strip()).strip()
    return parse_tagger_yaml(fm_yaml)


_TAG_KEYS = ("title", "nav_title", "summary", "content_type", "domain", "sdg", "topics",
             "status", "source_year", "language", "report_type")


def _valid_year(value) -> bool:
    """A plausible publication year (the tagger template's 0 is not one)."""
    try:
        year = int(value)
    except (TypeError, ValueError):
        return False
    return 1900 <= year <= datetime.date.today().year + 1


_SCALAR_LINE = re.compile(r"^(?P<key>[A-Za-z_]+):[ \t]+(?P<value>\S.*?)[ \t]*$")


def _quote_colon_scalars(text: str) -> str:
    """Quote top-level scalar values that contain ": " (e.g. a title like
    ``KPMG Global AI in Finance: The Decision Advantage``), which a model
    often returns unquoted and which is invalid YAML. Values that are already
    quoted, lists, mappings or block scalars are left alone."""
    out = []
    for line in text.splitlines():
        m = _SCALAR_LINE.match(line)
        if m and ": " in m["value"] and m["value"][0] not in "\"'[{|>&*!":
            value = m["value"].replace("\\", "\\\\").replace('"', '\\"')
            line = f'{m["key"]}: "{value}"'
        out.append(line)
    return "\n".join(out)


def topic_list(value) -> list[str]:
    """Topics as a list. A local model sometimes writes them as one line of text:
    split at commas or semicolons or, without those, at spaces (topics are
    hyphenated keywords, see rules/tagging.md)."""
    if not value:
        return []
    if not isinstance(value, (list, tuple)):
        text = str(value)
        value = re.split(r"[,;\n]", text) if re.search(r"[,;\n]", text) else text.split()
    return [t for t in (str(v).strip() for v in value) if t]


def parse_tagger_yaml(text: str) -> dict:
    """The tagger's YAML as frontmatter, with ``topics`` always a list."""
    fm = _parse_tagger_yaml(text)
    if "topics" in fm:
        fm["topics"] = topic_list(fm["topics"])
    return fm


def _parse_tagger_yaml(text: str) -> dict:
    """Parse the tagger's YAML, salvaging the known keys when a local model
    adds junk (e.g. echoes the whole article as an unquoted ``source_body:``
    value, which breaks YAML). Falls back to a minimal draft report."""
    text = text.split("\n---", 1)[0]          # anything after a closing --- is not YAML
    text = _quote_colon_scalars(text)
    try:
        data = yaml.safe_load(text)
        if isinstance(data, dict):
            # source_* fields are set by code, except the publication year,
            # which only the tagger can read from the document.
            out = {k: v for k, v in data.items()
                   if not str(k).startswith("source_") or k == "source_year"}
            if not _valid_year(out.get("source_year")):
                out.pop("source_year", None)    # the template's 0, or junk
            return out
    except yaml.YAMLError:
        pass
    kept, keep = [], False
    for line in text.splitlines():
        m = re.match(r"^([A-Za-z_]+):", line)
        if m:
            keep = m.group(1) in _TAG_KEYS
        elif not re.match(r"^\s+-|^-\s|^\s{2,}\S", line):
            keep = False
        if keep:
            kept.append(line)
    try:
        data = yaml.safe_load("\n".join(kept))
        if isinstance(data, dict) and data:
            return data
    except yaml.YAMLError:
        pass
    return {"content_type": "report", "status": "draft"}


def is_verbatim_source(src_path: Path, kb_config: dict | None) -> bool:
    """True when the KB keeps this source type's text as-is (no rewrite).

    Opt-in per KB in ``config/kb.yaml``::

        ingest:
          verbatim: [docx]      # extensions, with or without the dot

    Without the setting every source is rewritten as before.
    """
    exts = ((kb_config or {}).get("ingest") or {}).get("verbatim") or []
    wanted = {("." + str(e).lower().lstrip(".")) for e in exts}
    return src_path.suffix.lower() in wanted


def build_article(existing_fm: dict, body: str, raw_content: str,
                  framework_path: Path, source_meta: str, enrich_cfg: dict,
                  kb_config: dict | None = None, verbatim: bool = False):
    """Produce ``(article_md, frontmatter)`` for a source.

    Authored MD (leading frontmatter present) is preserved verbatim and the
    tagger only fills missing required fields — the author always wins on
    conflicts. A ``verbatim`` source (see ``is_verbatim_source``) keeps its
    extracted text and is only tagged. Other raw content (no frontmatter) is
    rewritten Wikipedia-style and fully tagged, exactly as PDFs have always
    been handled.
    """
    if existing_fm:
        if has_required_fm(existing_fm):
            return body, dict(existing_fm)
        tagger_fm = _tag(framework_path, source_meta, body, enrich_cfg, kb_config)
        return body, {**tagger_fm, **existing_fm}

    if verbatim:
        return body, _tag(framework_path, source_meta, body, enrich_cfg, kb_config)

    article_md = rewrite_full(raw_content, framework_path, source_meta, enrich_cfg)
    return article_md, _tag(framework_path, source_meta, article_md, enrich_cfg, kb_config)


# ── Chunked rewrite (whole source, not only its first 12K characters) ────────

DEFAULT_REWRITE = {"chunk_chars": 12000, "section_words": 400, "max_chunks": None}
_TAIL_RE = re.compile(r"(?im)^#{1,3}\s*(see also|references|notes|sources)\b")


def split_chunks(text: str, size: int) -> list[str]:
    """Split Markdown into chunks of at most ``size`` characters, cutting at
    headings where possible, else at paragraph breaks, else hard."""
    blocks = re.split(r"(?m)^(?=#{1,6} )", text)
    pieces = []
    for b in blocks:
        while len(b) > size:
            cut = b.rfind("\n\n", 0, size)
            cut = cut if cut > size // 2 else size
            pieces.append(b[:cut])
            b = b[cut:]
        if b.strip():
            pieces.append(b)
    chunks, cur = [], ""
    for p in pieces:
        if cur and len(cur) + len(p) > size:
            chunks.append(cur)
            cur = ""
        cur += p
    if cur.strip():
        chunks.append(cur)
    return chunks


def _clean_section(md: str) -> str:
    """Normalise a continuation part: drop any title, footnote definitions and
    tail sections, and point every citation at the single source [^1]."""
    md = re.sub(r"(?m)^# .*\n?", "", md)
    m = _TAIL_RE.search(md)
    if m:
        md = md[:m.start()]
    md = re.sub(r"(?m)^\[\^[^\]]+\]:.*\n?", "", md)
    md = re.sub(r"\[\^[^\]]+\]", "[^1]", md)
    return md.strip()


def _insert_before_tail(article: str, extra: str) -> str:
    m = _TAIL_RE.search(article)
    if not m:
        return article.rstrip() + "\n\n" + extra + "\n"
    return article[:m.start()].rstrip() + "\n\n" + extra + "\n\n" + article[m.start():]


_TABLE_PAD_RE = re.compile(r"[ \t]{2,}")
_TABLE_RULE_RE = re.compile(r"-{4,}")


def compact_tables(text: str) -> str:
    """Squeeze the padding docling puts in Markdown table rows (cells padded
    with spaces to the widest cell, rules of hundreds of dashes). Only lines
    that start with ``|`` change, so prose and code keep their spacing. Wide
    tables can triple a source's length, and every extra chunk is an extra
    slow model call (EurSuRA VSME Basis for Conclusions: 1.23M chars)."""
    out = []
    for line in text.split("\n"):
        if line.lstrip().startswith("|"):
            line = _TABLE_RULE_RE.sub("---", _TABLE_PAD_RE.sub(" ", line))
        out.append(line)
    return "\n".join(out)


def _halves(text: str) -> tuple[str, str]:
    mid = len(text) // 2
    cut = text.rfind("\n\n", 0, mid)
    cut = cut if cut > 0 else mid
    return text[:cut], text[cut:]


def _rewrite_section(prompt: str, head: str, chunk: str, enrich_cfg: dict,
                     label: str) -> list[str]:
    """Rewrite one later chunk. A chunk the model cannot finish (a local model
    stuck in a repetition loop, a timeout) is retried as two halves; a half
    that still fails is skipped with a warning, so one bad passage no longer
    sends the whole source to pipeline/failed/ after hours of work."""
    try:
        return [enrich_call("rewrite", prompt, f"{head}\n\n---\n\n{chunk}",
                            enrich_cfg, label=label)]
    except Exception as e:
        print(f"WARN {label} failed ({str(e)[:120]}); retrying as two halves", flush=True)
    outs = []
    for n, half in enumerate(_halves(chunk), start=1):
        try:
            outs.append(enrich_call("rewrite", prompt, f"{head}\n\n---\n\n{half}",
                                    enrich_cfg, label=f"{label} half {n}"))
        except Exception as e:
            print(f"WARN SECTION_SKIPPED {label} half {n}: {str(e)[:120]}", flush=True)
    return outs


def rewrite_full(raw_content: str, framework_path: Path, source_meta: str,
                 enrich_cfg: dict) -> str:
    """Rewrite the whole source Wikipedia-style.

    The first chunk gets the normal rewrite (title, lead, structure,
    references). Every later chunk is rewritten into further ``##`` sections
    by the ``wikipedia-section`` agent and inserted before See Also /
    References. A source that fits in one chunk behaves exactly as before.
    ``enrich.rewrite.max_chunks`` caps the number of chunks (``None`` = all).
    """
    cfg = {**DEFAULT_REWRITE, **(enrich_cfg.get("rewrite") or {})}
    chunks = split_chunks(compact_tables(raw_content), int(cfg["chunk_chars"]))
    if cfg.get("max_chunks"):
        chunks = chunks[: int(cfg["max_chunks"])]
    wiki_prompt = load_agent_prompt(framework_path, "wikipedia-style")
    article = enrich_call("rewrite", wiki_prompt,
                          f"{source_meta}\n\n---\n\n{chunks[0] if chunks else ''}",
                          enrich_cfg, label="wikipedia-style")
    if len(chunks) <= 1:
        return article

    title = next((l[2:].strip() for l in article.splitlines() if l.startswith("# ")), "")
    sec_prompt = load_agent_prompt(framework_path, "wikipedia-section").replace(
        "{max_words}", str(cfg["section_words"]))
    parts = []
    for i, chunk in enumerate(chunks[1:], start=2):
        head = f"{source_meta}\nArticle title: {title}\nPart {i} of {len(chunks)}"
        for out in _rewrite_section(sec_prompt, head, chunk, enrich_cfg,
                                    f"wikipedia-section {i}/{len(chunks)}"):
            cleaned = _clean_section(out)
            if cleaned:
                parts.append(cleaned)
    return _insert_before_tail(article, "\n\n".join(parts))


def _domain_key(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s).upper())


# Spellings local models use for configured domain tags.
_DOMAIN_ALIASES = {"GHGPROTOCOL": "GHG", "GREENHOUSEGASPROTOCOL": "GHG",
                   "UNSDGS": "SDG", "SDGS": "SDG", "SUSTAINABLEDEVELOPMENTGOALS": "SDG",
                   "EUTAXONOMY": "EU-TAXONOMY", "TAXONOMY": "EU-TAXONOMY"}


def normalize_domains(domains, domain_map: dict) -> list:
    """Map the tagger's domain strings onto the KB's configured tags
    ("GHG Protocol" → GHG, "EU Taxonomy" → EU-TAXONOMY). Unknown values are
    kept as written; duplicates are dropped; order is preserved."""
    if not domains:
        return []
    if isinstance(domains, str):
        domains = [domains]
    by_key = {_domain_key(k): k for k in domain_map}
    out = []
    for d in domains:
        key = _domain_key(d)
        tag = by_key.get(key) or by_key.get(_domain_key(_DOMAIN_ALIASES.get(key, ""))) or str(d)
        if tag not in out:
            out.append(tag)
    return out


def decide_placement(frontmatter: dict, article_md: str, kb_config: dict,
                     log_file: Path | None = None, name: str = "") -> None:
    """Give a source its own report page instead of merging it into a domain
    page when merging would lose content or put it in the wrong place.

    - A long article (more than ``merge.max_article_chars``, default 8000 —
      what the merge step can take in) becomes a report: its domain tags still
      list it under "Sources & further reading" on the domain pages.
    - A "standard"/"framework"/"directive" without a recognised domain also
      becomes a report (avoids paths like docs/standards/standards/).
    Changes ``frontmatter`` in place and keeps the tagger's type as
    ``source_type``.
    """
    ctype = frontmatter.get("content_type")
    if ctype not in KNOWN_TYPES:
        # A type the tagger invented (e.g. "guidance") has no folder of its
        # own and would land in docs/ itself: treat it as a report.
        if ctype:
            frontmatter["source_type"] = ctype
        frontmatter["content_type"] = "report"
        if log_file is not None:
            log(log_file, "INFO", f"OWN_PAGE {name}: unknown type {ctype!r} → report")
        return
    if ctype not in MERGEABLE_TYPES:
        return
    domains = {k.upper() for k in (kb_config.get("domains") or {})}
    known = [d for d in frontmatter.get("domain") or [] if str(d).upper() in domains]
    limit = int(((kb_config.get("merge") or {}).get("max_article_chars")) or 8000)
    reason = ("article longer than the merge limit" if len(article_md) > limit
              else "no recognised domain" if not known else "")
    if not reason:
        return
    frontmatter["source_type"] = ctype
    frontmatter["content_type"] = "report"
    frontmatter.setdefault("report_type", "standards-guidance")
    if log_file is not None:
        log(log_file, "INFO", f"OWN_PAGE {name}: {ctype} → report ({reason})")


def domain_index_path(docs_root: Path, frontmatter: dict, domain_map: dict):
    """The canonical index.md a mergeable article should fold into, or None."""
    if frontmatter.get("content_type") not in MERGEABLE_TYPES:
        return None
    for d in frontmatter.get("domain", []) or []:
        rel = domain_map.get(str(d).upper())
        if rel:
            return docs_root / rel
    return None


def merge_into_domain(framework_path: Path, existing_body: str, new_body: str,
                      source_meta: str, enrich_cfg: dict) -> str:
    prompt = load_agent_prompt(framework_path, "domain-merge")
    user_input = (
        f"{source_meta}\n\n=== EXISTING ARTICLE ===\n\n{existing_body}\n\n"
        f"=== NEW MATERIAL ===\n\n{new_body[:8000]}"
    )
    return enrich_call("merge", prompt, user_input, enrich_cfg, label="domain-merge")


def merge_frontmatter(existing_fm: dict, new_fm: dict, source_file: str) -> dict:
    fm = dict(existing_fm)
    fm["date_updated"] = datetime.date.today().isoformat()
    # Provenance (which PDFs fed this page) lives in `source_files`, NOT `sources` —
    # `sources` is reserved for domain-slug references that lint/synthesis resolve.
    files = fm.get("source_files") or []
    if source_file not in files:
        files.append(source_file)
    fm["source_files"] = files
    topics = list(dict.fromkeys(topic_list(fm.get("topics")) + topic_list(new_fm.get("topics"))))
    if topics:
        fm["topics"] = topics
    return fm


# ── Glossary upsert (Layer 2) ─────────────────────────────────────────────────

def _split_glossary(text: str):
    parts = re.split(r"(?m)^(?=### )", text)
    preamble = parts[0]
    entries = []
    for block in parts[1:]:
        m = re.match(r"### (.+)", block)
        entries.append((m.group(1).strip() if m else "", block))
    return preamble, entries


def _norm_block(block: str) -> str:
    body = re.sub(r"\n+---\s*$", "", block.rstrip()).rstrip()
    return body + "\n\n---\n\n"


def upsert_glossary(glossary_text: str, new_entries_md: str) -> str:
    """Term-level merge: update an existing `### Term` in place, else append."""
    preamble, entries = _split_glossary(glossary_text)
    index = {t.lower(): i for i, (t, _) in enumerate(entries)}
    _, new_entries = _split_glossary(new_entries_md)
    for term, block in new_entries:
        if not term:
            continue
        key = term.lower()
        if key in index:
            entries[index[key]] = (term, block)
        else:
            index[key] = len(entries)
            entries.append((term, block))
    # Glossary terms always render alphabetically (case-insensitive), regardless of
    # the order sources contributed them.
    entries.sort(key=lambda e: e[0].lower())
    body = "".join(_norm_block(b) for _, b in entries)
    pre = re.sub(r"\n+---\s*$", "", preamble.rstrip()).rstrip()
    return pre + "\n\n---\n\n" + body


def enrich_glossary(paths: dict, framework_path: Path, article_md: str, source_meta: str,
                    enrich_log: Path, enrich_cfg: dict):
    glossary = paths["docs"] / "glossary.md"
    if not glossary.exists():
        glossary.parent.mkdir(parents=True, exist_ok=True)
        glossary.write_text("---\ntitle: Glossary\n---\n\n# Glossary\n\n", encoding="utf-8")
    prompt = load_agent_prompt(framework_path, "term-enricher")
    entries = enrich_call("glossary", prompt, f"{source_meta}\n\n---\n\n{article_md[:8000]}",
                          enrich_cfg, label="glossary")
    if "###" not in entries:
        return
    merged = upsert_glossary(glossary.read_text(encoding="utf-8"), entries)
    merged = "\n".join(line.rstrip() for line in merged.split("\n"))
    glossary.write_text(merged, encoding="utf-8")
    count = len(re.findall(r"(?m)^### ", entries))
    log(enrich_log, "INFO", f"GLOSSARY_UPSERT {count} entries")


# ── Nav update ────────────────────────────────────────────────────────────────

_YEARS_BEGIN = "<!-- years:begin -->"
_YEARS_END = "<!-- years:end -->"


def _link_year_from_reports_index(docs_root: Path, year: str) -> None:
    """Keep a code-owned list of year overview links (newest first) on
    ``reports/index.md``, when that page exists. Text outside the markers is
    left alone."""
    index = docs_root / "reports" / "index.md"
    if not index.exists():
        return
    text = index.read_text(encoding="utf-8")
    if _YEARS_BEGIN not in text:
        text = text.rstrip() + f"\n\n{_YEARS_BEGIN}\n{_YEARS_END}\n"
    head, rest = text.split(_YEARS_BEGIN, 1)
    block, tail = rest.split(_YEARS_END, 1)
    years = set(re.findall(r"\[(\d{4})\]\(\1/index\.md\)", block)) | {year}
    links = "\n".join(f"- [{y}]({y}/index.md)" for y in sorted(years, reverse=True))
    new = f"{head}{_YEARS_BEGIN}\n\n{links}\n\n{_YEARS_END}{tail}"
    if new != text:
        index.write_text(new, encoding="utf-8")


def ensure_year_index(docs_root: Path, year: str) -> Path:
    """Create ``reports/<year>/index.md`` when it is missing, so the nav's
    "Overview" entry for that year resolves and a --strict build passes.
    An existing page (often hand-written) is never touched."""
    index = docs_root / "reports" / year / "index.md"
    _link_year_from_reports_index(docs_root, year)
    if not index.exists():
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text(
            f"---\ntitle: Reports — {year}\n"
            f"summary: Source documents from {year} in this knowledge base.\n"
            f"status: draft\n---\n\n"
            f"# Reports — {year}\n\n"
            f"Source documents from {year}, each summarised into its own report page.\n",
            encoding="utf-8")
    return index


_SUMMARY_BEGIN = "<!-- reports:begin -->"
_SUMMARY_END = "<!-- reports:end -->"
_SUMMARY_ENTRY = re.compile(r"^### \[(?P<title>[^\n]*)\]\((?P<file>[^)]+)\)\n\n(?P<summary>.*?)(?=^### |\Z)",
                            re.M | re.S)


def upsert_year_summary(docs_root: Path, year: str, page: Path, title: str, summary: str) -> Path:
    """Add or replace a report's entry (title link + short summary) on its
    year's overview page, ``reports/<year>/index.md``.

    The entries live between marker comments and are kept sorted by title, so
    re-ingesting a source replaces its entry. Text outside the markers is left
    alone. Opt-in per KB: ``ingest: {year_summaries: true}`` in kb.yaml.
    """
    index = ensure_year_index(docs_root, year)
    text = index.read_text(encoding="utf-8")
    if _SUMMARY_BEGIN not in text:
        text = text.rstrip() + f"\n\n{_SUMMARY_BEGIN}\n{_SUMMARY_END}\n"
    head, rest = text.split(_SUMMARY_BEGIN, 1)
    block, tail = rest.split(_SUMMARY_END, 1)
    entries = {m["file"]: (m["title"], m["summary"].strip())
               for m in _SUMMARY_ENTRY.finditer(block.strip() + "\n")}
    rel = os.path.relpath(page, index.parent).replace("\\", "/")
    entries[rel] = (" ".join(str(title).split()).replace("]", ")"),
                    " ".join(str(summary or "").split()) or "_No summary yet._")
    body = "\n\n".join(f"### [{t}]({f})\n\n{s}"
                       for f, (t, s) in sorted(entries.items(), key=lambda kv: kv[1][0].lower()))
    index.write_text(f"{head}{_SUMMARY_BEGIN}\n\n{body}\n\n{_SUMMARY_END}{tail}", encoding="utf-8")
    return index


def _update_nav(mkdocs_yml: Path, out_path: Path, docs_root: Path, title: str, frontmatter: dict):
    """Insert a newly ingested page into the mkdocs.yml nav under the correct section."""
    config = mkdocs_yaml.load(mkdocs_yml)
    nav = config.get("nav", [])
    rel = str(out_path.relative_to(docs_root)).replace("\\", "/")

    content_type = frontmatter.get("content_type", "report")
    year = str(frontmatter.get("source_year", datetime.date.today().year))

    if content_type != "report":
        return  # Only auto-nav reports for now; standards/frameworks are hand-authored

    # Find or create the Reports section
    reports_entry = next((item for item in nav if isinstance(item, dict) and "Reports" in item), None)
    if reports_entry is None:
        nav.append({"Reports": []})
        reports_entry = nav[-1]

    reports_list = reports_entry["Reports"]
    if not isinstance(reports_list, list):
        reports_list = []
        reports_entry["Reports"] = reports_list

    # Find or create the year subsection
    year_entry = next((item for item in reports_list if isinstance(item, dict) and year in item), None)
    if year_entry is None:
        reports_list.append({year: [{"Overview": f"reports/{year}/index.md"}]})
        year_entry = reports_list[-1]

    ensure_year_index(docs_root, year)
    year_list = year_entry[year]
    if not isinstance(year_list, list):
        year_list = []
        year_entry[year] = year_list

    # Skip if already registered
    if any(rel in item.values() for item in year_list if isinstance(item, dict)):
        return

    year_list.append({title: rel})
    config["nav"] = nav
    mkdocs_yml.write_text(mkdocs_yaml.dump(config), encoding="utf-8")


# ── Changelog ─────────────────────────────────────────────────────────────────

def _append_changelog(changelog: Path, pdf_name: str, out_path: Path, docs_root: Path, frontmatter: dict):
    today = datetime.date.today().isoformat()
    rel   = out_path.relative_to(docs_root)
    title = frontmatter.get("title", out_path.stem)
    domain = ", ".join(frontmatter.get("domain", [])) or "—"

    entry = f"- **{pdf_name}** → `{rel}` — {title} (domain: {domain})\n"

    if not changelog.exists():
        changelog.write_text(f"# Changelog\n\n## {today}\n\n### Added (ingested)\n{entry}", encoding="utf-8")
        return

    text = changelog.read_text(encoding="utf-8")

    # Insert under existing date heading if present, else prepend a new date section
    date_heading = f"## {today}"
    section_heading = "### Added (ingested)"

    if date_heading in text:
        if section_heading in text:
            # Append to the existing "Added (ingested)" block for today
            insert_after = text.index(section_heading) + len(section_heading)
            text = text[:insert_after] + "\n" + entry + text[insert_after:]
        else:
            # Add the section heading after today's date heading
            insert_after = text.index(date_heading) + len(date_heading)
            text = text[:insert_after] + f"\n\n{section_heading}\n{entry}" + text[insert_after:]
    else:
        # Prepend a new date block after the first heading line
        first_newline = text.index("\n") + 1
        new_block = f"\n## {today}\n\n{section_heading}\n{entry}\n---\n\n"
        text = text[:first_newline] + new_block + text[first_newline:]

    changelog.write_text(text, encoding="utf-8")


# ── Figures (EurSuRA-kb #36) ─────────────────────────────────────────────────

def _figures_section(src_path: Path, out_path: Path, paths: dict, fig_cfg: dict,
                     slug: str, heading: str, ingest_log: Path, web_md: str = "") -> str:
    """Save the figures of a PDF, or the pictures of a web page (``web_md``, the
    extracted article), under docs/assets/figures/<slug>/ and return the
    Markdown section for ``out_path``. Never fails the ingest: any problem is
    logged and the page is written without figures."""
    if src_path.suffix.lower() not in (".pdf", ".html") or not fig_cfg.get("enabled", True):
        return ""
    out_dir = paths["docs"] / "assets" / "figures" / slug
    try:
        if src_path.suffix.lower() == ".html":
            section, saved, remote = webpage.figures_section(
                web_md, out_dir, out_path, slug, heading, int(fig_cfg.get("max_per_source", 60)))
            log(ingest_log, "INFO",
                f"FIGURES {saved} saved, {remote} left on the web for {src_path.name}")
            return section
        doc = figures.convert_for_kb(src_path, fig_cfg)
        figs = figures.extract_figures(doc, out_dir, fig_cfg)
    except ImportError:
        log(ingest_log, "WARN", f"FIGURES_SKIP {src_path.name}: docling not installed")
        return ""
    except Exception as e:
        log(ingest_log, "WARN", f"FIGURES_SKIP {src_path.name}: {e}")
        return ""
    log(ingest_log, "INFO", f"FIGURES {len(figs)} saved for {src_path.name}")
    return figures.render_section(figs, out_path, slug, heading)


def _inline_images(src_path: Path, article_md: str, out_path: Path, paths: dict,
                   fig_cfg: dict, slug: str, ingest_log: Path) -> str:
    """Verbatim sources: images back in place (figures.inline_images). Never
    fails the ingest: on any problem the placeholders are dropped."""
    if src_path.suffix.lower() == ".docx" and not figures.find_libreoffice():
        log(ingest_log, "WARN", f"IMAGES_PARTIAL {src_path.name}: LibreOffice not found; "
            "embedded pictures are kept, but Word charts/SmartArt may be missing")
    try:
        doc = (figures.convert_docx(str(src_path)) if src_path.suffix.lower() == ".docx"
               else figures.convert_for_kb(src_path, fig_cfg))
        out_dir = paths["docs"] / "assets" / "figures" / slug
        md = figures.inline_images(article_md, doc, out_dir, out_path, fig_cfg)
        log(ingest_log, "INFO", f"IMAGES inlined for {src_path.name}")
        return md
    except Exception as e:
        log(ingest_log, "WARN", f"IMAGES_SKIP {src_path.name}: {e}")
        return article_md.replace(figures.IMAGE_PLACEHOLDER, "")


# ── Main ingest ────────────────────────────────────────────────────────────────

def ingest_source(src_path: Path, paths: dict, framework_path: Path, kb_config: dict,
                  source_url: str | None = None):
    ingest_log  = paths["logs"] / "ingestion.log"
    enrich_log  = paths["logs"] / "enrichment.log"
    source_name = src_path.stem.lower().replace(" ", "-")
    fig_slug    = figures.figure_slug(source_name)
    enrich_cfg  = resolve_enrich(kb_config)

    log(ingest_log, "INFO", f"START {src_path.name}")

    try:
        # 1. Extract raw content (PDF → docling/pypdf; MD → verbatim; HTML → article text)
        fig_cfg = figures.resolve_figures(kb_config)
        is_html = src_path.suffix.lower() == ".html"
        web_meta, web_md = {}, ""
        if is_html:
            raw_content, web_meta = webpage.extract(src_path.read_bytes(), source_url)
            if not is_verbatim_source(src_path, kb_config):
                # Rewritten text: the pictures go in a Figures section, not to the model.
                web_md, raw_content = raw_content, webpage.strip_images(raw_content)
        else:
            raw_content = extract_content(src_path, fig_cfg)
        size_k = len(raw_content) // 1000
        log(ingest_log, "INFO", f"EXTRACTED {size_k}K chars from {src_path.name}")
        if size_k > 500:
            log(enrich_log, "WARN",
                f"LARGE_SOURCE {src_path.name}: {size_k}K chars — enrichment may be slow; "
                f"consider splitting the source or raising enrich.backends.ollama.timeout")

        # 1b. Refuse to enrich unreadable extraction. PDFs with a broken font map
        # yield high-volume mojibake that an LLM will faithfully hallucinate over;
        # image-only PDFs yield near-empty text. Both are caught here before spend.
        # Authored MD is trusted verbatim and skips the check.
        if src_path.suffix.lower() == ".pdf" and not extraction_looks_readable(raw_content):
            raise NeedsOCRError(
                f"unreadable extraction from {src_path.name} ({len(raw_content)} chars, "
                f"likely a broken font encoding or image-only PDF) — needs OCR")

        source_meta = (
            f"Source file: {src_path.name}\n"
            f"Source body: {kb_config.get('default_source_body', 'Unknown')}\n"
            f"Ingest date: {datetime.date.today().isoformat()} (repository metadata, "
            f"not the source's publication date)"
        )

        # 2-3. Authored MD (has frontmatter) is preserved; raw content is
        # rewritten Wikipedia-style and tagged. The presence of a leading
        # frontmatter block is the only signal.
        existing_fm, body, malformed = (({}, raw_content, False) if is_html
                                        else parse_source_frontmatter(raw_content))
        if malformed:
            log(enrich_log, "WARN", f"MALFORMED_FM {src_path.name}: leading block ignored, treated as raw")
        if existing_fm and not body:
            log(enrich_log, "WARN", f"EMPTY_BODY {src_path.name}: authored frontmatter with no body")
        verbatim = is_verbatim_source(src_path, kb_config)
        article_md, frontmatter = build_article(existing_fm, body, raw_content, framework_path, source_meta, enrich_cfg,
                                             kb_config, verbatim)
        log(enrich_log, "INFO",
            f"{'PRESERVED' if existing_fm or verbatim else 'STYLE_APPLIED'} {src_path.name}")

        frontmatter.setdefault("date_added", datetime.date.today().isoformat())
        frontmatter["date_updated"] = datetime.date.today().isoformat()
        frontmatter["source_file"] = src_path.name
        # A web page states its own title, date and address; that beats the tagger's reading.
        frontmatter.update(web_meta)
        if webpage.is_web_url(source_url):
            frontmatter["source_url"] = source_url
        log(enrich_log, "INFO", f"TAGGED {src_path.name} → domain={frontmatter.get('domain')}")

        # 4. Determine target and assemble content (Layer 1: domain merge)
        domain_map = {k.upper(): v for k, v in (kb_config.get("domains") or {}).items()}
        frontmatter["domain"] = normalize_domains(frontmatter.get("domain"), domain_map)
        if verbatim and frontmatter.get("content_type") != "report":
            # A verbatim copy is always its own report page, never merged.
            if frontmatter.get("content_type"):
                frontmatter["source_type"] = frontmatter["content_type"]
            frontmatter["content_type"] = "report"
        decide_placement(frontmatter, article_md, kb_config, enrich_log, src_path.name)
        target_index = domain_index_path(paths["docs"], frontmatter, domain_map)
        if target_index is not None and target_index.exists():
            # Mergeable type with an existing canonical page → grow that page.
            existing_fm, existing_body = split_frontmatter(target_index.read_text(encoding="utf-8"))
            # Figures sections are code-owned: lift them out so the LLM merge
            # cannot drop or garble them, and put them back afterwards.
            existing_body, fig_sections = figures.split_sections(existing_body)
            merged_body = merge_into_domain(framework_path, existing_body, article_md, source_meta, enrich_cfg)
            merged_fm   = merge_frontmatter(existing_fm, frontmatter, src_path.name)
            out_path    = target_index
            fig_sections.pop(fig_slug, None)
            new_section = _figures_section(src_path, out_path, paths, fig_cfg, fig_slug,
                                           f"Figures from {frontmatter.get('title') or src_path.stem}",
                                           ingest_log, web_md)
            if new_section:
                fig_sections[fig_slug] = new_section
            fm_block      = "---\n" + yaml.dump(merged_fm, allow_unicode=True, sort_keys=False) + "---\n\n"
            final_content = fm_block + figures.join_sections(merged_body, fig_sections)
            log(enrich_log, "INFO", f"MERGED {src_path.name} → {out_path.name}")
        else:
            # New domain page, or a standalone type (report/term) → write fresh.
            out_path      = target_index if target_index is not None \
                else determine_output_path(paths["docs"], frontmatter, source_name)
            if verbatim and src_path.suffix.lower() in (".pdf", ".docx"):
                # 1:1 copy: pictures go back in place instead of a Figures section.
                article_md  = _inline_images(src_path, article_md, out_path, paths, fig_cfg,
                                             fig_slug, ingest_log)
                new_section = ""
            elif verbatim and is_html:
                article_md, saved, remote = webpage.localise_images(
                    article_md, paths["docs"] / "assets" / "figures" / fig_slug, out_path,
                    int(fig_cfg.get("max_per_source", 60)))
                log(ingest_log, "INFO",
                    f"IMAGES {saved} saved, {remote} left on the web for {src_path.name}")
                new_section = ""
            else:
                new_section = _figures_section(src_path, out_path, paths, fig_cfg, fig_slug,
                                               "Figures", ingest_log, web_md)
            fm_block      = "---\n" + yaml.dump(frontmatter, allow_unicode=True, sort_keys=False) + "---\n\n"
            final_content = fm_block + figures.upsert_section(article_md, fig_slug, new_section)

        # 5. Write to docs
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(final_content, encoding="utf-8")
        log(ingest_log, "INFO", f"WRITTEN {out_path.relative_to(paths['docs'].parent)}")

        # 5b. Enrich the shared glossary (Layer 2)
        try:
            enrich_glossary(paths, framework_path, article_md, source_meta, enrich_log, enrich_cfg)
        except Exception as e:
            log(enrich_log, "WARN", f"GLOSSARY_SKIP {src_path.name}: {e}")

        # 6. Move source to processed
        dest = paths["processed"] / src_path.name
        shutil.move(str(src_path), str(dest))
        log(ingest_log, "INFO", f"DONE {src_path.name} → {out_path.name}")

        # 7. Append to CHANGELOG.md
        _append_changelog(
            changelog=paths["logs"].parent / "CHANGELOG.md",
            pdf_name=src_path.name,
            out_path=out_path,
            docs_root=paths["docs"],
            frontmatter=frontmatter,
        )

        # 8. Register page in mkdocs.yml nav
        page_title = frontmatter.get("title", out_path.stem.replace("-", " ").title())
        _update_nav(
            mkdocs_yml=paths["logs"].parent / "mkdocs.yml",
            out_path=out_path,
            docs_root=paths["docs"],
            title=page_title,
            frontmatter=frontmatter,
        )
        if (((kb_config.get("ingest") or {}).get("year_summaries"))
                and frontmatter.get("content_type", "report") == "report"):
            year = str(frontmatter.get("source_year", datetime.date.today().year))
            upsert_year_summary(paths["docs"], year, out_path, page_title,
                                frontmatter.get("summary", ""))
        if ((kb_config.get("ingest") or {}).get("domain_synthesis")) and frontmatter.get("domain"):
            # Verbatim KBs: refresh the synthesis on each domain page this report is tagged with.
            import domain_synthesis
            try:
                domain_synthesis.regenerate(
                    paths["logs"].parent, framework_path, kb_config,
                    [str(d) for d in frontmatter["domain"]],
                    log=lambda m: log(enrich_log, "INFO", m))
            except Exception as e:
                log(enrich_log, "WARN", f"DOMAIN_SYNTHESIS_SKIP {src_path.name}: {e}")

        return out_path

    except NeedsOCRError as e:
        paths["needs_ocr"].mkdir(parents=True, exist_ok=True)
        shutil.move(str(src_path), str(paths["needs_ocr"] / src_path.name))
        log(ingest_log, "WARN", f"NEEDS_OCR {src_path.name}: {e}")
        raise
    except Exception as e:
        shutil.move(str(src_path), str(paths["failed"] / src_path.name))
        log(ingest_log, "ERROR", f"FAILED {src_path.name}: {e}")
        raise

# ── Entry point ────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--kb", required=True, help="Path to KB root folder")
    parser.add_argument("--file", help="Process a single source file (.pdf, .docx, .md or .html)")
    parser.add_argument("--source-url", help="Web address the --file came from "
                        "(kept as source_url in the page's frontmatter)")
    args = parser.parse_args()
    if args.source_url and not args.file:
        parser.error("--source-url needs --file")

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    kb_root      = Path(args.kb).resolve()
    load_dotenv(kb_root / ".env")
    paths        = resolve_paths(kb_root)
    usage.configure(paths["logs"])
    config_file  = paths["config"]
    kb_config    = yaml.safe_load(config_file.read_text()) if config_file.exists() else {}
    fw_raw = kb_config.get("framework_path", "framework")
    framework_path = (kb_root / fw_raw).resolve()

    sources = discover_sources(paths["inbox"], args.file)
    if not sources:
        print("No .pdf, .docx, .md or .html sources found in inbox.")
        return

    ingested = []
    for source in sources:
        try:
            out = ingest_source(source, paths, framework_path, kb_config, args.source_url)
            ingested.append(out)
        except Exception:
            continue

    if ingested:
        # Regenerate derived layers: cross-reference matrix + cross-domain synthesis + SDG summary (Layer 3)
        query_script = framework_path / "pipeline" / "query.py"
        if query_script.exists():
            subprocess.run([sys.executable, str(query_script), "--kb", str(kb_root),
                            "--cross-ref", "--synthesis", "--catalog", "--sdg-summary"])
        # Build and commit locally (no auto-push — the merged/synthesised diffs get reviewed)
        rebuild_script = framework_path / "pipeline" / "rebuild.py"
        if rebuild_script.exists():
            subprocess.run([sys.executable, str(rebuild_script), "--kb", str(kb_root)])
        try:
            from lint import run_deterministic
            run_deterministic(kb_root, kb_config or {})
        except Exception as exc:
            print(f"lint: skipped ({exc})")
        # Mirror the new docs/ pages into the VS solution (no-op without a .sln).
        # Left uncommitted (rebuild stages only docs/ + logs/) for the same review gate.
        try:
            from sln_sync import sync_solution
            if sync_solution(kb_root):
                print("solution synced")
        except Exception as exc:
            print(f"sln sync: skipped ({exc})")

if __name__ == "__main__":
    main()
