"""How a tool-calling conversation is converted for Gemini (llm._to_sdk_contents).

Found running the Repo Progress agent against real Gemini: the model asked
for two tools in one turn, and the API rejected the next request twice:
  1. "the number of function response parts [must equal] the number of
     function call parts" (each result was sent as its own content), and
  2. "Function call is missing a thought_signature" (the token Gemini
     attaches to each call was dropped).
"""

from app.core.llm import FunctionCall, _to_sdk_contents

SIG_A = b"signature-a"
SIG_B = b"signature-b"


def _parallel_turn():
    return [
        {"role": "user", "text": "inspect the repo"},
        {
            "role": "model",
            "text": "",
            "function_calls": [
                FunctionCall(name="list_files", args={}, thought_signature=SIG_A),
                FunctionCall(name="git_log", args={"n": 5}, thought_signature=SIG_B),
            ],
        },
        {"role": "tool", "name": "list_files", "response": {"files": ["README"]}},
        {"role": "tool", "name": "git_log", "response": {"commits": []}},
    ]


def test_parallel_call_responses_share_one_content():
    contents = _to_sdk_contents(_parallel_turn())

    assert [c.role for c in contents] == ["user", "model", "user"]
    calls, responses = contents[1].parts, contents[2].parts
    assert len(responses) == len(calls) == 2
    assert [p.function_response.name for p in responses] == ["list_files", "git_log"]


def test_thought_signatures_are_sent_back_with_their_calls():
    contents = _to_sdk_contents(_parallel_turn())

    calls = contents[1].parts
    assert [(p.function_call.name, p.thought_signature) for p in calls] == [
        ("list_files", SIG_A),
        ("git_log", SIG_B),
    ]


def test_responses_to_separate_turns_stay_separate():
    messages = _parallel_turn()[:3] + [
        {
            "role": "model",
            "text": "",
            "function_calls": [FunctionCall(name="read_file", args={"path": "x"})],
        },
        {"role": "tool", "name": "read_file", "response": {"content": ""}},
    ]
    contents = _to_sdk_contents(messages)

    assert [c.role for c in contents] == ["user", "model", "user", "model", "user"]
    assert len(contents[2].parts) == 1 and len(contents[4].parts) == 1
    # a call without a signature (fakes, other models) still converts
    assert contents[3].parts[0].thought_signature is None


def test_a_user_message_after_tool_results_is_not_merged_into_them():
    messages = _parallel_turn() + [{"role": "user", "text": "now summarize"}]
    contents = _to_sdk_contents(messages)

    assert len(contents[2].parts) == 2
    assert contents[3].parts[0].text == "now summarize"
