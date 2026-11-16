"""Quiz Agent (T6, spec §9.1).

An on-demand quiz generator driven by one free-text request, e.g.
"Quiz me on all content in unit 1 with 20 multiple choice questions".

Pipeline:

1. Parse + resolve: one LLM call turns the free text into
   {scope, count, format} and translates the scope into concrete filters
   (lecture range, date range, topics). It sees the upstream outputs (the
   Deadline agent's timeline and Concept Coverage's topics) so a named
   scope like "unit 1" or "everything before the midterm" can be mapped to
   lectures or dates. Anything adjusted (a count over the cap, an
   unsupported format) is recorded, never silently changed.
2. Select material in code: the personal-notes / slides / reading items
   whose CURRENT lecture/date metadata falls in range (metadata is
   user-editable; the harness resolves resources fresh every run and its
   cache key includes item metadata). Nothing outside the requested scope
   is ever used (see select_materials).
3. Generate `count` questions, each citing a verbatim excerpt. If the
   in-scope material is longer than the prompt budget, every item gets a
   share; items cut short or left out are recorded.
4. Check each question: structural checks in code (valid citation, excerpt
   really present in the text the model was shown, well-formed choices, no
   duplicates), then one pass of the shipped grounding verifier. Failed
   questions are regenerated, at most MAX_REGEN_ROUNDS extra rounds.
5. Return only the questions that passed. Never pad to the requested count.

Each kept question is judged twice: once here (so a failure can trigger
regeneration, which the harness's drop-and-disclose pass cannot do) and
once by the harness (the contract: nothing unverified reaches the UI). That
costs one extra verification call per kept question, on purpose.

Disclosure goes through `ctx.notes`, which the harness stores in the run's
`verification_summary["agent_notes"]`, outside every output item. So the
request, scope and counts are never part of what the verifier judges, and
the page can say "17 of 20 requested questions could be verified" from
`agent_notes["requested"]` and the verified items. `notes["empty_message"]`
("No quiz: ...") becomes `verification_summary["notice"]` whenever no
question survives, whether nothing was in scope, nothing passed the in-agent
check, or the harness dropped every question.

Every piece of student-controlled text (the request, resource titles and
content, upstream output, and the parsed scope derived from the request)
enters a prompt only inside wrap_untrusted markers.

Request payload: {"text": "<the student's free text>"}.
"""

import hashlib
import random
import re
from datetime import date, datetime

from pydantic import BaseModel, Field

from app.core.manifest import AgentContext, AgentManifest, ResourceItemView
from app.core.untrusted import UNTRUSTED_NOTICE, wrap_untrusted
from app.core.verifier import VerificationPolicy, verify_item

MANIFEST = AgentManifest(
    agent_id="quiz_agent",
    display_name="Quiz",
    description=(
        "Generates a quiz from a free-text request (scope, number of "
        "questions, format), drawn from the student's notes, slides and "
        "readings, with every question citing its source."
    ),
    required_resource_tags=["personal-notes", "slides", "reading"],
    optional_upstream_agents=["deadline_agent", "concept_coverage_agent"],
    output_archetype="qa_item",
    trigger="on_demand",
    cacheable=True,
    dashboard_widget=False,
)

DEFAULT_COUNT = 10
MAX_COUNT = 30
MAX_REGEN_ROUNDS = 2
MC_CHOICES = 4
TF_CHOICES = ["True", "False"]
ITEM_CHARS = 6_000  # per resource item, in the generation prompt
TOTAL_CHARS = 60_000  # all materials together
MIN_ITEM_CHARS = 1_500  # smallest useful share when the budget is split

SHORTFALL_PREFIX = "No quiz:"


class _ScopeFilter(BaseModel):
    lecture_from: int | None = None
    lecture_to: int | None = None
    date_from: str | None = None  # ISO YYYY-MM-DD
    date_to: str | None = None
    topics: list[str] = Field(default_factory=list)


class _ParsedRequest(BaseModel):
    scope: str  # the scope as the student phrased it, e.g. "unit 1"
    count: int | None = None
    format: str = "multiple_choice"  # multiple_choice | true_false
    filter: _ScopeFilter = Field(default_factory=_ScopeFilter)
    how_resolved: str = ""  # one sentence: how the scope became the filter


class _SourceRef(BaseModel):
    resource_item_id: int
    excerpt: str


class _Question(BaseModel):
    question: str
    choices: list[str]
    correct_index: int
    topic: str
    source_refs: list[_SourceRef]


class _Questions(BaseModel):
    questions: list[_Question]


_PARSE_PROMPT = """{notice}

A student typed a quiz request. Extract:
- scope: what to be quizzed on, as the student phrased it ("unit 1",
  "lecture 5", "recursion", "everything so far"). Use "all" if unstated.
- count: number of questions requested, or null if unstated.
- format: "multiple_choice" or "true_false" ("T/F", "true or false" mean
  true_false). If the student asks for another format, copy it as written.
  Unstated means multiple_choice.
- filter: turn the scope into concrete filters over the course materials.
  * lecture_from / lecture_to: an inclusive lecture-number range.
  * date_from / date_to: an inclusive ISO date range (YYYY-MM-DD).
  * topics: specific topic names, if the scope names topics.
  Use the course timeline and topic list below to map named scopes. For
  example, if the timeline says the Unit 1 exam is on 2026-10-01, "unit 1"
  means date_to 2026-10-01. Leave every filter null/empty for "all".
  Never guess a range the materials don't support; prefer leaving it empty.
- how_resolved: one sentence on how you mapped the scope.

STUDENT REQUEST:
{request}

COURSE TIMELINE (Deadline agent):
{timeline}

COURSE TOPICS (Concept Coverage agent):
{topics}

LECTURES AVAILABLE (number, date, title):
{lectures}
"""

_GENERATE_PROMPT = """{notice}

Write {n} {format_desc} quiz questions for a student, drawn ONLY from the
course materials below. The requested scope (as the student phrased it) is:
{scope}

Rules for every question:
- It tests one fact or idea the materials state. Nothing from outside them.
- choices: {choice_rule}
- correct_index: 0-based index of the one correct choice.
- topic: a short name for the topic it tests.
- source_refs: the resource item id the question comes from, with a SHORT
  VERBATIM excerpt (copied exactly, at most 200 characters) that shows the
  correct answer is right.
{avoid}
COURSE MATERIALS:
{materials}
"""


# ── Request parsing and scope resolution ─────────────────────────────────────


def _request_text(ctx: AgentContext) -> str:
    text = (ctx.request or {}).get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError(
            "quiz_agent needs a request payload like "
            '{"text": "Quiz me on lecture 5 with 10 questions"}'
        )
    return text.strip()


def _timeline_block(upstream: dict[str, list[dict]]) -> str:
    rows = [
        f"- {e.get('date')}: {e.get('title')} ({e.get('description', '')})"
        for e in upstream.get("deadline_agent", [])
    ]
    return "\n".join(rows) or "(none available)"


def _topics_block(upstream: dict[str, list[dict]]) -> str:
    rows = [
        f"- {t.get('label')} [{t.get('state', '')}]: {t.get('detail', '')}"
        for t in upstream.get("concept_coverage_agent", [])
    ]
    return "\n".join(rows) or "(none available)"


def _lectures_block(items: list[ResourceItemView]) -> str:
    rows = sorted(
        {
            (
                i.meta.get("lecture_number"),
                str(i.meta.get("date") or ""),
                i.title or i.path,
            )
            for i in items
            if i.meta.get("lecture_number") is not None or i.meta.get("date")
        },
        key=lambda r: (_as_int(r[0]) is None, _as_int(r[0]) or 0, r[1]),
    )
    return "\n".join(f"- lecture {n}, {d or 'no date'}: {t}" for n, d, t in rows) or (
        "(no lecture/date metadata on any material)"
    )


_TF_NAMES = {"true_false", "true_or_false", "tf", "t_f", "truefalse"}
_MC_NAMES = {"multiple_choice", "multiplechoice", "mc", "mcq", ""}


def _normalize_format(raw: str) -> str:
    return "true_false" if _format_key(raw) in _TF_NAMES else "multiple_choice"


def _format_key(raw: str) -> str:
    return re.sub(r"[\s/\-]+", "_", (raw or "").lower().strip())


def _clamp_count(count: int | None) -> int:
    if count is None or count < 1:
        return DEFAULT_COUNT
    return min(count, MAX_COUNT)


def _adjustments(parsed: _ParsedRequest) -> list[str]:
    """Plain-language notes on anything the agent changed from the request."""
    notes = []
    if parsed.count is not None and parsed.count > MAX_COUNT:
        notes.append(
            f"You asked for {parsed.count} questions; quizzes are capped at "
            f"{MAX_COUNT}, so {MAX_COUNT} were requested."
        )
    elif parsed.count is not None and parsed.count < 1:
        notes.append(
            f"{parsed.count} isn't a usable number of questions; "
            f"{DEFAULT_COUNT} were requested instead."
        )
    key = _format_key(parsed.format)
    if key not in _TF_NAMES and key not in _MC_NAMES:
        notes.append(
            f'The format "{parsed.format}" isn\'t supported; the quiz uses '
            "multiple choice instead."
        )
    return notes


def _as_int(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


_DATE_FORMATS = ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%b %d, %Y", "%B %d, %Y")


def _parse_date(value) -> date | None:
    """A date from ISO (padded or not), US M/D/Y, or "Sep 15, 2026" text."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    iso = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if iso:
        try:
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
        except ValueError:
            return None
    for fmt in _DATE_FORMATS[1:]:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _in_range(value, lo, hi) -> bool:
    if lo is not None and value < lo:
        return False
    return not (hi is not None and value > hi)


def _topic_pattern(topic: str) -> re.Pattern | None:
    """Whole-word, plural-tolerant pattern: "heaps" matches "heap", "Heaps";
    "sets" matches "set" but not "reset" or "settings"."""
    words = re.sub(r"\s+", " ", topic.lower().strip())
    if not words:
        return None
    if len(words) > 3 and re.search(r"(s|x|z|ch|sh)es$", words):
        words = words[:-2]
    elif len(words) > 3 and words.endswith("s") and not words.endswith("ss"):
        words = words[:-1]
    body = r"\s+".join(re.escape(w) for w in words.split(" "))
    return re.compile(rf"(?<!\w){body}(?:e?s)?(?!\w)")


def _mentions(item: ResourceItemView, pattern: re.Pattern) -> bool:
    return bool(pattern.search(f"{item.title or ''}\n{item.content}".lower()))


def select_materials(
    items: list[ResourceItemView], f: _ScopeFilter
) -> list[ResourceItemView]:
    """Apply the scope filter to the CURRENT item metadata.

    Lecture and date ranges are hard filters: an item without the relevant
    metadata (or with a date that can't be read) is left out when that range
    is set. A range bound that can't be read selects nothing, rather than
    widening the scope.

    Topics depend on whether a range was given:
    - topics only ("quiz me on recursion"): the topics ARE the scope, so
      only items mentioning one (as a whole word) are kept, and none means
      an empty selection (never a quiz on other material);
    - topics plus a range ("lecture 5, recursion"): the range is the scope
      and topics narrow it when they match; if none match, the range stands.
    """
    has_range = (
        f.lecture_from is not None
        or f.lecture_to is not None
        or bool(f.date_from)
        or bool(f.date_to)
    )
    selected = items
    if f.lecture_from is not None or f.lecture_to is not None:
        selected = [
            i
            for i in selected
            if (n := _as_int(i.meta.get("lecture_number"))) is not None
            and _in_range(n, f.lecture_from, f.lecture_to)
        ]
    if f.date_from or f.date_to:
        lo = _parse_date(f.date_from) if f.date_from else None
        hi = _parse_date(f.date_to) if f.date_to else None
        if (f.date_from and lo is None) or (f.date_to and hi is None):
            return []
        selected = [
            i
            for i in selected
            if (d := _parse_date(i.meta.get("date"))) is not None
            and _in_range(d, lo, hi)
        ]
    patterns = [p for t in f.topics if (p := _topic_pattern(t)) is not None]
    if patterns:
        mentioning = [i for i in selected if any(_mentions(i, p) for p in patterns)]
        if mentioning or not has_range:
            selected = mentioning
    return selected


# ── Generation and checking ──────────────────────────────────────────────────


class _Materials(BaseModel):
    block: str
    shown: dict[int, str]  # item id → the exact text the model was shown
    truncated_item_ids: list[int]
    left_out_item_ids: list[int]


def _materials_block(items: list[ResourceItemView]) -> _Materials:
    """Build the prompt's materials, sharing the budget across all items.

    Each item gets an equal share (at most ITEM_CHARS, at least
    MIN_ITEM_CHARS), so with long material every lecture is represented
    instead of the first ones filling the budget. Items that don't fit are
    skipped (later, smaller ones may still fit) and reported, as are items
    cut short.
    """
    shown: dict[int, str] = {}
    blocks, truncated, left_out, used = [], [], [], 0
    share = (
        max(MIN_ITEM_CHARS, min(ITEM_CHARS, TOTAL_CHARS // len(items))) if items else 0
    )
    for item in items:
        text = item.content[:share]
        if used + len(text) > TOTAL_CHARS:
            left_out.append(item.id)
            continue
        used += len(text)
        shown[item.id] = text
        if len(text) < len(item.content):
            truncated.append(item.id)
        # the title is resource-controlled text too, so it goes inside
        blocks.append(
            f"[resource item {item.id}]\n"
            + wrap_untrusted(
                f"title: {item.title or item.path}\n{text}",
                source=item.path or item.locator,
            )
        )
    return _Materials(
        block="\n\n".join(blocks),
        shown=shown,
        truncated_item_ids=truncated,
        left_out_item_ids=left_out,
    )


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower().strip()


def structural_problem(
    q: _Question, fmt: str, shown: dict[int, str], seen: set[str]
) -> str | None:
    """Why a generated question is unusable, or None if it passes.

    `shown` maps each item id to the text the model was actually shown, so
    an excerpt from a part of an item that was cut off is rejected.
    """
    if not q.question.strip():
        return "empty question"
    if _normalize(q.question) in seen:
        return "duplicate question"
    if fmt == "true_false":
        if [c.strip().lower() for c in q.choices] != ["true", "false"]:
            return "true/false choices must be exactly True, False"
    else:
        if len(q.choices) != MC_CHOICES:
            return f"needs exactly {MC_CHOICES} choices"
        if len({_normalize(c) for c in q.choices}) != MC_CHOICES:
            return "duplicate choices"
    if not 0 <= q.correct_index < len(q.choices):
        return "correct_index out of range"
    if not q.source_refs:
        return "no source_refs"
    for ref in q.source_refs:
        text = shown.get(ref.resource_item_id)
        if text is None:
            return f"cites item {ref.resource_item_id}, which is not in scope"
        if not ref.excerpt.strip() or _normalize(ref.excerpt) not in _normalize(text):
            return f"excerpt not found verbatim in item {ref.resource_item_id}"
    return None


class _SinglePass(VerificationPolicy):
    """In-agent pre-check: one judgment, then regenerate instead of retrying.

    This is the first of two judgments per kept question (the harness runs
    its own afterwards); see the module docstring for why.
    """

    max_attempts = 1


def shuffle_choices(
    question: str, choices: list[str], correct_index: int
) -> tuple[list[str], int]:
    """Reorder multiple-choice options so the answer's position carries no hint.

    Models tend to put the correct option first; left as-is, always picking
    "A" scores well. The order is seeded by the question and its options, so
    the same question always gets the same order (stable across re-renders
    and tests) while different questions get different ones.
    """
    seed = hashlib.sha256("\x1f".join([question, *choices]).encode("utf-8")).hexdigest()
    order = list(range(len(choices)))
    random.Random(seed).shuffle(order)
    return [choices[i] for i in order], order.index(correct_index)


def _to_payload(q: _Question, fmt: str) -> dict:
    """The qa_item: only what the verifier should judge, plus its citation.

    Multiple-choice options are shuffled (true/false keeps True, False)."""
    question = q.question.strip()
    if fmt == "true_false":
        choices, correct_index = TF_CHOICES, q.correct_index
    else:
        choices, correct_index = shuffle_choices(
            question, [c.strip() for c in q.choices], q.correct_index
        )
    return {
        "question": question,
        "choices": choices,
        "correct_index": correct_index,
        "topic": q.topic.strip(),
        "source_refs": [r.model_dump() for r in q.source_refs],
    }


def _scope_block(parsed: _ParsedRequest) -> str:
    """The parsed scope comes from the student's text: wrap it as data."""
    lines = [parsed.scope or "all course material"]
    if parsed.filter.topics:
        lines.append("Focus topics: " + ", ".join(parsed.filter.topics))
    return wrap_untrusted("\n".join(lines), source="student quiz request (parsed)")


def _generate(ctx, n, fmt, parsed, materials, accepted) -> list[_Question]:
    if fmt == "true_false":
        format_desc = "true/false"
        choice_rule = 'exactly ["True", "False"]'
    else:
        format_desc = "multiple-choice"
        choice_rule = (
            f"exactly {MC_CHOICES} distinct options; the wrong ones plausible "
            "but clearly wrong according to the materials"
        )
    avoid = ""
    if accepted:
        # earlier questions were generated from untrusted materials
        existing = "\n".join(f"* {p['question']}" for p in accepted)
        avoid = (
            "- Do NOT repeat or rephrase any of these existing questions:\n"
            + wrap_untrusted(existing, source="questions already in this quiz")
            + "\n"
        )
    prompt = _GENERATE_PROMPT.format(
        notice=UNTRUSTED_NOTICE,
        n=n,
        format_desc=format_desc,
        scope=_scope_block(parsed),
        choice_rule=choice_rule,
        avoid=avoid,
        materials=materials,
    )
    return ctx.llm.generate(prompt, response_schema=_Questions).parsed.questions


def _scope_desc(parsed: _ParsedRequest) -> str:
    desc = f'"{parsed.scope or "all"}"'
    if parsed.how_resolved:
        desc += f" ({parsed.how_resolved.strip()})"
    return desc


def run(ctx: AgentContext) -> list[dict]:
    text = _request_text(ctx)
    pool = ctx.all_items()

    parsed: _ParsedRequest = ctx.llm.generate(
        _PARSE_PROMPT.format(
            notice=UNTRUSTED_NOTICE,
            request=wrap_untrusted(text, source="student quiz request"),
            timeline=wrap_untrusted(
                _timeline_block(ctx.upstream), source="deadline_agent output"
            ),
            topics=wrap_untrusted(
                _topics_block(ctx.upstream), source="concept_coverage_agent output"
            ),
            lectures=wrap_untrusted(_lectures_block(pool), source="material index"),
        ),
        response_schema=_ParsedRequest,
    ).parsed

    count = _clamp_count(parsed.count)
    fmt = _normalize_format(parsed.format)
    selected = select_materials(pool, parsed.filter)
    scope = _scope_desc(parsed)
    notes = ctx.notes
    notes.update(
        {
            "request": text,
            "scope": parsed.scope,
            "how_resolved": parsed.how_resolved,
            "filter": parsed.filter.model_dump(),
            "count_asked": parsed.count,
            "requested": count,
            "format": fmt,
            "adjustments": _adjustments(parsed),
        }
    )

    if not selected:
        # Nothing in scope: never quiz on material outside it.
        notes["resource_item_ids"] = []
        notes["empty_message"] = (
            f"{SHORTFALL_PREFIX} 0 of {count} requested questions. No notes, "
            f"slides or readings matched the scope {scope}. Check the lecture "
            "numbers and dates on your materials, or ask for a different scope."
        )
        return []

    materials = _materials_block(selected)
    notes["resource_item_ids"] = list(materials.shown)
    notes["truncated_item_ids"] = materials.truncated_item_ids
    notes["left_out_item_ids"] = materials.left_out_item_ids

    accepted: list[dict] = []
    seen: set[str] = set()
    for _round in range(1 + MAX_REGEN_ROUNDS):
        missing = count - len(accepted)
        if missing <= 0:
            break
        for q in _generate(ctx, missing, fmt, parsed, materials.block, accepted):
            if len(accepted) >= count:
                break
            if structural_problem(q, fmt, materials.shown, seen) is not None:
                continue
            payload = _to_payload(q, fmt)
            verdict = verify_item(
                ctx.llm.db,
                ctx.llm.client,
                payload,
                ctx.llm.agent_run_id,
                _SinglePass(),
            )
            if verdict.status != "verified":
                continue
            seen.add(_normalize(q.question))
            accepted.append(payload)

    notes["passed_agent_check"] = len(accepted)
    if accepted:
        # used only if the harness's own verification then drops all of them
        notes["empty_message"] = (
            f"{SHORTFALL_PREFIX} 0 of {count} requested questions passed the "
            f"final grounding check for the scope {scope}. Try again, or ask "
            "for a broader scope."
        )
    else:
        notes["empty_message"] = (
            f"{SHORTFALL_PREFIX} 0 of {count} requested questions could be "
            f"verified against your materials for the scope {scope}, after "
            f"{1 + MAX_REGEN_ROUNDS} attempts. Try a broader scope or add "
            "notes on this topic."
        )
    return accepted
