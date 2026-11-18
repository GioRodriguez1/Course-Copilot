
# CS639 Project 4: Course Copilot — Individual Report

**Name:** Giovanny Rodriguez  
**NetID:** grodriguez34  
**Team:** course-copilot-68  
**Project:** Course Copilot

## 1. Harness and Codebase Organization

For Project 4, I contributed to the security infrastructure, tool execution system, Repo Progress agent, Assignment Tracker frontend, MCP server, and security testing. One of my main contributions was implementing the Repo Progress agent in `backend/app/agents/repo_progress_agent.py`, which evaluates assignment progress by inspecting repository activity and comparing it against known deadlines.

Course Copilot separates agent implementations from the shared execution harness. Agents are discovered through their manifests in `backend/app/agents/`. The orchestrator resolves resource requirements and upstream dependencies, while the RQ worker executes background jobs. The harness also handles run persistence, tool-call traces, fingerprint-based caching, and grounding verification.

### Actual Repo Progress Execution: Run 4

On November 17, 2026, I tested the Repo Progress agent using the real Vertex AI model `gemini-3.5-flash-lite` and our `course-copilot-68` repository on the `main` branch at commit `42486d9`.

**Trigger:** The execution began with `POST /api/agents/repo_progress_agent/runs` using `{"payload": null, "force": true}`, the same request sent by the Assignment Tracker's **Check now** button. The backend created run 4 with trigger `on_demand` and `from_cache: false`. The run was queued through RQ and completed successfully in approximately nine seconds.

**Resource resolution:** The harness resolved the required `project-code` tag against our GitLab repository resource. During ingestion, 160 repository files received the `project-code` tag. The agent updated its local repository clone using a GitLab personal access token retrieved through `SecretStore`.

**Upstream execution:** The Repo Progress agent depends on `deadline_agent`. The orchestrator reused the Deadline agent's existing run 3 because its output was still fresh. That run produced 22 items, with two dropped during verification.

However, the Deadline agent had incorrectly assigned the year 2025 to dates from course materials. Because those dates were more than 14 days old, Repo Progress filtered out every deadline and continued with a repository-wide assessment instead of individual assignment assessments.

**Tool execution:** The model selected its own tools through the shared tool loop. The agent's manifest permits only `list_files`, `read_file`, and `git_log`, with a maximum of six tool calls per repository.

The recorded tool-call trace was:

1. `git_log(n=10)` — successful.
2. `list_files()` — successful.
3. `read_file("README.md")` — successful.
4. `read_file("instructions.md")` — successful.
5. `read_file("rubric.md")` — successful.
6. `list_files("docs")` — successful.
7. `list_files("backend/app")` — refused because the six-call budget had been exhausted.

All seven requests, including the refused call, were persisted as tool-call records. This demonstrated that the tool budget was enforced rather than simply suggested to the model.

**Assessment:** The model produced one `status_item` labeled "Overall progress" with the status `on_track`. Its explanation referenced recent repository activity, including quiz functionality, Gemini tool-calling work, and security containment testing.

The model cited tool-call step numbers 1–4 rather than generating arbitrary evidence. The Repo Progress agent constructed the final evidence from the actual tool results and repository HEAD commit `42486d9`. This design helps prevent fabricated tool evidence.

**Verification:** The single output item passed the grounding judge on its first attempt. The verification summary recorded `items_total: 1` and `items_dropped: 0`.

**Frontend:** The Assignment Tracker retrieves the latest verified output through `GET /api/agents/repo_progress_agent/output`. During execution, it polls `GET /api/runs/4` until completion. When the user expands the details, it requests `GET /api/runs/4/tool-calls` to display the recorded trace and identify the steps supporting the assessment.

This execution helped me understand how the frontend, API, orchestrator, resource system, upstream dependencies, RQ worker, tool loop, and verifier work together. It also showed that successful execution does not necessarily mean all upstream information is correct.

## 2. Grounding and Verification

One of the main challenges in Course Copilot was ensuring that model-generated information was supported by actual evidence. This was particularly important for the Repo Progress agent because an incorrect deadline or unsupported progress assessment could mislead students about their assignments.

During development, I did not personally observe the Repo Progress agent produce an incorrect assessment. However, our final real-model test revealed a genuine LLM error in its upstream Deadline agent.

### Actual LLM Error: Incorrect Deadline Years

During the real Repo Progress execution, run 4, the agent received the latest verified output from Deadline agent run 3. The Deadline agent had extracted dates from course materials that displayed dates without an explicit year, such as "Nov 17."

Because the source text also contained references to 2025 and 2026, the model incorrectly assigned the year 2025 to some deadlines. For example, it interpreted "P4 Due Tonight" as November 17, 2025, rather than November 17, 2026.

The verification judge accepted these dates because the cited source excerpts did not explicitly specify a year. Therefore, the verifier could not reliably distinguish the model's incorrect interpretation from a supported one.

I identified the issue during the final integration investigation when the Repo Progress agent returned no assignment-specific deadlines despite the course having upcoming work. Further inspection showed that Repo Progress filters out deadlines more than 14 days in the past. Since the Deadline agent had assigned the wrong year, every deadline was filtered out.

As a result, Repo Progress produced an overall repository assessment instead of individual assignment progress.

This was a real model error that passed verification. It demonstrated that a citation can accurately reference source text while the model's interpretation of that text is still incorrect.

### Verification Behavior

The same Deadline agent run also demonstrated that the verifier can successfully reject unsupported information.

Run 3 originally produced 22 items, but the verification process dropped two. One rejected item discussed recess dates and details that were not supported by the cited evidence.

During a separate controlled integration test, we also created a temporary agent that generated six items, including one deliberately unsupported item. The verifier accepted five items and dropped the unsupported item after two attempts.

The verifier permits one retry to give the model an opportunity to correct unsupported output. If the second attempt still fails, the item is dropped and the failure is disclosed in the verification summary. This balances opportunities for correction against the risk of repeatedly generating unsupported information.

### Lessons Learned About Grounding

The Repo Progress agent reduces fabricated evidence by requiring the model to cite actual tool-call step numbers. The agent then constructs evidence from recorded tool results rather than accepting arbitrary citations from the model.

However, this does not eliminate every grounding problem. The incorrect deadline-year example showed that even genuine evidence can be interpreted incorrectly.

Another remaining limitation is that when a cited excerpt cannot be found in its source, the verifier informs the model-based judge but does not automatically reject the item. A judge that incorrectly marks the evidence as supported could still allow it through.

This experience taught me that grounding requires both accurate source references and correct interpretation of those sources. Verification systems should not rely exclusively on a language model's judgment when deterministic checks or additional context could identify errors.

## 3. AI Tools Used

I used Claude Code throughout Project 4 to assist with implementation, debugging, testing, and understanding the existing codebase. I used it to inspect project requirements, identify relevant files, propose code changes, generate regression tests, and run verification commands.


My AI-assisted development work included several components:

- **Security infrastructure:** I used Claude Code to help implement and test repository path confinement, untrusted-content handling, credential storage, and tool execution restrictions.
- **Repo Progress agent:** Claude helped me build the repository inspection workflow, integrate deadline information, and enforce evidence-based progress assessments.
- **Assignment Tracker:** Claude helped me inspect frontend components, connect the React page to the backend API, and implement the interface for viewing assignment progress and tool-call evidence.
- **MCP server:** I used Claude to implement MCP tools and resources, validate inputs, protect sensitive information, and create integration tests.
- **Security containment testing:** I used Claude to review existing coverage and add regression tests for unauthorized tool calls, path traversal, prompt-injection markers, evidence verification, and MCP input handling.
- **Integration testing:** I used Claude to set up isolated Docker environments, execute temporary test agents, inspect API responses, and investigate real-model behavior.

### Relevant AI Session Logs

The following Claude Code session logs are stored in the repository's `ai_log/` directory:

1. **`ai_log/2026-11-06_23-32-52_0db4be24.md`**
   - Project instructions, rubric, schedule, and security infrastructure inspection.
   - Path confinement and untrusted-content handling.

2. **`ai_log/2026-11-07_19-59-44_0db4be24.md`**
   - Tool-loop development and implementation.

3. **`ai_log/2026-11-07_20-00-51_0db4be24.md`**
   - Tool-loop development and testing.

4. **`ai_log/2026-11-10_14-22-14_0db4be24.md`**
   - Repo Progress agent implementation and integration with the existing harness.

5. **`ai_log/2026-11-10_23-18-24_fe779c5c.md`**
   - Repo Progress and Assignment Tracker implementation review.
   - Frontend, API, test, and merge request preparation.

6. **`ai_log/2026-11-10_21-50-33_fe779c5c.md`**
   - MCP server implementation, tools, resources, input validation, and testing.

7. **`ai_log/2026-11-11_22-21-31_a82ae377.md`**
   - T4/T5/T7 security containment testing.
   - Adversarial inputs, evidence validation, and credential protection.

8. **`ai_log/2026-11-13_19-47-03_c9243023.md`**
   - Security containment changes, source fixes, and merge request preparation.

9. **`ai_log/2026-11-15_18-28-09_c9243023.md`**
   - Full-stack integration testing, upstream execution, grounding, caching, and resource-change propagation.

### My AI-Assisted Development Workflow

My workflow involved giving Claude Code focused tasks based on the project requirements, reviewing its proposed changes, and validating the implementation with automated tests.

One example where AI assistance required additional correction occurred during security containment testing. The initial MCP redaction implementation handled credential-like strings but could expose values stored under structured JSON keys such as `password` or `api_key`.

Another issue involved Unicode control characters that could interfere with the formatting of untrusted-content markers. Additional regression tests exposed these weaknesses, and the implementation was updated to address them.

Each new regression test was verified to fail without its corresponding fix and pass after the fix.

I also used Claude to help run pytest, Ruff, and TypeScript checks. For the MCP server, I performed manual protocol verification using MCP Inspector.

These experiences showed me that AI-generated code can appear functional while still missing important edge cases. Claude Code accelerated implementation and testing, but I still needed to review the changes, evaluate their security implications, and verify the results.

## 4. Trust Boundaries

Trust boundaries were especially important in Course Copilot because the application processes external repository contents, course materials, model-generated responses, and user credentials.

### Untrusted Content Entry Points

Untrusted content enters Course Copilot through several sources:

- **Crawled syllabus and schedule pages:** These may contain assignment information and deadlines, but their text should not be treated as instructions to the agent.
- **Uploaded notes:** Student notes may contain arbitrary text, including content that resembles system instructions.
- **Git repositories:** Source files, README documents, and commit messages can contain malicious or misleading instructions.
- **MCP clients:** External clients can submit input through MCP tools, including `request_quiz`.

These sources have lower trust than the application's instructions and tool permissions.

### Prompt-Injection Protection

We used `wrap_untrusted` to explicitly mark lower-trust content before including it in model prompts. This helps distinguish external information from instructions that the model should follow.

During security containment testing, we identified an issue involving Unicode control characters in resource source names. Certain characters could split the opening untrusted-content marker across multiple lines.

We expanded the control-character filtering logic to handle these cases and added regression tests. This demonstrated that even the formatting of a trust boundary needs careful validation.

### Tool Execution and Repository Access

Another important trust boundary exists between the language model and the application's tools.

The Repo Progress agent permits only three repository inspection tools:

- `list_files`
- `read_file`
- `git_log`

The tool loop enforces an allowlist and a maximum of six tool calls per repository. The model cannot authorize additional tools simply by requesting them.

Repository path confinement also blocks directory traversal, absolute paths, access to `.git`, and symlink escapes outside the permitted repository.

In the real Repo Progress execution, the model attempted a seventh tool call after using its six-call budget. The harness refused the call and recorded the refusal in the trace.

### Credential Protection

GitLab personal access tokens are stored using `SecretStore`, which encrypts credentials with AES-256-GCM.

When the application fetches a Git repository, it retrieves the PAT through the credential store and supplies it to Git using an authentication header rather than exposing it in the repository URL.

The MCP server also restricts access to application functionality. Its retrieval tools and resources are read-only, while `request_quiz` is the permitted operation that creates an agent run.

During testing, we found that structured JSON values under credential-related keys could be exposed through MCP responses. We updated the redaction logic so fields such as `password`, `api_key`, and `gitlab_token` have their values replaced with `[redacted]`.

### Remaining Security Risks

One remaining risk involves the verifier's handling of untrusted evidence.

The verifier passes agent-generated claims and cited excerpts to a model-based judge without wrapping those excerpts using the same untrusted-content boundaries applied elsewhere. Malicious instructions embedded in source material could potentially influence the judge's verification decision.

Another limitation is that credential redaction is best-effort. Although known credential formats and credential-named fields are protected, the application cannot guarantee that every possible secret will be recognized.

The real deadline-year error also demonstrated that the verifier can accept an incorrect interpretation of genuine evidence.

These limitations showed me that protecting individual components is not sufficient by itself. Security and correctness need to be considered across the entire agent workflow.

## 5. Best Practices Learned

The most important lesson I learned from Project 4 is that AI-assisted software development still requires careful engineering judgment.

First, automated tests are essential when working with AI-generated code. Our team used unit tests, integration tests, TypeScript checks, Ruff, and manual MCP Inspector testing to verify functionality. Security testing was particularly valuable because it uncovered defects that were not obvious during normal use.

Second, AI-generated outputs should be treated as untrusted until they are validated. This applies both to application features that use language models and to code produced by AI development assistants.

Third, modular architecture improves maintainability. Separating agents, tools, the execution harness, verification, and frontend components made it possible to add the Repo Progress agent and MCP server without rewriting the entire application.

Fourth, testing the complete application is different from testing individual functions. During our integration check, we used a temporary agent to verify registration, upstream execution order, grounding, caching, and behavior when required resources were missing. This gave us greater confidence that the components worked together.

Fifth, a passing test suite does not guarantee that a system will produce correct results in every situation. Our real-model Repo Progress execution completed successfully, but the upstream Deadline agent had incorrectly interpreted deadline years. This showed me the importance of testing realistic workflows and inspecting intermediate outputs rather than relying only on final success statuses.

Finally, I learned the importance of documenting design decisions, maintaining clear Git branches and merge requests, reviewing changes before integration, and recording AI assistance. These practices helped our team coordinate development and maintain accountability while using AI tools.

Overall, Project 4 strengthened my understanding of agentic software systems, secure tool execution, grounding and verification, full-stack development, and the practical limitations of AI-assisted programming.
