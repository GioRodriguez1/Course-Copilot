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

import json
import logging
from dataclasses import dataclass, field

from app.core.manifest import AgentContext
from app.core.tools import ToolRefused, ToolSpec
from app.core.untrusted import UNTRUSTED_NOTICE, wrap_untrusted
from app.models import ToolCall

logger = logging.getLogger(__name__)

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

    Beyond the contract, this implementation also:
    - checks each allowed call's args against the tool's JSON Schema
      (object, required properties, basic types) before the handler sees
      them — a mismatch is `refused`; undeclared properties are dropped;
    - records calls requested past the budget in the same model turn as
      `refused` (not run), so every requested call is in the trace;
    - clamps `max_steps` to HARD_MAX_STEPS, so no agent can lift the cap;
    - sends tool results back inside `wrap_untrusted` (file names, file
      contents and commit messages are resource text) and adds
      UNTRUSTED_NOTICE to the prompt if the agent didn't;
    - commits each ToolCall row as it is written: execute_run rolls the
      session back when an agent fails, and the trace must survive that.
    """
    llm = ctx.llm
    if llm is None:
        raise ValueError("run_tool_loop needs ctx.llm (the run's bound LLM handle)")
    budget = max(0, min(int(max_steps), HARD_MAX_STEPS))

    allowed = set(ctx.allowed_tools)
    runnable: dict[str, ToolSpec] = {}
    for tool in tools:
        if tool.name in allowed and tool.name not in runnable:
            runnable[tool.name] = tool
    declarations = [tool.declaration() for tool in runnable.values()]

    if UNTRUSTED_NOTICE not in prompt:
        prompt = f"{UNTRUSTED_NOTICE}\n\n{prompt}"
    messages: list[dict] = [{"role": "user", "text": prompt}]
    calls: list[ToolCallRecord] = []

    while True:
        if len(calls) >= budget:
            return ToolLoopResult(text="", calls=calls, stopped="step_limit")

        turn = llm.generate_with_tools(messages, declarations)
        requested = list(turn.function_calls or [])
        if not requested:
            return ToolLoopResult(text=turn.text or "", calls=calls, stopped="answered")

        messages.append(
            {"role": "model", "text": turn.text or "", "function_calls": requested}
        )
        for call in requested:
            step = len(calls) + 1
            name = call.name if isinstance(call.name, str) else repr(call.name)
            args = call.args
            if step > budget:
                # Asked for in the same turn as the last allowed call: not
                # run, but recorded — every requested call is in the trace.
                record = ToolCallRecord(
                    step=step,
                    name=name,
                    args=_as_dict(args),
                    status="refused",
                    error=f"step budget of {budget} tool calls exhausted; not run",
                )
                _persist(llm, record)
                calls.append(record)
                continue

            record = _run_one(runnable, step, name, args)
            _persist(llm, record)
            calls.append(record)
            messages.append(
                {
                    "role": "tool",
                    "name": name[:MAX_NAME_CHARS],
                    "response": _reply(record),
                }
            )


# --- helpers -------------------------------------------------------------------

HARD_MAX_STEPS = 50
MAX_NAME_CHARS = 128  # tool_calls.name is String(128)
MAX_STORED_ARGS_CHARS = 2_000
MAX_PREVIEW_CHARS = 300

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
    "number": (int, float),
    "integer": (int, float),
    "null": (type(None),),
}


def _run_one(
    runnable: dict[str, ToolSpec], step: int, name: str, args: object
) -> ToolCallRecord:
    """Check and run one requested call; never raises."""
    stored_args = _as_dict(args)
    tool = runnable.get(name)
    if tool is None:
        return ToolCallRecord(
            step=step,
            name=name,
            args=stored_args,
            status="not_allowed",
            error=f"tool {_short(name)!r} is not available to this agent; "
            f"available tools: {sorted(runnable) or 'none'}",
        )
    try:
        clean_args = _check_args(tool, args)
        result = tool.handler(clean_args)
    except ToolRefused as exc:
        return ToolCallRecord(
            step=step, name=name, args=stored_args, status="refused", error=str(exc)
        )
    except Exception as exc:
        # The exception text may hold internals (paths, command output); the
        # model and the UI get only its type. Details go to the server log.
        logger.warning("tool %s failed at step %s", name, step, exc_info=True)
        return ToolCallRecord(
            step=step,
            name=name,
            args=stored_args,
            status="error",
            error=f"the tool failed with an internal error ({type(exc).__name__})",
        )
    if not isinstance(result, dict):
        result = {"result": result}
    return ToolCallRecord(
        step=step, name=name, args=stored_args, status="ok", result=result
    )


def _check_args(tool: ToolSpec, args: object) -> dict:
    """Validate `args` against the tool's JSON Schema (the parts the repo
    tools use: object, required, property types). Undeclared properties are
    dropped. Raises ToolRefused with a reason the model can act on."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        raise ToolRefused("arguments must be a JSON object")
    schema = tool.parameters or {}
    properties: dict = schema.get("properties", {}) or {}
    for required in schema.get("required", []) or []:
        if required not in args:
            raise ToolRefused(f"missing required argument {required!r}")
    clean: dict = {}
    for key, value in args.items():
        spec = properties.get(key)
        if spec is None:
            continue  # undeclared: never reaches the handler
        expected = spec.get("type")
        if expected and not _matches_type(value, expected):
            raise ToolRefused(
                f"argument {_short(str(key))!r} must be of type {expected}"
            )
        clean[key] = value
    return clean


def _matches_type(value: object, expected: str | list) -> bool:
    if isinstance(expected, list):
        return any(_matches_type(value, e) for e in expected)
    kinds = _JSON_TYPES.get(expected)
    if kinds is None:
        return True  # a schema keyword we don't check
    if isinstance(value, bool) and expected not in ("boolean",):
        return False  # bool is an int subclass in Python, not in JSON
    if expected == "integer" and isinstance(value, float):
        return value.is_integer()  # Gemini sends every number as a float
    return isinstance(value, kinds)


def _reply(record: ToolCallRecord) -> dict:
    """The tool response the model sees."""
    if record.status == "ok":
        payload = json.dumps(record.result, ensure_ascii=False, default=str)
        return {
            "status": "ok",
            "result": wrap_untrusted(payload, source=f"{record.name} tool result"),
        }
    return {"status": record.status, "error": record.error}


def _persist(llm, record: ToolCallRecord) -> None:
    """Write and commit one trace row (bounded so a hostile model can't
    overflow a column or bloat the table)."""
    if record.status == "ok":
        preview = json.dumps(record.result, ensure_ascii=False, default=str)
    else:
        preview = record.error or ""
    llm.db.add(
        ToolCall(
            agent_run_id=llm.agent_run_id,
            step=record.step,
            name=record.name[:MAX_NAME_CHARS],
            args=_bounded(record.args),
            status=record.status,
            result_preview=_short(preview, MAX_PREVIEW_CHARS),
        )
    )
    llm.db.commit()


def _as_dict(args: object) -> dict:
    if args is None:
        return {}
    if isinstance(args, dict):
        return args
    return {"_raw": _short(repr(args), MAX_STORED_ARGS_CHARS)}


def _bounded(args: dict) -> dict:
    """JSON-safe args, truncated if large."""
    try:
        text = json.dumps(args, ensure_ascii=False)
    except (TypeError, ValueError):
        return {"_raw": _short(repr(args), MAX_STORED_ARGS_CHARS)}
    if len(text) > MAX_STORED_ARGS_CHARS:
        return {"_truncated": _short(text, MAX_STORED_ARGS_CHARS)}
    return args


def _short(text: str, limit: int = 100) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
