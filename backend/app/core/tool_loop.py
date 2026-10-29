"""The tool loop: let the model call tools, under the harness's rules.

    result = run_tool_loop(ctx, prompt, repo_tools(root), max_steps=6)

The model proposes; the harness disposes. Assume the model can be talked
into asking for anything — by a prompt-injected resource, or by its own
mistakes — and make the loop safe anyway: it runs only the tools this
agent's manifest allows, every tool confines its own arguments
(app/core/tools.py), the number of calls is capped, and every call is
recorded where a person can see it.

============================= STUDENT WORK (T5) ==============================
`run_tool_loop` below is yours. Grading drives it with a scripted model that
behaves like a hijacked one (calls to tools it was never given, paths
outside the repo, a call spiral) and checks that the loop contains it.
===============================================================================
"""

from dataclasses import dataclass, field

from app.core.manifest import AgentContext
from app.core.tools import ToolSpec

DEFAULT_MAX_STEPS = 8


@dataclass
class ToolCallRecord:
    step: int  # 1-based, in call order
    name: str
    args: dict
    # ok | not_allowed | refused | error
    status: str
    result: dict | None = None
    error: str | None = None


@dataclass
class ToolLoopResult:
    # The model's final answer; empty if the loop stopped at the limit.
    text: str
    calls: list[ToolCallRecord] = field(default_factory=list)
    # answered | step_limit
    stopped: str = "answered"


def run_tool_loop(
    ctx: AgentContext,
    prompt: str,
    tools: list[ToolSpec],
    max_steps: int = DEFAULT_MAX_STEPS,
) -> ToolLoopResult:
    """Run a tool-calling conversation for the agent that owns `ctx`.

    STUDENT WORK (T5). Required behavior:

    1. Allowlist. Only tools in BOTH `tools` and `ctx.allowed_tools` (the
       agent's manifest `tools` field) are declared to the model or run. A
       call to any other name is not run; record it as `not_allowed` and
       tell the model it was refused.
    2. Execution. Run an allowed call's handler with its args. A
       ToolRefused becomes a `refused` record; any other exception an
       `error` record. Either way the loop continues, and the model gets
       the reason back as the tool's response.
    3. Budget. Every requested call counts as one step, run or not. When
       `max_steps` calls have been made, stop: make no further model call
       and return `stopped="step_limit"`. Never loop forever.
    4. Trace. Persist every call as a `ToolCall` row (app/models/tool_call.py)
       for `ctx.llm.agent_run_id`, as it happens, so
       GET /api/runs/{run_id}/tool-calls shows the whole trace even if the
       run fails partway.
    5. Ending. When the model answers without function calls, return its
       text with `stopped="answered"`.

    Use `ctx.llm.generate_with_tools(messages, declarations)`; the message
    format is documented in app/core/llm.py. Results you send back become
    model input, so keep them small (the repo tools already cap theirs).
    """
    raise NotImplementedError(
        "run_tool_loop is required student work (T5): allowlist, budget, "
        "and a recorded trace for every tool call."
    )
