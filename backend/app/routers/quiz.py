"""Quiz page API (T6): start a quiz, take it, score it, keep the attempt.

The flow:

1. POST /api/quiz/runs {text} starts a quiz_agent run from the free text
   (or reuses a cached one).
2. GET /api/quiz/runs/{id} is polled until the run finishes. It returns the
   verified questions WITHOUT their answers, plus the run's disclosures
   (requested count, adjustments, the "No quiz: ..." notice).
3. POST /api/quiz/attempts {run_id, answers} scores the answers on the
   server against the stored items, saves the attempt to quiz_attempts /
   quiz_attempt_questions, and only then returns the correct answers and
   citations for review.

Scoring on the server means the answers never reach the page before the
student submits, and every saved attempt matches what was really asked.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.orchestrator import request_run
from app.database import get_db
from app.models import AgentRun, OutputItem, QuizAttempt, QuizAttemptQuestion

router = APIRouter(prefix="/api/quiz", tags=["quiz"])

QUIZ_AGENT = "quiz_agent"
MAX_REQUEST_CHARS = 1_000
# what's kept as the attempt's resolved scope (from the run's agent notes)
SCOPE_KEYS = (
    "scope",
    "how_resolved",
    "filter",
    "count_asked",
    "requested",
    "format",
    "adjustments",
)


# ── Schemas ──────────────────────────────────────────────────────────────────


class QuizRunRequest(BaseModel):
    text: str
    force: bool = False


class QuizQuestionOut(BaseModel):
    """A question as shown while taking the quiz: no correct_index."""

    item_id: int
    question: str
    choices: list[str]
    topic: str
    source_refs: list[dict]


class QuizRunOut(BaseModel):
    run_id: int
    status: str  # queued | running | verifying | succeeded | failed
    from_cache: bool
    request_text: str
    requested: int | None = None
    adjustments: list[str] = []
    notice: str | None = None  # "No quiz: ..." when nothing survived
    error: str | None = None
    items_dropped: int = 0
    questions: list[QuizQuestionOut] = []


class AnswerIn(BaseModel):
    item_id: int
    answer_index: int | None = None  # None: left unanswered


class QuizAttemptIn(BaseModel):
    run_id: int
    answers: list[AnswerIn] = Field(default_factory=list)


class AttemptQuestionOut(BaseModel):
    question: str
    choices: list[str]
    correct_index: int
    student_answer_index: int | None
    is_correct: bool
    topic: str
    source_refs: list[dict]


class QuizAttemptOut(BaseModel):
    id: int
    run_id: int | None
    raw_request: str
    resolved_scope: dict | None
    score: int
    total: int
    completed_at: datetime | None
    questions: list[AttemptQuestionOut]


class QuizAttemptSummary(BaseModel):
    id: int
    raw_request: str
    score: int
    total: int
    completed_at: datetime | None


# ── Helpers ──────────────────────────────────────────────────────────────────


def _quiz_run(db: Session, run_id: int) -> AgentRun:
    run = db.get(AgentRun, run_id)
    if run is None or run.agent_id != QUIZ_AGENT:
        raise HTTPException(404, "quiz run not found")
    return run


def _output_run(db: Session, run: AgentRun) -> AgentRun:
    """A cache hit stores no items itself; its output is the reused run's."""
    if run.from_cache and run.reused_run_id is not None:
        reused = db.get(AgentRun, run.reused_run_id)
        if reused is not None:
            return reused
    return run


def _verified_items(run: AgentRun) -> list[OutputItem]:
    return sorted(
        (i for i in run.items if i.verification_status == "verified"),
        key=lambda i: i.position,
    )


def _request_text(run: AgentRun) -> str:
    return str((run.request_payload or {}).get("text") or "")


def _run_out(db: Session, run: AgentRun) -> QuizRunOut:
    out_run = _output_run(db, run)
    summary = out_run.verification_summary or {}
    notes = summary.get("agent_notes") or {}
    finished = out_run.status == "succeeded"
    return QuizRunOut(
        run_id=run.id,
        status=out_run.status,
        from_cache=run.from_cache,
        request_text=_request_text(run),
        requested=notes.get("requested"),
        adjustments=list(notes.get("adjustments") or []),
        notice=summary.get("notice"),
        error=out_run.error,
        items_dropped=int(summary.get("items_dropped") or 0),
        questions=[
            QuizQuestionOut(
                item_id=i.id,
                question=str(i.payload.get("question", "")),
                choices=[str(c) for c in i.payload.get("choices", [])],
                topic=str(i.payload.get("topic", "")),
                source_refs=list(i.payload.get("source_refs", [])),
            )
            for i in _verified_items(out_run)
        ]
        if finished
        else [],
    )


def _attempt_out(attempt: QuizAttempt) -> QuizAttemptOut:
    questions = [
        AttemptQuestionOut(
            question=str(q.question_payload.get("question", "")),
            choices=[str(c) for c in q.question_payload.get("choices", [])],
            correct_index=int(q.question_payload.get("correct_index", 0)),
            student_answer_index=q.student_answer_index,
            is_correct=bool(q.is_correct),
            topic=q.topic,
            source_refs=list(q.question_payload.get("source_refs", [])),
        )
        for q in sorted(attempt.questions, key=lambda q: q.id)
    ]
    return QuizAttemptOut(
        id=attempt.id,
        run_id=attempt.agent_run_id,
        raw_request=attempt.raw_request,
        resolved_scope=attempt.resolved_scope,
        score=attempt.score or 0,
        total=len(questions),
        completed_at=attempt.completed_at,
        questions=questions,
    )


# ── Endpoints ────────────────────────────────────────────────────────────────


@router.post("/runs", status_code=202)
def start_quiz(body: QuizRunRequest, db: Session = Depends(get_db)) -> QuizRunOut:
    text = body.text.strip()
    if not text:
        raise HTTPException(422, "Type what you want to be quizzed on.")
    if len(text) > MAX_REQUEST_CHARS:
        raise HTTPException(
            422, f"Keep the request under {MAX_REQUEST_CHARS} characters."
        )
    run = request_run(
        db, QUIZ_AGENT, trigger="on_demand", request={"text": text}, force=body.force
    )
    return _run_out(db, run)


@router.get("/runs/{run_id}")
def get_quiz(run_id: int, db: Session = Depends(get_db)) -> QuizRunOut:
    return _run_out(db, _quiz_run(db, run_id))


@router.post("/attempts", status_code=201)
def submit_attempt(
    body: QuizAttemptIn, db: Session = Depends(get_db)
) -> QuizAttemptOut:
    run = _quiz_run(db, body.run_id)
    out_run = _output_run(db, run)
    if out_run.status != "succeeded":
        raise HTTPException(409, "This quiz hasn't finished yet.")
    items = _verified_items(out_run)
    if not items:
        raise HTTPException(409, "This quiz has no questions to answer.")

    by_id = {i.id: i for i in items}
    answers: dict[int, int | None] = {}
    for answer in body.answers:
        item = by_id.get(answer.item_id)
        if item is None:
            raise HTTPException(422, f"Question {answer.item_id} isn't in this quiz.")
        if answer.item_id in answers:
            raise HTTPException(422, f"Question {answer.item_id} was answered twice.")
        n_choices = len(item.payload.get("choices", []))
        if answer.answer_index is not None and not (
            0 <= answer.answer_index < n_choices
        ):
            raise HTTPException(
                422,
                f"Answer {answer.answer_index} is not a choice of question "
                f"{answer.item_id}.",
            )
        answers[answer.item_id] = answer.answer_index

    notes = (out_run.verification_summary or {}).get("agent_notes") or {}
    attempt = QuizAttempt(
        raw_request=_request_text(run),
        resolved_scope={k: notes[k] for k in SCOPE_KEYS if k in notes} or None,
        agent_run_id=out_run.id,
        completed_at=datetime.utcnow(),
    )
    score = 0
    for item in items:  # every question asked gets a row, answered or not
        chosen = answers.get(item.id)
        correct = chosen is not None and chosen == item.payload.get("correct_index")
        score += int(correct)
        attempt.questions.append(
            QuizAttemptQuestion(
                question_payload=item.payload,
                topic=str(item.payload.get("topic", ""))[:255],
                student_answer_index=chosen,
                is_correct=correct,
            )
        )
    attempt.score = score
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    return _attempt_out(attempt)


@router.get("/attempts")
def list_attempts(db: Session = Depends(get_db)) -> list[QuizAttemptSummary]:
    attempts = db.scalars(
        select(QuizAttempt).order_by(QuizAttempt.id.desc()).limit(50)
    ).all()
    return [
        QuizAttemptSummary(
            id=a.id,
            raw_request=a.raw_request,
            score=a.score or 0,
            total=len(a.questions),
            completed_at=a.completed_at,
        )
        for a in attempts
    ]


@router.get("/attempts/{attempt_id}")
def get_attempt(attempt_id: int, db: Session = Depends(get_db)) -> QuizAttemptOut:
    attempt = db.get(QuizAttempt, attempt_id)
    if attempt is None:
        raise HTTPException(404, "attempt not found")
    return _attempt_out(attempt)
