"""Quiz page API (T6): start, poll without answers, score on the server,
persist every attempt to quiz_attempts / quiz_attempt_questions."""

import pytest
from fastapi.testclient import TestClient

from app.core import orchestrator
from app.database import get_db
from app.main import app
from app.models import AgentRun, QuizAttempt, QuizAttemptQuestion
from tests.conftest import FakeLlm, make_resource

L4 = "Lecture 4. A stack is a LIFO structure: push adds to the top, pop removes it."
L5 = "Lecture 5. A queue is FIFO: enqueue adds at the back, dequeue removes the front."

JUDGE_OK = {"supported": True, "reason": "the excerpt states it"}
JUDGE_NO = {"supported": False, "reason": "not supported"}


@pytest.fixture
def client(db, enqueued, registry):
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def notes(db):
    resource = make_resource(
        db,
        locator="/notes",
        kind="file",
        items=[
            {
                "path": "lecture-04.md",
                "title": "Stacks",
                "content": L4,
                "tags": ["personal-notes"],
                "meta": {"lecture_number": 4},
            },
            {
                "path": "lecture-05.md",
                "title": "Queues",
                "content": L5,
                "tags": ["slides"],
                "meta": {"lecture_number": 5},
            },
        ],
    )
    return {i.path: i for i in resource.items}


def _questions(notes):
    s4, s5 = notes["lecture-04.md"], notes["lecture-05.md"]
    return [
        {
            "question": "What does push do?",
            "choices": ["adds to top", "removes", "sorts", "copies"],
            "correct_index": 0,
            "topic": "stacks",
            "source_refs": [
                {"resource_item_id": s4.id, "excerpt": "push adds to the top"}
            ],
        },
        {
            "question": "What does dequeue do?",
            "choices": ["adds", "removes the front", "sorts", "peeks"],
            "correct_index": 1,
            "topic": "queues",
            "source_refs": [
                {"resource_item_id": s5.id, "excerpt": "dequeue removes the front"}
            ],
        },
    ]


def _llm(notes, count=2, judge=JUDGE_OK, **parsed):
    return FakeLlm(
        {
            "_ParsedRequest": {
                "scope": parsed.get("scope", "lectures 4-5"),
                "count": count,
                "format": parsed.get("format", "multiple_choice"),
                "filter": parsed.get("filter", {}),
                "how_resolved": "test",
            },
            "_Questions": {"questions": _questions(notes)[:count]},
            "_JudgeResponse": judge,
        }
    )


def _start_and_run(client, db, llm, text="Quiz me on lectures 4 and 5, 2 questions"):
    started = client.post("/api/quiz/runs", json={"text": text})
    assert started.status_code == 202, started.text
    run_id = started.json()["run_id"]
    if started.json()["status"] == "queued":
        orchestrator.execute_run(db, llm, run_id)
    return run_id


# ── Starting and polling ─────────────────────────────────────────────────────


def test_start_queues_a_quiz_run_from_free_text(client, db, notes, enqueued):
    response = client.post("/api/quiz/runs", json={"text": "  quiz me on stacks  "})

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued" and body["questions"] == []
    run = db.get(AgentRun, body["run_id"])
    assert run.agent_id == "quiz_agent"
    assert run.request_payload == {"text": "quiz me on stacks"}
    assert [(q, f) for q, f, _ in enqueued] == [("agents", "run_agent_job")]


@pytest.mark.parametrize("text", ["", "   ", "x" * 1_001])
def test_start_rejects_empty_or_huge_requests(client, notes, text):
    assert client.post("/api/quiz/runs", json={"text": text}).status_code == 422


def test_poll_returns_questions_without_answers(client, db, notes):
    run_id = _start_and_run(client, db, _llm(notes))

    body = client.get(f"/api/quiz/runs/{run_id}").json()
    assert body["status"] == "succeeded"
    assert body["requested"] == 2
    assert body["notice"] is None
    assert [q["question"] for q in body["questions"]] == [
        "What does push do?",
        "What does dequeue do?",
    ]
    for q in body["questions"]:
        assert "correct_index" not in q  # answers stay on the server
        assert q["source_refs"] and q["topic"]


def test_poll_shows_the_no_quiz_notice(client, db, notes):
    llm = _llm(notes, filter={"lecture_from": 12, "lecture_to": 12})
    run_id = _start_and_run(client, db, llm, text="quiz me on lecture 12")

    body = client.get(f"/api/quiz/runs/{run_id}").json()
    assert body["status"] == "succeeded"
    assert body["questions"] == []
    assert body["notice"].startswith("No quiz:")


def test_poll_shows_adjustments(client, db, notes):
    run_id = _start_and_run(client, db, _llm(notes, count=50), text="50 questions")

    body = client.get(f"/api/quiz/runs/{run_id}").json()
    assert body["requested"] == 30
    assert any("capped at 30" in a for a in body["adjustments"])


def test_cached_quiz_serves_the_reused_runs_questions(client, db, notes):
    first = _start_and_run(client, db, _llm(notes))
    again = client.post(
        "/api/quiz/runs", json={"text": "Quiz me on lectures 4 and 5, 2 questions"}
    ).json()

    assert again["from_cache"] is True and again["run_id"] != first
    assert again["status"] == "succeeded"
    assert len(again["questions"]) == 2


def test_unknown_or_non_quiz_run_is_404(client, db, notes):
    other = orchestrator.request_run(db, "deadline_agent", trigger="on_demand")
    assert client.get("/api/quiz/runs/9999").status_code == 404
    assert client.get(f"/api/quiz/runs/{other.id}").status_code == 404


# ── Submitting attempts ──────────────────────────────────────────────────────


def _ids(client, run_id):
    return [
        q["item_id"] for q in client.get(f"/api/quiz/runs/{run_id}").json()["questions"]
    ]


# The agent shuffles multiple-choice options, so tests find answers by text.
_RIGHT_ANSWER = {
    "What does push do?": "adds to top",
    "What does dequeue do?": "removes the front",
}


def _answer_key(questions):
    """[(item_id, right_index, a_wrong_index)] for each question, in order."""
    key = []
    for q in questions:
        right = q["choices"].index(_RIGHT_ANSWER[q["question"]])
        wrong = next(i for i in range(len(q["choices"])) if i != right)
        key.append((q["item_id"], right, wrong))
    return key


def _key(client, run_id):
    return _answer_key(client.get(f"/api/quiz/runs/{run_id}").json()["questions"])


def test_attempt_is_scored_and_persisted(client, db, notes):
    run_id = _start_and_run(client, db, _llm(notes))
    (push, push_right, _), (dequeue, dequeue_right, dequeue_wrong) = _key(
        client, run_id
    )

    response = client.post(
        "/api/quiz/attempts",
        json={
            "run_id": run_id,
            "answers": [
                {"item_id": push, "answer_index": push_right},
                {"item_id": dequeue, "answer_index": dequeue_wrong},
            ],
        },
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["score"] == 1 and body["total"] == 2
    wrong = body["questions"][1]
    assert wrong["is_correct"] is False
    assert wrong["student_answer_index"] == dequeue_wrong
    assert wrong["correct_index"] == dequeue_right
    assert wrong["source_refs"][0]["excerpt"] == "dequeue removes the front"

    attempt = db.get(QuizAttempt, body["id"])
    assert attempt.raw_request == "Quiz me on lectures 4 and 5, 2 questions"
    assert attempt.agent_run_id == run_id
    assert attempt.score == 1 and attempt.completed_at is not None
    assert attempt.resolved_scope["scope"] == "lectures 4-5"
    assert attempt.resolved_scope["requested"] == 2
    rows = db.query(QuizAttemptQuestion).order_by(QuizAttemptQuestion.id).all()
    assert [(r.topic, r.student_answer_index, r.is_correct) for r in rows] == [
        ("stacks", push_right, True),
        ("queues", dequeue_wrong, False),
    ]
    assert rows[0].question_payload["correct_index"] == push_right


def test_unanswered_questions_are_saved_as_incorrect(client, db, notes):
    run_id = _start_and_run(client, db, _llm(notes))
    (push, push_right, _), _ = _key(client, run_id)

    body = client.post(
        "/api/quiz/attempts",
        json={
            "run_id": run_id,
            "answers": [{"item_id": push, "answer_index": push_right}],
        },
    ).json()

    assert body["score"] == 1 and body["total"] == 2
    assert body["questions"][1]["student_answer_index"] is None
    assert body["questions"][1]["is_correct"] is False


def test_attempt_on_a_cached_run_links_the_run_with_the_questions(client, db, notes):
    first = _start_and_run(client, db, _llm(notes))
    cached = client.post(
        "/api/quiz/runs", json={"text": "Quiz me on lectures 4 and 5, 2 questions"}
    ).json()
    (push, push_right, _), (dequeue, dequeue_right, _) = _answer_key(
        cached["questions"]
    )

    body = client.post(
        "/api/quiz/attempts",
        json={
            "run_id": cached["run_id"],
            "answers": [
                {"item_id": push, "answer_index": push_right},
                {"item_id": dequeue, "answer_index": dequeue_right},
            ],
        },
    ).json()

    assert body["score"] == 2
    assert db.get(QuizAttempt, body["id"]).agent_run_id == first


def test_every_attempt_is_kept(client, db, notes):
    run_id = _start_and_run(client, db, _llm(notes))
    (push, push_right, push_wrong), _ = _key(client, run_id)
    for answer in (push_right, push_wrong):
        client.post(
            "/api/quiz/attempts",
            json={
                "run_id": run_id,
                "answers": [{"item_id": push, "answer_index": answer}],
            },
        )

    history = client.get("/api/quiz/attempts").json()
    assert [h["score"] for h in history] == [0, 1]  # newest first
    assert all(h["total"] == 2 for h in history)
    detail = client.get(f"/api/quiz/attempts/{history[1]['id']}").json()
    assert detail["questions"][0]["is_correct"] is True


@pytest.mark.parametrize(
    "answers",
    [
        [{"item_id": 99999, "answer_index": 0}],  # not in this quiz
        [{"item_id": "FIRST", "answer_index": 7}],  # not a choice
        [{"item_id": "FIRST", "answer_index": -1}],
        [
            {"item_id": "FIRST", "answer_index": 0},
            {"item_id": "FIRST", "answer_index": 1},
        ],  # answered twice
    ],
)
def test_bad_answers_are_rejected_and_nothing_is_saved(client, db, notes, answers):
    run_id = _start_and_run(client, db, _llm(notes))
    first = _ids(client, run_id)[0]
    answers = [
        {**a, "item_id": first if a["item_id"] == "FIRST" else a["item_id"]}
        for a in answers
    ]

    response = client.post(
        "/api/quiz/attempts", json={"run_id": run_id, "answers": answers}
    )

    assert response.status_code == 422
    assert db.query(QuizAttempt).count() == 0


def test_dropped_questions_cannot_be_answered(client, db, notes):
    # in-agent check passes both; the harness drops both → nothing to answer
    llm = _llm(notes, judge=[JUDGE_OK, JUDGE_OK, JUDGE_NO])
    run_id = _start_and_run(client, db, llm)
    dropped = db.get(AgentRun, run_id).items[0].id

    response = client.post(
        "/api/quiz/attempts",
        json={"run_id": run_id, "answers": [{"item_id": dropped, "answer_index": 0}]},
    )
    assert response.status_code == 409
    assert (
        client.get(f"/api/quiz/runs/{run_id}").json()["notice"].startswith("No quiz:")
    )


def test_unfinished_quiz_cannot_be_submitted(client, db, notes):
    started = client.post("/api/quiz/runs", json={"text": "quiz me"}).json()
    response = client.post(
        "/api/quiz/attempts", json={"run_id": started["run_id"], "answers": []}
    )
    assert response.status_code == 409


def test_unknown_attempt_is_404(client):
    assert client.get("/api/quiz/attempts/12345").status_code == 404
