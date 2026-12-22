"""
Web pages (``.html``) as ingest sources.

``extract`` takes the article out of a saved page as Markdown (menus, cookie
banners and footers left out) with trafilatura. ``localise_images`` downloads
the pictures the article shows, so the wiki page keeps them when the site
changes.
"""

import os
import re
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

USER_AGENT = "Mozilla/5.0 (compatible; kb-framework)"
MIN_CHARS = 200              # less text than this is not an article
MAX_IMAGE_BYTES = 20 * 1024 * 1024

_CODE = re.compile(r"(^```.*?^```[ \t]*$|`[^`\n]+`)", re.M | re.S)
_IMAGE = re.compile(r"!\[([^\]]*)\]\((https?://[^)\s]+)\)")
_BAD_LINK = re.compile(r"(?<!!)\[([^\]]*)\]\(\s*(?:javascript|data|vbscript):[^)]*\)", re.I)


def is_web_url(url) -> bool:
    try:
        parts = urlsplit(str(url or ""))
        return parts.scheme in ("http", "https") and bool(parts.hostname)
    except ValueError:
        return False


def _neutralise(markdown: str) -> str:
    """Page text that looks like HTML or a [[wikilink]] is shown, not
    interpreted: MkDocs passes raw HTML through, so ``<script>`` quoted in an
    article would otherwise run in the wiki. Code is left alone (it is escaped
    when rendered)."""
    parts = _CODE.split(markdown)
    for i in range(0, len(parts), 2):
        text = _BAD_LINK.sub(r"\1", parts[i])
        text = re.sub(r"<(?=[A-Za-z/!?])", "&lt;", text)
        parts[i] = text.replace("[[", "&#91;[")
    return "".join(parts)


def extract(html: bytes, url: str | None = None) -> tuple[str, dict]:
    """``(markdown, meta)`` of the article in a web page; meta may hold
    ``title``, ``source_year`` and ``source_url``."""
    try:
        import trafilatura
    except ImportError as e:
        raise RuntimeError("Web pages need trafilatura: pip install trafilatura") from e
    found = trafilatura.extract_metadata(html, default_url=url)
    base = url or (found.url if found else None)
    text = trafilatura.extract(
        html, url=base, output_format="markdown", include_images=True, include_links=True,
        include_tables=True, include_formatting=True, include_comments=False,
        favor_recall=True) or ""
    if len(_IMAGE.sub("", text).strip()) < MIN_CHARS:
        raise RuntimeError("no article text found on this page (it may need a login or "
                           "JavaScript); save it as PDF and upload that instead")
    meta = {}
    if found and found.title:
        meta["title"] = found.title.strip()
    if found and re.match(r"\d{4}", found.date or ""):
        meta["source_year"] = int(found.date[:4])
    if is_web_url(base):
        meta["source_url"] = base
    text = _neutralise(text).strip() + "\n"
    if not re.search(r"(?m)^# ", _CODE.sub("", text)) and meta.get("title"):
        text = f"# {_neutralise(meta['title'])}\n\n{text}"
    return text, meta


def _image_suffix(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def fetch_image(url: str, timeout: int = 30) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(MAX_IMAGE_BYTES + 1)
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("image too large")
    return data


def localise_images(markdown: str, out_dir: Path, page_path: Path, cap: int = 60,
                    fetch=fetch_image) -> tuple[str, int, int]:
    """Save the article's pictures as ``out_dir/fig-NN.*`` and point the page
    at them. A picture that cannot be fetched (or is not PNG, JPEG, GIF or
    WebP) keeps its web address. Returns ``(markdown, saved, left_remote)``."""
    if out_dir.exists():
        for old in out_dir.glob("fig-*.*"):
            old.unlink()
    local: dict[str, str | None] = {}

    def save(url: str) -> str | None:
        n = sum(1 for v in local.values() if v) + 1
        if n > cap:
            return None
        try:
            data = fetch(url)
        except (OSError, ValueError):
            return None
        suffix = _image_suffix(data)
        if not suffix:
            return None
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"fig-{n:02d}{suffix}"
        path.write_bytes(data)
        return os.path.relpath(path, page_path.parent).replace("\\", "/")

    def replace(m: re.Match) -> str:
        url = m.group(2)
        if url not in local:
            local[url] = save(url)
        return f"![{m.group(1)}]({local[url] or url})"

    parts = _CODE.split(markdown)
    for i in range(0, len(parts), 2):
        parts[i] = _IMAGE.sub(replace, parts[i])
    saved = sum(1 for v in local.values() if v)
    return "".join(parts), saved, len(local) - saved
