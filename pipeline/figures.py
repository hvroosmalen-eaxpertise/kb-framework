"""
Figures: keep the pictures and diagrams of an ingested PDF (EurSuRA-kb #36).

docling detects pictures while converting a PDF, but the plain Markdown export
replaces each one with an ``<!-- image -->`` placeholder and the image is lost.
This module saves every meaningful figure as a PNG under
``docs/assets/figures/<slug>/`` (committed, so the CI-built site publishes it)
and renders a deterministic "Figures" section for the page.

The section is appended by code, never written by an LLM, and is wrapped in
marker comments so that:

- re-ingesting or backfilling the same source replaces its section in place
  (idempotent), and
- a domain merge can lift the sections out before the LLM rewrites the page
  body and put them back afterwards, so a merge never drops earlier figures.

Config (``config/kb.yaml``), all optional::

    figures:
      enabled: true        # default true
      scale: 2.0           # render resolution (1.0 = 72 dpi)
      min_px: 120          # skip pictures smaller than this (logos, icons)
      max_per_source: 60   # safety cap per PDF
      describe:            # optional: local vision model writes a description
        model: qwen2.5vl:7b
        host: http://localhost:11434
        timeout: 300
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DEFAULTS = {
    "enabled": True,
    "scale": 2.0,
    "min_px": 120,
    "max_per_source": 60,
    "full_page": 0.8,    # a captionless picture covering this share of its page is decoration
    "describe": None,
}

DESCRIBE_PROMPT = (
    "Describe this figure from a sustainability-reporting document in 2-4 "
    "sentences. Say what kind of figure it is (diagram, chart, table, flow, "
    "photo) and state the information it conveys, including any labels, "
    "categories or numbers that matter. Do not speculate beyond what is shown."
)

_BEGIN = "<!-- figures:begin {slug} -->"
_END = "<!-- figures:end {slug} -->"
_SECTION_RE = re.compile(
    r"\n*<!-- figures:begin (?P<slug>[^ ]+) -->.*?<!-- figures:end (?P=slug) -->\n*",
    re.DOTALL,
)


@dataclass
class Figure:
    number: int
    path: Path | str    # absolute path of the written image, or its web address (str)
    caption: str
    page: int | None
    description: str


# ── Config ────────────────────────────────────────────────────────────────────

def resolve_figures(kb_config: dict) -> dict:
    """Merge a KB's ``figures:`` block over the defaults."""
    cfg = (kb_config or {}).get("figures") or {}
    return {**DEFAULTS, **cfg}


def figure_slug(source_name: str) -> str:
    """A URL-safe folder name for a source's figures."""
    slug = re.sub(r"[^a-z0-9._-]+", "-", source_name.lower()).strip("-.")
    return slug or "source"


def _describe_key(describe) -> tuple | None:
    if not describe:
        return None
    return (describe.get("model"), describe.get("host", "http://localhost:11434"),
            int(describe.get("timeout", 300)))


# ── docling conversion (shared with ingest.extract_markdown) ─────────────────

@lru_cache(maxsize=2)
def convert_pdf(pdf_path: str, scale: float = 2.0, describe: tuple | None = None):
    """Convert a PDF once with picture images kept; cached so the text and the
    figures of one source come from a single (slow) docling run.

    Raises ImportError when docling is not installed, so callers can fall back.
    """
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    opts = PdfPipelineOptions()
    opts.generate_picture_images = True
    opts.images_scale = scale
    if describe:
        from docling.datamodel.pipeline_options import PictureDescriptionApiOptions
        model, host, timeout = describe
        opts.enable_remote_services = True   # local Ollama only; host comes from kb.yaml
        opts.do_picture_description = True
        opts.picture_description_options = PictureDescriptionApiOptions(
            url=f"{host.rstrip('/')}/v1/chat/completions",
            params={"model": model},
            prompt=DESCRIBE_PROMPT,
            timeout=timeout,
        )
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    doc = converter.convert(pdf_path).document
    # Text outside a figure's clip area (icon legends, numbering) is invisible
    # in a viewer but docling extracts it; drop it before anyone reads `doc`.
    import pdf_clean
    pdf_clean.drop_hidden_text(doc, pdf_path)
    pdf_clean.normalize_list_markers(doc)   # no doubled bullet glyphs
    return doc


_LIBREOFFICE_DEFAULTS = (
    r"C:\Program Files\LibreOffice\program\soffice.exe",
    r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    "/Applications/LibreOffice.app/Contents/MacOS/soffice",
)


def find_libreoffice() -> str | None:
    """Path of LibreOffice's soffice, or None. Looks at DOCLING_LIBREOFFICE_CMD,
    then PATH, then the default install folders (a Windows install is usually
    not on PATH)."""
    import shutil
    cmd = os.environ.get("DOCLING_LIBREOFFICE_CMD")
    if cmd and Path(cmd).is_file():
        return cmd
    found = shutil.which("soffice") or shutil.which("libreoffice")
    if found:
        return found
    return next((c for c in _LIBREOFFICE_DEFAULTS if Path(c).is_file()), None)


@lru_cache(maxsize=2)
def convert_docx(docx_path: str):
    """Convert a Word document once with docling (its images come along);
    cached so text and images of one source come from a single run. A
    LibreOffice found outside PATH is handed to docling, so Word charts and
    SmartArt can be rendered too."""
    soffice = find_libreoffice()
    if soffice and not os.environ.get("DOCLING_LIBREOFFICE_CMD"):
        os.environ["DOCLING_LIBREOFFICE_CMD"] = soffice
    from docling.document_converter import DocumentConverter
    return DocumentConverter().convert(docx_path).document


def convert_for_kb(pdf_path: Path, fig_cfg: dict):
    return convert_pdf(str(pdf_path), float(fig_cfg.get("scale", 2.0)),
                       _describe_key(fig_cfg.get("describe")))


# ── Extraction ────────────────────────────────────────────────────────────────

def _picture_description(pic) -> str:
    """Description text from either docling metadata API (new ``meta`` or
    legacy ``annotations``)."""
    meta = getattr(pic, "meta", None)
    desc = getattr(meta, "description", None) if meta is not None else None
    text = getattr(desc, "text", None)
    if text:
        return text.strip()
    for ann in getattr(pic, "annotations", None) or []:
        if getattr(ann, "kind", "") == "description" and getattr(ann, "text", ""):
            return ann.text.strip()
    return ""


def _page_share(pic, doc) -> tuple[float, int | None]:
    """Share of its page's area that a picture covers, and the page number."""
    if not getattr(pic, "prov", None):
        return 0.0, None
    prov = pic.prov[0]
    page = (getattr(doc, "pages", None) or {}).get(prov.page_no)
    if page is None or not page.size.width or not page.size.height:
        return 0.0, prov.page_no
    b = prov.bbox
    area = max(b.r - b.l, 0) * max(b.t - b.b, 0)
    return min(area / (page.size.width * page.size.height), 1.0), prov.page_no


def is_decorative(caption: str, frac: float, page_no, first_page, last_page,
                  full_page: float = 0.8) -> bool:
    """True for artwork that is not a figure of the document.

    A picture with no caption is decoration when it covers most of its page
    (section-opener photos) or sits on the first or last page (cover and
    back-cover artwork). A captioned picture is always kept.
    """
    if caption:
        return False
    if frac >= full_page:
        return True
    return page_no is not None and page_no in (first_page, last_page)


def extract_figures(doc, out_dir: Path, fig_cfg: dict) -> list[Figure]:
    """Write each meaningful picture of a docling document to ``out_dir`` as
    ``fig-NN.png`` and return them in reading order.

    Existing ``fig-*.png`` files in ``out_dir`` are removed first so a re-run
    never leaves stale numbering behind.
    """
    min_px = int(fig_cfg.get("min_px", 120))
    cap = int(fig_cfg.get("max_per_source", 60))
    scale = float(fig_cfg.get("scale", 2.0)) or 1.0

    full_page = float(fig_cfg.get("full_page", 0.8))
    page_nos = sorted((getattr(doc, "pages", None) or {}).keys())
    first_page, last_page = (page_nos[0], page_nos[-1]) if page_nos else (None, None)

    kept = []
    for pic in getattr(doc, "pictures", []) or []:
        img = pic.get_image(doc)
        if img is None:
            continue
        # min_px is in PDF points (scale 1.0), independent of render scale.
        if img.width < min_px * scale or img.height < min_px * scale:
            continue
        caption = " ".join((pic.caption_text(doc) or "").split())
        frac, page_no = _page_share(pic, doc)
        if is_decorative(caption, frac, page_no, first_page, last_page, full_page):
            continue
        kept.append((pic, img))
        if len(kept) >= cap:
            break

    if out_dir.exists():
        for old in out_dir.glob("fig-*.png"):
            old.unlink()
    if not kept:
        return []
    out_dir.mkdir(parents=True, exist_ok=True)

    figures = []
    for n, (pic, img) in enumerate(kept, start=1):
        path = out_dir / f"fig-{n:02d}.png"
        img.save(path, format="PNG", optimize=True)
        page = pic.prov[0].page_no if getattr(pic, "prov", None) else None
        figures.append(Figure(
            number=n,
            path=path,
            caption=" ".join((pic.caption_text(doc) or "").split()),
            page=page,
            description=" ".join(_picture_description(pic).split()),
        ))
    return figures


# ── Rendering & page splicing ─────────────────────────────────────────────────

def _alt(text: str) -> str:
    return " ".join(re.sub(r"[\[\]]+", " ", text).split())


def render_section(figures: list[Figure], page_path: Path, slug: str,
                   heading: str = "Figures") -> str:
    """Markdown for a page's figures, with image links relative to ``page_path``."""
    if not figures:
        return ""
    lines = [_BEGIN.format(slug=slug), "", f"## {heading}", ""]
    for f in figures:
        rel = (f.path if isinstance(f.path, str)
               else os.path.relpath(f.path, page_path.parent).replace("\\", "/"))
        label = f"Figure {f.number}"
        where = f" (p. {f.page})" if f.page else ""
        alt = _alt(f.caption) or f"{label} from {slug}"
        lines.append(f"![{alt}]({rel})")
        lines.append("")
        if re.match(r"(?i)(fig\.?|figure)\b", f.caption):
            # The PDF's own caption already numbers it ("Figure 1.2 ..."); don't
            # prefix our sequence number as well.
            lines.append(f"*{f.caption}{where}*")
        else:
            lines.append(f"*{label}{where}{': ' + f.caption if f.caption else ''}*")
        lines.append("")
        if f.description:
            lines.append(f"> {f.description}")
            lines.append("")
    lines.append(_END.format(slug=slug))
    return "\n".join(lines) + "\n"


def split_sections(body: str) -> tuple[str, dict[str, str]]:
    """Lift every marked figures section out of a page body.

    Returns ``(body_without_sections, {slug: section_text})``.
    """
    sections = {}
    for m in _SECTION_RE.finditer(body):
        sections[m.group("slug")] = m.group(0).strip("\n") + "\n"
    return _SECTION_RE.sub("\n\n", body).rstrip() + "\n", sections


def upsert_section(body: str, slug: str, section: str) -> str:
    """Replace this source's figures section in ``body``, or append it.

    An empty ``section`` removes the source's existing section.
    """
    stripped, sections = split_sections(body)
    if section:
        sections[slug] = section
    else:
        sections.pop(slug, None)
    return join_sections(stripped, sections)


def join_sections(body: str, sections: dict[str, str]) -> str:
    out = body.rstrip() + "\n"
    for text in sections.values():
        out += "\n" + text.rstrip("\n") + "\n"
    return out


# ── Inline images (verbatim sources) ─────────────────────────────────────────

IMAGE_PLACEHOLDER = "<!-- image -->"


def inline_images(markdown: str, doc, out_dir: Path, page_path: Path,
                  fig_cfg: dict) -> str:
    """Put a verbatim source's pictures back where they stood.

    docling's Markdown export marks every picture with ``<!-- image -->`` in
    reading order. Each picture with an image is saved as
    ``out_dir/fig-NN.png`` and its placeholder becomes an image link (relative
    to ``page_path``) with the caption in italics below it. Only tiny pictures
    (``min_px``, icons) are dropped; the document is otherwise copied 1:1.
    Placeholders without a usable picture are removed.
    """
    min_px = int(fig_cfg.get("min_px", 120))
    scale = float(fig_cfg.get("scale", 2.0)) or 1.0
    if out_dir.exists():
        for old in out_dir.glob("fig-*.png"):
            old.unlink()

    blocks = []
    n = 0
    for pic in getattr(doc, "pictures", []) or []:
        img = pic.get_image(doc)
        # PDF images are rendered at `scale`; Word images come at their own size.
        factor = scale if getattr(doc, "pages", None) else 1.0
        if img is None or img.width < min_px * factor or img.height < min_px * factor:
            blocks.append("")
            continue
        n += 1
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"fig-{n:02d}.png"
        img.save(path, format="PNG")
        rel = os.path.relpath(path, page_path.parent).replace("\\", "/")
        caption = " ".join((pic.caption_text(doc) or "").split())
        block = f"![{_alt(caption) or f'Figure {n}'}]({rel})"
        blocks.append(block + (f"\n\n*{caption}*" if caption else ""))

    parts = markdown.split(IMAGE_PLACEHOLDER)
    out = [parts[0]]
    for i, rest in enumerate(parts[1:]):
        out.append(blocks[i] if i < len(blocks) else "")
        out.append(rest)
    return re.sub(r"\n{3,}", "\n\n", "".join(out))
