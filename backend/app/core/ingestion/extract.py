"""Content extraction: turn a file path or URL into plain text."""

import hashlib
import html as html_lib
import json
from pathlib import Path

import httpx
from bs4 import BeautifulSoup

# Text sent to the classifier / stored for agents is capped so one giant
# PDF can't blow up prompt sizes. Agents see the same capped text.
MAX_CONTENT_CHARS = 60_000

TEXT_SUFFIXES = {".md", ".txt", ".markdown", ".rst", ".csv", ".json", ".yaml", ".yml"}


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def extract_file(path: str) -> str:
    p = Path(path)
    if p.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(p))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    elif p.suffix.lower() in TEXT_SUFFIXES or p.suffix == "":
        text = p.read_text(errors="replace")
    else:
        raise ValueError(f"unsupported file type: {p.suffix!r} ({path})")
    return text[:MAX_CONTENT_CHARS]


def fetch_url(url: str) -> str:
    """Fetch a web page and return its raw HTML."""
    response = httpx.get(url, follow_redirects=True, timeout=30.0)
    response.raise_for_status()
    return response.text


_JSON_SCRIPT_TYPES = {"application/json", "application/ld+json"}


def _json_to_html(value) -> str:
    """Render embedded page data as plain HTML, keeping its text and links.

    Scalars of one object share a line ("date: Sep 01 · title: Lecture 5"),
    so a dated entry stays together; string values that are themselves
    HTML (a cell body with <a href> links) are kept as HTML.
    """
    if isinstance(value, dict):
        scalars, blocks = [], []
        for key, item in value.items():
            if isinstance(item, (dict, list)):
                blocks.append(_json_to_html(item))
            elif isinstance(item, str) and "<" in item and ">" in item:
                blocks.append(f"<div>{item}</div>")
            elif item not in (None, ""):
                scalars.append(f"{_plain(key)}: {_plain(item)}")
        line = f"<p>{' · '.join(scalars)}</p>" if scalars else ""
        return f"<div>{line}{''.join(blocks)}</div>"
    if isinstance(value, list):
        return "".join(_json_to_html(item) for item in value)
    if isinstance(value, str) and "<" in value and ">" in value:
        return f"<div>{value}</div>"
    return f"<p>{_plain(value)}</p>"


def _plain(value) -> str:
    # unescape first: titles like "Lecture 4 &mdash; ..." are already entities
    return html_lib.escape(html_lib.unescape(str(value)))


def expand_embedded_data(html: str) -> str:
    """Replace <script type="application/json"> data blocks with readable HTML.

    Some pages (the course schedule among them) ship their content as JSON
    inside the page and draw it with JavaScript, which we never run. Without
    this, stripping <script> tags would drop the whole schedule and leave
    only "this page needs JavaScript". Blocks that aren't valid JSON are
    left alone (and stripped as before).
    """
    soup = BeautifulSoup(html, "html.parser")
    found = False
    for script in soup.find_all("script"):
        if (script.get("type") or "").lower().strip() not in _JSON_SCRIPT_TYPES:
            continue
        try:
            data = json.loads(script.string or "")
        except ValueError:
            continue
        script.replace_with(BeautifulSoup(_json_to_html(data), "html.parser"))
        found = True
    return str(soup) if found else html


def html_to_text(html: str) -> str:
    """Strip HTML to readable text (links keep their anchor text)."""
    soup = BeautifulSoup(expand_embedded_data(html), "html.parser")
    for element in soup(["script", "style", "nav"]):
        element.decompose()
    text = soup.get_text(separator="\n")
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)[:MAX_CONTENT_CHARS]
