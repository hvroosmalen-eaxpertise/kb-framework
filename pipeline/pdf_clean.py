"""
Drop text that is in a PDF's text layer but not visible on the page.

Designed PDFs often embed artwork (e.g. Illustrator figures) whose pasteboard
still carries text outside the artwork's clip area: icon legends, numbering,
designer notes. A viewer never shows it, but docling's parser does not apply
clipping and extracts it, so it lands in the Markdown as loose numbers and
labels ("1 2 3 ... 1. wheat 2. tree ...") or glued onto a real caption.

PyMuPDF can tell the two apart: text extracted *with* clipping
(``TEXT_CLIP``/``TEXT_MEDIABOX_CLIP``) is what a reader sees; the extra spans
returned *without* clipping are hidden. Docling text items that sit on hidden
spans are deleted; hidden labels glued onto an otherwise visible item are cut
out of its text.
"""

from __future__ import annotations

import re

_COVER_HIDDEN = 0.6    # item area that must lie on hidden spans to drop it
_COVER_VISIBLE = 0.2   # ...while overlapping visible spans no more than this


def _spans(page, flags):
    out = []
    for block in page.get_text("dict", flags=flags)["blocks"]:
        for line in block.get("lines", []):
            for s in line["spans"]:
                if s["text"].strip():
                    out.append((s["text"].strip(), tuple(round(v, 1) for v in s["bbox"])))
    return out


def hidden_spans(page):
    """``(hidden, visible)`` span lists for one PyMuPDF page."""
    import fitz
    visible_flags = fitz.TEXTFLAGS_DICT        # default: clip to page and clip paths
    all_flags = visible_flags & ~fitz.TEXT_CLIP & ~getattr(fitz, "TEXT_CLIP_RECT", 0) \
        & ~getattr(fitz, "TEXT_MEDIABOX_CLIP", 0)
    visible = _spans(page, visible_flags)
    seen = set(visible)
    hidden = [s for s in _spans(page, all_flags) if s not in seen]
    return hidden, visible


def _overlap(box, rects):
    l, t, r, b = box
    area = max((r - l) * (b - t), 1e-6)
    covered = 0.0
    for (rl, rt, rr, rb) in rects:
        w = min(r, rr) - max(l, rl)
        h = min(b, rb) - max(t, rt)
        if w > 0 and h > 0:
            covered += w * h
    return min(covered / area, 1.0)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _cut_hidden(text: str, hidden, vis_text: str) -> str:
    vis_tokens = set(vis_text.split())
    new = text
    for t in sorted({t for t, _ in hidden}, key=len, reverse=True):
        if len(t) < 3 or _norm(t) in vis_text:
            continue
        new = re.sub(r"(?<!\w)" + re.escape(t) + r"(?!\w)", " ", new)
    # Hidden icon numbers ("1 4 5 6", "16 17") left at the start or end of the
    # item: strip number tokens that never appear as a visible token.
    hidden_nums = {tok for t, _ in hidden for tok in t.split() if tok.isdigit()}
    strip = hidden_nums - vis_tokens
    toks = new.split()
    while toks and toks[-1] in strip:
        toks.pop()
    while toks and toks[0] in strip:
        toks.pop(0)
    out = " ".join(toks)
    return text if out == " ".join(text.split()) else out


def drop_hidden_text(doc, pdf_path) -> int:
    """Remove hidden-layer text from a docling document in place.

    Returns the number of items deleted or trimmed. A no-op (returns 0) when
    PyMuPDF is unavailable or the PDF cannot be opened.
    """
    try:
        import fitz
        pdf = fitz.open(str(pdf_path))
    except Exception:
        return 0

    per_page = {}
    to_delete, changed = [], 0
    for item, _ in doc.iterate_items():
        text = getattr(item, "text", None)
        if not text or not getattr(item, "prov", None):
            continue
        prov = item.prov[0]
        if prov.page_no not in per_page:
            if not 1 <= prov.page_no <= pdf.page_count:
                continue
            hidden, visible = hidden_spans(pdf[prov.page_no - 1])
            vis_text = _norm(" ".join(t for t, _ in visible))
            per_page[prov.page_no] = (hidden, visible, vis_text)
        hidden, visible, vis_text = per_page[prov.page_no]
        if not hidden:
            continue

        height = doc.pages[prov.page_no].size.height
        bb = prov.bbox.to_top_left_origin(height)
        box = (bb.l, bb.t, bb.r, bb.b)
        if (_overlap(box, [r for _, r in hidden]) >= _COVER_HIDDEN
                and _overlap(box, [r for _, r in visible]) <= _COVER_VISIBLE):
            to_delete.append(item)
            continue

        # Visible item with hidden labels glued on: cut out hidden span texts
        # that never occur in the visible text of the page. Longest first, so
        # "17. factory" goes before "7. factory" can leave a stray "1".
        new = _cut_hidden(text, hidden, vis_text)
        if new != text:
            item.text = re.sub(r"\s{2,}", " ", new).strip()
            if hasattr(item, "orig"):
                item.orig = item.text
            changed += 1

    if to_delete:
        doc.delete_items(node_items=to_delete)
    return len(to_delete) + changed


# Bullet glyphs PDFs use for list markers, incl. the replacement char and the
# Private Use Area that symbol fonts (Wingdings, icon fonts) decode to.
_BULLET_RE = re.compile(r"^[\s\u2022\u00b7\u2219\u25aa\u25ab\u25cf\u25cb\u25e6\u2023\u2043"
                        r"\u25a0\u25a1\u27a2\u2013\u2014\ufffd\ue000-\uf8ff-]+(?=\S)")


def normalize_list_markers(doc) -> int:
    """docling keeps a list item's bullet glyph both as the item's ``marker``
    and at the start of its text, so exports show it twice ("- · item" in
    Markdown, "· · item" in HTML). Strip the glyph from the text and make the
    marker a plain bullet. Numbered items ("1.", "a)") are left alone.
    Returns the number of items changed."""
    from docling_core.types.doc import ListItem

    changed = 0
    for item, _ in doc.iterate_items():
        if not isinstance(item, ListItem) or getattr(item, "enumerated", False):
            continue
        new = _BULLET_RE.sub("", item.text, count=1)
        if new != item.text or item.marker != "\u2022":
            item.text = new
            if hasattr(item, "orig"):
                item.orig = new
            item.marker = "•"
            changed += 1
    return changed
