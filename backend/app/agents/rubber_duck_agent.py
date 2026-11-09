"""Rubber Duck study assistant (T8, docs/custom-agent.md).

The student explains a topic in their own words; the agent checks the
explanation against their course materials and marks each point correct,
missing or a misconception, with a hint question for every gap. The page
then lets them revise, reveal the cited correct point, and move on to the
next topic in slide order.

Two modes, chosen by the request payload (`ctx.request`):

- outline  {"mode": "outline", "lecture": 5}  or  {"mode": "outline",
  "query": "stacks"}: the topics of one lecture (or of the materials that
  mention the query), one status_item each, IN SLIDE ORDER. The order is
  decided in code from where each topic's cited excerpt appears in the
  materials (lecture number, slides before notes/readings, then offset in
  the text) — never by the model, whose ordering can't be checked.

- evaluate {"mode": "evaluate", "concept": "stacks", "explanation": "...",
  "lecture": 5 (optional)}: up to MAX_POINTS feedback items. Each is a
  status_item whose `detail` is what the course says, with extra fields
  `state` (correct | missing | misconception), `hint` (a question for a
  gap) and `student_quote` (the part of the explanation the point is
  about; absent for a missing point).

What checks what (docs/custom-agent.md, "Why its output is groundable"):

- `detail` and `hint`: the shipped verifier, against the cited excerpt.
- excerpt really present in the text the model was shown, and
  `student_quote` really present in the explanation: agent code
  (structural_problem / quote_in_explanation).
- the correct / missing / misconception label: a SECOND, separate LLM
  call that classifies each point without being told the first call's
  label; any disagreement drops the point.
- before returning, each point is pre-checked with the shipped grounding
  verifier (one judgment). A point it rejects — usually because the cited
  excerpt is too narrow for the claim — gets ONE batched repair call that
  is shown the verifier's reason and may cite better excerpts or narrow
  the claim; the repair must pass the code checks and the pre-check again.
  Like the Quiz agent, that costs one extra verification per point, on
  purpose: the harness's own pass can only drop, not repair.

Claims the materials neither support nor contradict get no item; the page
marks the parts of the explanation no item quotes as "not checked against
your materials". Shortfalls are disclosed through ctx.notes (stored in
verification_summary["agent_notes"], never judged), never padded.

Every piece of student-controlled text — the explanation, the concept, the
query, resource titles and content — reaches a prompt only inside
wrap_untrusted markers.
"""

import re

from pydantic import BaseModel, Field

from app.core.manifest import AgentContext, AgentManifest, ResourceItemView
from app.core.untrusted import UNTRUSTED_NOTICE, wrap_untrusted
from app.core.verifier import VerificationPolicy, verify_item

MANIFEST = AgentManifest(
    agent_id="rubber_duck_agent",
    display_name="Rubber Duck",
    description=(
        "Checks a student's explanation of a topic against their course "
        "materials, with cited hints, and suggests the next topic in lecture "
        "order."
    ),
    required_resource_tags=["slides", "personal-notes", "reading"],
    optional_upstream_agents=[],
    output_archetype="status_item",
    trigger="on_demand",
    cacheable=True,
    dashboard_widget=False,
    tools=[],
)

STATES = ("correct", "missing", "misconception")
MAX_POINTS = 6
MAX_TOPICS = 12
MAX_EXPLANATION_CHARS = 4_000
MAX_EXCERPT_CHARS = 300
MAX_REFS = 3  # citations per topic / point
# Prompt budget for all materials together. A whole lecture's slide deck
# usually arrives as ONE item (one PDF), so items are not capped one by one:
# short items give their unused share to long ones (see _shares).
TOTAL_CHARS = 40_000
MIN_ITEM_CHARS = 1_500  # smallest useful share when the budget is split

# Tags ranked for ordering: slides define lecture order, notes/readings follow.
_TAG_RANK = {"slides": 0, "personal-notes": 1, "reading": 2}


# ── LLM response schemas ─────────────────────────────────────────────────────


class _SourceRef(BaseModel):
    resource_item_id: int
    excerpt: str


class _Topic(BaseModel):
    name: str
    summary: str  # one sentence: what the materials say about it
    source_refs: list[_SourceRef]  # 1..MAX_REFS excerpts that support it


class _Outline(BaseModel):
    topics: list[_Topic]


class _Point(BaseModel):
    label: str  # short name of the point, e.g. "LIFO order"
    state: str  # correct | missing | misconception
    course_says: str  # what the materials say, in one or two sentences
    hint: str = ""  # a guiding question (required for missing/misconception)
    student_quote: str = ""  # verbatim from the explanation; "" when missing
    source_refs: list[_SourceRef]  # 1..MAX_REFS excerpts that support it


class _Feedback(BaseModel):
    points: list[_Point]


class _LabelCheck(BaseModel):
    index: int
    state: str
    reason: str = ""


class _LabelChecks(BaseModel):
    checks: list[_LabelCheck] = Field(default_factory=list)


class _Repair(BaseModel):
    index: int
    course_says: str
    hint: str = ""
    source_refs: list[_SourceRef]


class _Repairs(BaseModel):
    repairs: list[_Repair] = Field(default_factory=list)


_OUTLINE_PROMPT = """{notice}

List the main topics a student should be able to explain from the course
materials below{focus}. At most {max_topics} topics, each a short name
(2-5 words), distinct from the others.

For every topic:
- summary: one sentence stating what the materials say about it. Nothing
  from outside the materials.
- source_refs: 1 to {max_refs} citations, each a resource item id with a
  SHORT VERBATIM excerpt (copied exactly, at most 200 characters). The
  first is where the materials introduce the topic. Together they must
  support EVERY fact in the summary: a grader will check the summary
  against these excerpts alone. If a fact isn't in an excerpt you cite,
  cite another excerpt or leave the fact out of the summary.

COURSE MATERIALS:
{materials}
"""

# One definition of the three states, shared by the feedback call and the
# independent label check: when they defined "correct" differently (one
# counted naming a term, the other didn't), they disagreed on most points
# of a terse explanation and every disagreement was dropped.
_STATE_RULES = """- "correct": the explanation STATES the idea — says what it is, does or
  why — consistently with the course materials. Merely naming a term
  ("pretraining", "attention") without saying anything about it is NOT
  correct: treat the idea as "missing".
- "misconception": the explanation states something about the idea that
  the course materials contradict.
- "missing": the explanation does not state the idea (it is absent, or
  only named)."""

_EVALUATE_PROMPT = """{notice}

A student is explaining a topic in their own words to check their
understanding. Compare the explanation with the course materials and
return at most {max_points} points, most important first.

TOPIC (as the student named it):
{concept}

STUDENT EXPLANATION:
{explanation}

Each point has a state:
{state_rules}
Do NOT make a point about anything the materials neither support nor
contradict; leave such statements out entirely.

Be thorough about what is missing: the student is here to find their gaps.
First list every key idea the materials state about this topic, then give
each one the explanation does not cover its own "missing" point — even
when everything the student did say is correct. Only return no "missing"
points if the explanation truly covers every idea the materials state
about the topic.

For every point:
- label: a short name for the idea (2-5 words).
- course_says: what the materials say about it, in one or two sentences,
  stating ONLY what the excerpts you cite say.
- hint: one question that leads the student toward the idea WITHOUT
  stating the answer. Give one for EVERY point, "correct" ones included.
- student_quote: for "correct" and "misconception", the exact words from
  the explanation the point is about (copied verbatim, a phrase or one
  sentence). Empty for "missing".
- source_refs: 1 to {max_refs} citations, each a resource item id with a
  SHORT VERBATIM excerpt (copied exactly, at most 200 characters).
  Together they must support EVERY fact in course_says and hint: a grader
  will check them against these excerpts alone, and the student sees
  them when they reveal the point. If a fact isn't in an excerpt you
  cite, cite another excerpt or leave the fact out.

COURSE MATERIALS:
{materials}
"""

_LABEL_PROMPT = """{notice}

You are checking feedback on a student's explanation. For each numbered
idea below, decide independently how the STUDENT EXPLANATION treats it,
using the cited course excerpts as the truth:
{state_rules}
Return one check per idea, with its index, the state and a short reason.

STUDENT EXPLANATION:
{explanation}

IDEAS:
{ideas}
"""

_REPAIR_PROMPT = """{notice}

A grader rejected the feedback points below because the course excerpts
they cite do not support everything they say. The grader's reason is given
for each. Fix each point so its citations support every fact in it:

- cite better excerpts: 1 to {max_refs}, each a resource item id with a
  SHORT VERBATIM excerpt (copied exactly, at most 200 characters) from the
  course materials; and/or
- narrow course_says (and hint) to what the cited excerpts actually state.

Keep the same idea, and keep the hint a question that leads toward the
idea without stating it. If the materials can't support the point, leave
it out of your answer. Return each fixed point with its index.

POINTS TO FIX:
{points}

COURSE MATERIALS:
{materials}
"""


# ── Request handling ─────────────────────────────────────────────────────────


def _as_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _text_field(request: dict, key: str) -> str:
    value = request.get(key)
    return value.strip() if isinstance(value, str) else ""


def _mode(ctx: AgentContext) -> tuple[str, dict]:
    request = ctx.request if isinstance(ctx.request, dict) else {}
    mode = request.get("mode")
    if mode not in ("outline", "evaluate"):
        raise ValueError(
            "rubber_duck_agent needs a request payload like "
            '{"mode": "outline", "lecture": 5} or {"mode": "evaluate", '
            '"concept": "stacks", "explanation": "..."}'
        )
    return mode, request


# ── Material selection ───────────────────────────────────────────────────────


def _topic_pattern(topic: str) -> re.Pattern | None:
    """Whole-word, plural-tolerant pattern: "stacks" matches "stack"."""
    words = re.sub(r"\s+", " ", topic.lower().strip())
    words = re.sub(r"[^\w\s]", "", words).strip()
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
    items: list[ResourceItemView], lecture: int | None, topic: str
) -> list[ResourceItemView]:
    """Materials for one lecture and/or one topic, using CURRENT metadata.

    - lecture set: only items whose lecture_number matches. A topic then
      narrows them if any mention it (otherwise the whole lecture stands,
      since a topic picked from the outline may be phrased differently).
    - topic only: only items that mention it as a whole word. None means
      nothing is selected — the agent never checks a topic against
      unrelated material.
    """
    selected = items
    if lecture is not None:
        selected = [
            i for i in items if _as_int(i.meta.get("lecture_number")) == lecture
        ]
    pattern = _topic_pattern(topic) if topic else None
    if pattern is not None:
        mentioning = [i for i in selected if _mentions(i, pattern)]
        if mentioning or lecture is None:
            selected = mentioning
    return selected


def _rank(item: ResourceItemView) -> tuple:
    """Slide order: lecture number, slides before notes/readings, then id."""
    lecture = _as_int(item.meta.get("lecture_number"))
    tag_rank = min((_TAG_RANK.get(t, 9) for t in item.tags), default=9)
    return (lecture is None, lecture or 0, tag_rank, item.id)


class _Materials(BaseModel):
    block: str
    shown: dict[int, str]  # item id → the exact text the model was shown
    rank: dict[int, tuple]  # item id → _rank(item)
    truncated_item_ids: list[int]
    left_out_item_ids: list[int]


def _shares(items: list[ResourceItemView]) -> dict[int, int]:
    """Characters of each item to show, splitting TOTAL_CHARS fairly.

    Shortest items are served first and take only what they need; whatever
    they leave goes to the longer ones. One long slide deck alone gets the
    whole budget; with many items each still gets at least MIN_ITEM_CHARS
    (those that then don't fit are left out and reported).
    """
    shares: dict[int, int] = {}
    remaining = TOTAL_CHARS
    by_length = sorted(items, key=lambda i: len(i.content))
    for k, item in enumerate(by_length):
        fair = max(MIN_ITEM_CHARS, remaining // (len(by_length) - k))
        shares[item.id] = min(len(item.content), fair)
        remaining = max(0, remaining - shares[item.id])
    return shares


def _materials_block(items: list[ResourceItemView]) -> _Materials:
    """The prompt's materials, in slide order, sharing the budget fairly."""
    ordered = sorted(items, key=_rank)
    shown: dict[int, str] = {}
    blocks, truncated, left_out, used = [], [], [], 0
    shares = _shares(ordered)
    for item in ordered:
        text = item.content[: shares[item.id]]
        if used + len(text) > TOTAL_CHARS:
            left_out.append(item.id)
            continue
        used += len(text)
        shown[item.id] = text
        if len(text) < len(item.content):
            truncated.append(item.id)
        # The lecture number goes inside the block, away from the id: with
        # "[resource item 3, lecture 10]" the model cited item 10.
        lecture = item.meta.get("lecture_number")
        about = f"lecture: {lecture}\n" if lecture is not None else ""
        blocks.append(
            f"[resource_item_id = {item.id}]\n"
            + wrap_untrusted(
                f"title: {item.title or item.path}\n{about}{text}",
                source=item.path or item.locator,
            )
        )
    return _Materials(
        block="\n\n".join(blocks),
        shown=shown,
        rank={i.id: _rank(i) for i in ordered if i.id in shown},
        truncated_item_ids=truncated,
        left_out_item_ids=left_out,
    )


# ── Checks done in code ──────────────────────────────────────────────────────


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).lower().strip()


def _words(text: str) -> str:
    """Lowercase words only: drops punctuation, quotes and spacing."""
    return " ".join(re.findall(r"[a-z0-9]+", text.lower()))


def excerpt_problem(ref: _SourceRef, shown: dict[int, str]) -> str | None:
    text = shown.get(ref.resource_item_id)
    if text is None:
        return f"cites item {ref.resource_item_id}, which was not shown"
    excerpt = ref.excerpt.strip()
    if not excerpt:
        return "empty excerpt"
    if len(excerpt) > MAX_EXCERPT_CHARS:
        return "excerpt too long"
    if _normalize(excerpt) not in _normalize(text):
        return f"excerpt not found verbatim in item {ref.resource_item_id}"
    return None


def fix_ref_ids(refs: list[_SourceRef], shown: dict[int, str]) -> list[_SourceRef]:
    """Correct a citation's item id when its excerpt proves where it is from.

    If the cited item wasn't shown or doesn't contain the excerpt, but the
    excerpt appears verbatim in exactly ONE shown item, that item is the
    source (the model mixed up ids). Anything else is left as is, for
    excerpt_problem to reject.
    """
    fixed = []
    for ref in refs:
        excerpt = _normalize(ref.excerpt)
        text = shown.get(ref.resource_item_id)
        if excerpt and (text is None or excerpt not in _normalize(text)):
            homes = [i for i, t in shown.items() if excerpt in _normalize(t)]
            if len(homes) == 1:
                ref = ref.model_copy(update={"resource_item_id": homes[0]})
        fixed.append(ref)
    return fixed


def refs_problem(refs: list[_SourceRef], shown: dict[int, str]) -> str | None:
    """Every citation must check out; a point needs 1..MAX_REFS of them."""
    if not refs:
        return "no source_refs"
    if len(refs) > MAX_REFS:
        return f"more than {MAX_REFS} source_refs"
    for ref in refs:
        problem = excerpt_problem(ref, shown)
        if problem:
            return problem
    return None


def quote_in_explanation(quote: str, explanation: str) -> bool:
    """Lenient match: case, spacing and punctuation are ignored, and a quote
    the model shortened with "..." matches when every piece is present, in
    order."""
    pieces = [_words(p) for p in re.split(r"\.{3}|…", quote)]
    pieces = [p for p in pieces if p]
    if not pieces:
        return False
    haystack = _words(explanation)
    start = 0
    for piece in pieces:
        found = haystack.find(piece, start)
        if found < 0:
            return False
        start = found + len(piece)
    return True


MAX_NAME_WORDS = 2  # a "correct" quote this short only names the idea


def demote_bare_name(p: _Point) -> _Point:
    """A "correct" point whose quote is a bare term is really "missing".

    _STATE_RULES says naming a term isn't stating the idea, but the
    feedback call doesn't reliably follow it (it marked "Pretraining" in a
    list of terms as correct), while the label check does — so every such
    point was dropped as a disagreement, hiding exactly the gaps the student
    needs to see. Enforced in code instead: the point becomes "missing"
    (its quote dropped; the hint every point carries is then shown).
    """
    if p.state.strip().lower() != "correct":
        return p
    if len(_words(p.student_quote).split()) > MAX_NAME_WORDS:
        return p
    return p.model_copy(update={"state": "missing", "student_quote": ""})


def point_problem(
    p: _Point, explanation: str, shown: dict[int, str], seen: set[str]
) -> str | None:
    """Why a generated point is unusable, or None if it passes."""
    state = p.state.strip().lower()
    if state not in STATES:
        return f"unknown state {p.state!r}"
    if not p.label.strip() or not p.course_says.strip():
        return "empty label or course_says"
    if _normalize(p.label) in seen:
        return "duplicate point"
    if state in ("missing", "misconception") and not p.hint.strip():
        return f"a {state} point needs a hint"
    if state in ("correct", "misconception"):
        if not quote_in_explanation(p.student_quote, explanation):
            return "student_quote not found in the explanation"
    return refs_problem(p.source_refs, shown)


def _excerpt_position(refs: list[_SourceRef], materials: _Materials) -> tuple:
    """Where a topic first appears: its earliest cited excerpt."""

    def position(ref: _SourceRef) -> tuple:
        text = _normalize(materials.shown[ref.resource_item_id])
        offset = text.find(_normalize(ref.excerpt))
        return (*materials.rank[ref.resource_item_id], offset)

    return min(position(r) for r in refs)


def _dump_refs(refs: list[_SourceRef]) -> list[dict]:
    """Citations without exact repeats (models sometimes cite one twice)."""
    out, seen = [], set()
    for ref in refs:
        key = (ref.resource_item_id, _normalize(ref.excerpt))
        if key not in seen:
            seen.add(key)
            out.append(
                {
                    "resource_item_id": ref.resource_item_id,
                    "excerpt": ref.excerpt.strip(),
                }
            )
    return out


# ── Outline mode ─────────────────────────────────────────────────────────────


def _run_outline(ctx: AgentContext, request: dict) -> list[dict]:
    lecture = _as_int(request.get("lecture"))
    query = _text_field(request, "query")[:200]
    notes = ctx.notes
    notes.update({"mode": "outline", "lecture": lecture, "query": query})
    if lecture is None and not query:
        raise ValueError('outline mode needs "lecture" (a number) or "query"')

    where = f"lecture {lecture}" if lecture is not None else f'"{query}"'
    selected = select_materials(ctx.all_items(), lecture, query)
    if not selected:
        notes["resource_item_ids"] = []
        notes["empty_message"] = (
            f"No topics: no slides, notes or readings matched {where}. Check "
            "the lecture numbers on your materials, or search for another topic."
        )
        return []

    materials = _materials_block(selected)
    notes["resource_item_ids"] = list(materials.shown)
    notes["truncated_item_ids"] = materials.truncated_item_ids
    notes["left_out_item_ids"] = materials.left_out_item_ids

    focus = ""
    if query:
        focus = ", about this topic:\n" + wrap_untrusted(query, source="topic search")
    outline: _Outline = ctx.llm.generate(
        _OUTLINE_PROMPT.format(
            notice=UNTRUSTED_NOTICE,
            focus=focus,
            max_topics=MAX_TOPICS,
            max_refs=MAX_REFS,
            materials=materials.block,
        ),
        response_schema=_Outline,
    ).parsed

    kept: list[tuple[tuple, dict]] = []
    seen: set[str] = set()
    for topic in outline.topics:
        name, summary = topic.name.strip(), topic.summary.strip()
        if not name or not summary or _normalize(name) in seen:
            continue
        topic = topic.model_copy(
            update={"source_refs": fix_ref_ids(topic.source_refs, materials.shown)}
        )
        if refs_problem(topic.source_refs, materials.shown):
            continue
        seen.add(_normalize(name))
        payload = {
            "label": name,
            "detail": summary,
            "source_refs": _dump_refs(topic.source_refs),
        }
        kept.append((_excerpt_position(topic.source_refs, materials), payload))
        if len(kept) >= MAX_TOPICS:
            break

    kept.sort(key=lambda pair: pair[0])
    notes["topics_generated"] = len(outline.topics)
    notes["passed_agent_check"] = len(kept)
    notes["empty_message"] = (
        f"No topics: none of the topics found for {where} could be verified "
        "against your materials. Try again, or pick another lecture."
    )
    return [payload for _, payload in kept]


# ── Evaluate mode ────────────────────────────────────────────────────────────


def _ideas_block(points: list[_Point]) -> str:
    rows = [
        f"{n}. {p.label.strip()}: {p.course_says.strip()}\n"
        + "".join(f"   course excerpt: {r.excerpt.strip()}\n" for r in p.source_refs)
        for n, p in enumerate(points)
    ]
    # generated from untrusted materials and the explanation
    return wrap_untrusted("\n".join(rows), source="ideas to check")


def _label_agreement(
    ctx: AgentContext, points: list[_Point], explanation_block: str
) -> list[bool]:
    """Second, independent classification; True where it agrees."""
    if not points:
        return []
    checks: _LabelChecks = ctx.llm.generate(
        _LABEL_PROMPT.format(
            notice=UNTRUSTED_NOTICE,
            explanation=explanation_block,
            ideas=_ideas_block(points),
            state_rules=_STATE_RULES,
        ),
        response_schema=_LabelChecks,
    ).parsed
    second = {c.index: c.state.strip().lower() for c in checks.checks}
    return [second.get(n) == p.state.strip().lower() for n, p in enumerate(points)]


def _to_feedback_payload(p: _Point) -> dict:
    state = p.state.strip().lower()
    payload = {
        "label": p.label.strip(),
        "detail": p.course_says.strip(),
        "state": state,
        "source_refs": _dump_refs(p.source_refs),
    }
    if state != "correct" and p.hint.strip():
        payload["hint"] = p.hint.strip()
    if state != "missing" and p.student_quote.strip():
        payload["student_quote"] = p.student_quote.strip()
    return payload


class _SinglePass(VerificationPolicy):
    """In-agent pre-check: one judgment, then repair instead of retrying.

    The first of two judgments per kept point (the harness runs its own
    afterwards), so a failure can trigger a repair — which the harness's
    drop-and-disclose pass cannot do.
    """

    max_attempts = 1


def _precheck(ctx: AgentContext, payload: dict) -> str | None:
    """None if the grounding verifier accepts the point, else its reason."""
    verdict = verify_item(
        ctx.llm.db, ctx.llm.client, payload, ctx.llm.agent_run_id, _SinglePass()
    )
    return None if verdict.status == "verified" else (verdict.note or "unsupported")


def _repair(
    ctx: AgentContext,
    failed: list[tuple[int, _Point, str]],
    explanation: str,
    materials: _Materials,
) -> dict[int, dict]:
    """One batched repair call for points the pre-check rejected.

    A repaired point keeps its label, state and student quote; only what
    the course says, the hint and the citations may change. It must pass
    the same code checks and the pre-check again, or it stays dropped.
    Returns {position among the agreed points: fixed payload}.
    """
    if not failed:
        return {}
    rows = []
    for k, (_, p, reason) in enumerate(failed):
        excerpts = "".join(
            f"   cited excerpt (item {r.resource_item_id}): {r.excerpt.strip()}\n"
            for r in p.source_refs
        )
        rows.append(
            f"{k}. label: {p.label.strip()} (state: {p.state.strip().lower()})\n"
            f"   course_says: {p.course_says.strip()}\n"
            f"   hint: {p.hint.strip() or '(none)'}\n"
            f"{excerpts}"
            f"   grader's reason: {reason}"
        )
    repairs: _Repairs = ctx.llm.generate(
        _REPAIR_PROMPT.format(
            notice=UNTRUSTED_NOTICE,
            max_refs=MAX_REFS,
            # generated from untrusted materials and the explanation
            points=wrap_untrusted("\n\n".join(rows), source="points to fix"),
            materials=materials.block,
        ),
        response_schema=_Repairs,
    ).parsed

    by_index = {r.index: r for r in repairs.repairs}
    fixed: dict[int, dict] = {}
    for k, (n, p, _) in enumerate(failed):
        repair = by_index.get(k)
        if repair is None:
            continue
        candidate = p.model_copy(
            update={
                "course_says": repair.course_says,
                "hint": repair.hint,
                "source_refs": fix_ref_ids(repair.source_refs, materials.shown),
            }
        )
        if point_problem(candidate, explanation, materials.shown, set()):
            continue
        payload = _to_feedback_payload(candidate)
        if _precheck(ctx, payload) is None:
            fixed[n] = payload
    return fixed


def _run_evaluate(ctx: AgentContext, request: dict) -> list[dict]:
    concept = _text_field(request, "concept")[:200]
    explanation = _text_field(request, "explanation")
    lecture = _as_int(request.get("lecture"))
    if not concept or not explanation:
        raise ValueError('evaluate mode needs non-empty "concept" and "explanation"')

    notes = ctx.notes
    notes.update({"mode": "evaluate", "concept": concept, "lecture": lecture})
    if len(explanation) > MAX_EXPLANATION_CHARS:
        explanation = explanation[:MAX_EXPLANATION_CHARS]
        notes["explanation_truncated"] = True

    selected = select_materials(ctx.all_items(), lecture, concept)
    if not selected:
        notes["resource_item_ids"] = []
        notes["empty_message"] = (
            f"Not covered in your materials: no slides, notes or readings "
            f'mention "{concept}", so nothing in your explanation could be '
            "checked. Add materials on this topic, or pick one from a lecture."
        )
        return []

    materials = _materials_block(selected)
    notes["resource_item_ids"] = list(materials.shown)
    notes["truncated_item_ids"] = materials.truncated_item_ids
    notes["left_out_item_ids"] = materials.left_out_item_ids

    explanation_block = wrap_untrusted(explanation, source="student explanation")
    feedback: _Feedback = ctx.llm.generate(
        _EVALUATE_PROMPT.format(
            notice=UNTRUSTED_NOTICE,
            max_points=MAX_POINTS,
            max_refs=MAX_REFS,
            state_rules=_STATE_RULES,
            concept=wrap_untrusted(concept, source="student topic"),
            explanation=explanation_block,
            materials=materials.block,
        ),
        response_schema=_Feedback,
    ).parsed

    candidates: list[_Point] = []
    rejected: dict[str, int] = {}
    seen: set[str] = set()
    named_only = 0
    for p in feedback.points[:MAX_POINTS]:
        p = p.model_copy(
            update={"source_refs": fix_ref_ids(p.source_refs, materials.shown)}
        )
        demoted = demote_bare_name(p)
        if demoted is not p:
            named_only += 1
            p = demoted
        problem = point_problem(p, explanation, materials.shown, seen)
        if problem:
            rejected[problem] = rejected.get(problem, 0) + 1
            continue
        seen.add(_normalize(p.label))
        candidates.append(p)

    agrees = _label_agreement(ctx, candidates, explanation_block)
    agreed = [p for p, ok in zip(candidates, agrees) if ok]

    # Pre-check with the grounding verifier; repair what fails, once.
    results: list[dict | None] = []
    failed: list[tuple[int, _Point, str]] = []
    for n, p in enumerate(agreed):
        payload = _to_feedback_payload(p)
        reason = _precheck(ctx, payload)
        results.append(payload if reason is None else None)
        if reason is not None:
            failed.append((n, p, reason))
    repaired = _repair(ctx, failed, explanation, materials)
    for n, payload in repaired.items():
        results[n] = payload
    kept = [payload for payload in results if payload is not None]

    notes.update(
        {
            "points_generated": len(feedback.points),
            "points_considered": min(len(feedback.points), MAX_POINTS),
            "rejected_by_code": rejected,
            "label_disagreements": len(candidates) - len(agreed),
            "named_only": named_only,
            "failed_precheck": len(failed),
            "repaired": len(repaired),
            "passed_agent_check": len(kept),
        }
    )
    notes["empty_message"] = (
        f'Nothing could be checked: none of the feedback on "{concept}" could '
        "be verified against your materials. Try explaining it in more "
        "detail, or pick a topic from a lecture."
    )
    return kept


def run(ctx: AgentContext) -> list[dict]:
    mode, request = _mode(ctx)
    if mode == "outline":
        return _run_outline(ctx, request)
    return _run_evaluate(ctx, request)
