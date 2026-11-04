# Custom Agent: Rubber Duck Study Assistant

## What it does and for whom

For a student checking whether they really understand a topic. They pick a
lecture or type a topic, then explain it in their own words. The agent checks
the explanation against their course materials and marks each point
**correct**, **missing** or a **misconception**. For each gap it gives a
**hint question** instead of the answer. The student revises until they
**reveal** the correct point and its cited excerpt, then the agent offers the
**next topic** in slide order (e.g. stacks → queues).

It is not a variant of an existing agent. The Quiz agent asks the student
questions and grades fixed answers; this agent evaluates an open-ended
explanation the student writes.

## Manifest

```python
MANIFEST = AgentManifest(
    agent_id="rubber_duck_agent",
    display_name="Rubber Duck",
    description="Checks a student's explanation of a topic against their course "
                "materials, with cited hints, and suggests the next topic in lecture order.",
    required_resource_tags=["slides", "personal-notes", "reading"],
    optional_upstream_agents=[],
    output_archetype="status_item",
    trigger="on_demand",
    cacheable=True,
    dashboard_widget=False,
    tools=[],
)
```

One module in `backend/app/agents/`, no harness changes. The page picks a
mode through the request payload (`ctx.request`):

- **`outline`** (`{"mode": "outline", "lecture": 5}`): the lecture's topics
  in slide order, one item each.
- **`evaluate`** (`{"mode": "evaluate", "concept": …, "explanation": …}`): up
  to 6 feedback items, with extra fields `state`, `hint` and `student_quote`.

## Why its output is groundable

Every item cites a verbatim course excerpt and goes through the shipped
verifier unchanged. Student text reaches the model only through
`wrap_untrusted`.

| Part of an item | Checked by |
|---|---|
| `detail` (what the course says) and `hint` | the shipped verifier, against the cited excerpt |
| The student's quote really is in their explanation | agent code (lenient text match) |
| The `correct` / `misconception` / `missing` label | a second, separate LLM check in the agent; disagreements are dropped |
| Topic order | agent code, from where each excerpt appears in the slides |

Claims the materials neither support nor contradict get no item. The page
marks those parts of the explanation as "not checked against your
materials." Empty or partly dropped results are shown honestly ("not covered
in your materials", "4 of 6 points could be verified"), never padded.

## UI surface

A dedicated **Rubber Duck** page: lecture picker + topic search bar →
Explain → hints → Revise and re-check → Reveal (with citation chip) →
"Explain *queues* next?". It uses the existing run and output API, one run
at a time.

## Considered and rejected

- **Free-form chat tutor:** its answers can't be cited or verified.
- **Hint-only feedback:** a bare question asserts nothing checkable, so each
  hint is paired with a cited statement.
- **LLM-decided topic order:** unverifiable, so code orders topics by where
  they appear in the slides.
- **Glossary, weak-topic finder:** viable, but they mostly display
  information. Explaining a topic yourself is an active study method no
  other agent covers.
