"""Pages that ship their content as embedded JSON (the live course schedule).

The schedule page draws its table with JavaScript from a
<script type="application/json" id="schedule-data"> block. We never run
JavaScript, so that block must be turned into text (and its links into
crawl candidates) instead of being stripped with the other scripts.
"""

import json

from app.core.ingestion.crawler import extract_links
from app.core.ingestion.extract import html_to_text

BASE_URL = "https://aicoding.cs.wisc.edu/fa26/schedule.html"

DATA = {
    "weeks": [
        {
            "week": 3,
            "sec003": {
                "Tue": [
                    {
                        "kind": "lecture",
                        "date": "Sep 15",
                        "title": "Lecture 4 &mdash; The Elephant-Goldfish Model",
                        "body": '<b>Read</b>: <a href="https://example.com/elephants">'
                        "Elephants and Goldfish</a><br>",
                    }
                ],
                "Fri": [{"kind": "fixed", "date": "Sep 18", "title": "P1 due"}],
            },
        }
    ]
}


def _page(data_block: str) -> str:
    return f"""<html><body>
    <nav><a href="syllabus.html">Syllabus</a></nav>
    <p>This schedule needs JavaScript enabled to display.</p>
    {data_block}
    <script>console.log("never text")</script>
    </body></html>"""


PAGE = _page(
    f'<script id="schedule-data" type="application/json">{json.dumps(DATA)}</script>'
)


def test_embedded_json_becomes_readable_text():
    text = html_to_text(PAGE)
    # a dated entry keeps its date and title together on one line
    assert "date: Sep 15 · title: Lecture 4 — The Elephant-Goldfish Model" in text
    assert "date: Sep 18 · title: P1 due" in text
    # HTML inside a value is rendered as text, not left as markup
    assert "Elephants and Goldfish" in text and "<a href" not in text
    # ordinary scripts are still stripped
    assert "never text" not in text


def test_links_inside_embedded_json_are_crawl_candidates():
    (link,) = [c for c in extract_links(PAGE, BASE_URL) if "example.com" in c.url]
    assert link.label == "Read"
    assert link.text == "Elephants and Goldfish"


def test_invalid_json_block_is_stripped_like_any_script():
    page = _page('<script type="application/json">{not json</script>')
    text = html_to_text(page)
    assert "not json" not in text
    assert "This schedule needs JavaScript enabled" in text


def test_pages_without_embedded_data_are_unchanged():
    page = "<html><body><h1>Syllabus</h1><script>x=1</script></body></html>"
    assert html_to_text(page) == "Syllabus"
