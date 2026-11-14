"""The generic grounding verifier and its default retry-once policy."""

import pytest

from app.core.archetypes import validate_payload
from app.core.verifier import DEFAULT_POLICY, verify_item
from tests.conftest import FakeLlm, make_resource


def _payload(item_id: int, excerpt: str) -> dict:
    return {
        "date": "2026-11-17",
        "title": "P4 due",
        "description": "due at 11:59 PM",
        "source_refs": [{"resource_item_id": item_id, "excerpt": excerpt}],
    }


def _resource(db):
    return make_resource(
        db,
        locator="https://example.edu/schedule.html",
        items=[
            {
                "title": "Schedule",
                "content": "P4 due Tuesday, November 17 at 11:59 PM.",
                "tags": ["schedule"],
            }
        ],
    )


def test_supported_item_verifies_first_try(db):
    item = _resource(db).items[0]
    llm = FakeLlm({"_JudgeResponse": {"supported": True, "reason": "ok"}})
    verdict = verify_item(db, llm, _payload(item.id, "November 17"), agent_run_id=None)
    assert verdict.status == "verified"
    assert verdict.attempts == 1


def test_noisy_judge_gets_one_retry(db):
    item = _resource(db).items[0]
    llm = FakeLlm(
        {
            "_JudgeResponse": [
                {"supported": False, "reason": "flaky first judgment"},
                {"supported": True, "reason": "supported after all"},
            ]
        }
    )
    verdict = verify_item(db, llm, _payload(item.id, "November 17"), agent_run_id=None)
    assert verdict.status == "verified"
    assert verdict.attempts == 2


def test_unsupported_item_dropped_and_disclosed(db):
    item = _resource(db).items[0]
    llm = FakeLlm(
        {"_JudgeResponse": {"supported": False, "reason": "date not in source"}}
    )
    verdict = verify_item(db, llm, _payload(item.id, "December 25"), agent_run_id=None)
    assert verdict.status == "dropped"
    assert verdict.attempts == DEFAULT_POLICY.max_attempts
    assert "date not in source" in verdict.note


def test_dangling_citation_dropped_without_retry(db):
    _resource(db)
    llm = FakeLlm({"_JudgeResponse": {"supported": True, "reason": "unreachable"}})
    verdict = verify_item(db, llm, _payload(999_999, "x"), agent_run_id=None)
    assert verdict.status == "dropped"
    assert verdict.attempts == 0
    assert llm.calls == []  # deterministic failure — no LLM spend


def test_judge_prompt_flags_excerpt_not_found_verbatim(db):
    item = _resource(db).items[0]
    llm = FakeLlm({"_JudgeResponse": {"supported": True, "reason": "ok"}})
    verify_item(db, llm, _payload(item.id, "totally absent text"), agent_run_id=None)
    assert "excerpt verbatim-present in source: NO" in llm.calls[0]["prompt"]


def test_one_dangling_citation_among_valid_ones_drops_the_item(db):
    """A real citation can't launder a fabricated one riding along with it."""
    item = _resource(db).items[0]
    payload = _payload(item.id, "November 17")
    payload["source_refs"].append({"resource_item_id": 999_999, "excerpt": "x"})
    llm = FakeLlm({"_JudgeResponse": {"supported": True, "reason": "unreachable"}})
    verdict = verify_item(db, llm, payload, agent_run_id=None)
    assert verdict.status == "dropped"
    assert "999999" in verdict.note
    assert llm.calls == []


def test_excerpt_match_ignores_case_and_whitespace_only(db):
    item = _resource(db).items[0]
    llm = FakeLlm({"_JudgeResponse": {"supported": True, "reason": "ok"}})
    verify_item(
        db, llm, _payload(item.id, "  november\n17   AT 11:59 pm "), agent_run_id=None
    )
    assert "excerpt verbatim-present in source: yes" in llm.calls[0]["prompt"]
    # A near-miss (different digits) is not treated as present.
    verify_item(db, llm, _payload(item.id, "November 18"), agent_run_id=None)
    assert "excerpt verbatim-present in source: NO" in llm.calls[1]["prompt"]


def test_structured_evidence_reaches_the_judge(db):
    item = _resource(db).items[0]
    payload = {
        "label": "P4",
        "state": "on_track",
        "detail": "tests pass",
        "source_refs": [
            {"resource_item_id": item.id, "evidence": {"head_commit": "acb3df63"}}
        ],
    }
    llm = FakeLlm({"_JudgeResponse": {"supported": True, "reason": "ok"}})
    assert verify_item(db, llm, payload, agent_run_id=None).status == "verified"
    assert 'structured evidence: {"head_commit": "acb3df63"}' in llm.calls[0]["prompt"]


@pytest.mark.parametrize(
    "ref",
    [
        {"resource_item_id": 1},  # neither excerpt nor evidence
        {"resource_item_id": 1, "excerpt": ""},
        {"resource_item_id": 1, "excerpt": "x", "verified": True},  # extra key
        {"resource_item_id": "1; DROP TABLE", "excerpt": "x"},
    ],
)
def test_malformed_source_refs_never_reach_the_verifier(ref):
    """Structural validation runs before verification; an item can't mark
    its own citation as verified or smuggle in a non-integer id."""
    with pytest.raises(ValueError):
        validate_payload(
            "timeline_item",
            {
                "date": "2026-11-17",
                "title": "t",
                "description": "d",
                "source_refs": [ref],
            },
        )
