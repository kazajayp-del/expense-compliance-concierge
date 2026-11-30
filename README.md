# Expense Compliance Concierge

> A multi-agent **Google ADK** application that helps employees of a *fictional* company
> (Northwind Analytics) check travel & expense (T&E) policy, review receipts, and file
> expense reports — with human approval for high-value submissions.
>
> **Training project for the "AI in 5 Days" (GEAP L200) course. Everything here is
> synthetic: no real company, people, data, systems, or credentials.**

## The problem

Employees waste time guessing whether an expense is in policy, finance teams reject
reports after the fact, and the rules differ by country and category. A chatbot that
"sounds right" is not enough — it has to be *correct*, *auditable*, and *safe to let
loose on a finance system*.

## The solution

A **Coordinator** agent that routes to specialists, backed by deterministic tools for
anything involving money, with guardrails, persistent memory, tracing, an eval suite
and infrastructure-as-code — i.e. a prototype built the way it would need to be built
to reach production.

```mermaid
flowchart LR
    U[Employee] -->|question / receipt / submit| C[expense_coordinator<br/>Coordinator · Gemini Pro]
    C -->|policy question| P[policy_checker<br/>Gemini Flash]
    C -->|pasted receipt| S[receipt_review_pipeline<br/>Sequential]
    S --> E[receipt_extractor<br/>Flash] --> P2[policy_checker] --> W[summary_writer<br/>Flash-Lite]
    C -->|file / ticket| SA[submission_agent<br/>Flash]
    P --> T1[(lookup_expense_policy_rule)]
    P --> T2[(calculate_reimbursable_amount)]
    SA --> T3[(submit_expense_report_for_approval<br/>🔒 HITL ≥ $500)]
    SA --> T4[(create_policy_exception_request)]
    subgraph Plugins (app-wide)
      G[GuardrailPlugin] ~~~ O[ObservabilityPlugin] ~~~ M[MemoryConsolidationPlugin]
    end
    subgraph Services
      SS[(Sessions: Agent Engine / SQL)] ~~~ MB[(Memory Bank)] ~~~ OT[(OpenTelemetry → Cloud Trace)]
    end
```

## Repository map

```
expense_concierge/
  agent.py                      # Coordinator + specialists + Sequential pipeline, HITL-wrapped tool
  config.py                     # Model routing table, Secret Manager resolution, settings
  schemas.py                    # Pydantic input/output schemas for every tool and agent
  data/expense_policy.json      # Synthetic T&E policy
  tools/policy_tools.py         # Read-only tools (docstrings, strict schemas, guided errors)
  tools/submission_tools.py     # Side-effecting tools, HITL predicate, intent/outcome logs
  tools/errors.py               # Guided-error envelope
  plugins/guardrail_plugin.py   # Injection screening, tool policy, LLM self-eval
  plugins/observability_plugin.py # JSON logs, intent-vs-outcome, OTel spans
  plugins/pii_redaction.py      # Regex + Cloud DLP redaction
  memory/services.py            # Persistent sessions, Memory Bank, compaction, async consolidation
  observability/logging_config.py # Structured JSON logging
  observability/tracing.py      # OpenTelemetry provider + Cloud Trace exporter
main.py                         # Builds the App/Runner with all plugins; CLI entry point
evals/                          # Golden dataset + regression harness
tests/                          # Unit tests (tools, HITL predicate, PII)
infra/terraform/                # IaC: APIs, SA, Secret Manager, Agent Engine, bucket
deploy/deploy_agent_engine.sh   # `adk deploy agent_engine`
.github/workflows/ci.yml        # Lint, secret scan, tests, evals, terraform validate, deploy gate
```

## Rubric → code map

| Rubric criterion | Where the evidence lives |
|---|---|
| **Tool & Interface Design** | |
| Comprehensive tool docstrings | `tools/policy_tools.py`, `tools/submission_tools.py` — every tool documents purpose, args, returns, when to use |
| Descriptive naming | `lookup_expense_policy_rule`, `calculate_reimbursable_amount`, `submit_expense_report_for_approval`, `create_policy_exception_request` |
| Explicit JSON schemas | `schemas.py` — Pydantic models validate every tool input; `output_schema=` on `receipt_extractor` and `policy_checker` in `agent.py` |
| Guided error handling | `tools/errors.py` (`ToolError.recovery_instructions`), used in all tools; `ObservabilityPlugin.on_tool_error_callback` converts exceptions too |
| **Context & Memory** | |
| Robust system instructions | `agent.py` — per-agent constitutions + shared `_GLOBAL_RULES` via `global_instruction` |
| History compaction | `memory/services.py::build_compaction_config` — ADK `EventsCompactionConfig` (interval + token threshold + overlap, Flash-Lite summariser); `preload_memory` tool for selective recall |
| Persistent session state | `memory/services.py::build_session_service` — `VertexAiSessionService` (prod) / `DatabaseSessionService` (SQL); `tool_context.state[...]` written by tools |
| Async memory operations | `memory/services.py::MemoryConsolidationPlugin` — `asyncio.create_task` in `after_run_callback`, bounded in-flight set, `drain()` on shutdown |
| **Orchestration & Logic** | |
| Multi-agent patterns | `agent.py` — Coordinator (`expense_coordinator` + `sub_agents`) and Sequential (`receipt_review_pipeline`) |
| Strategic model routing | `config.py::ModelRouting` — Pro for planning, Flash for extraction/policy, Flash-Lite for summarising/judging |
| Guardrails & policy plugins | `plugins/guardrail_plugin.py` — deterministic input screen, tool allow-lists/ceilings, state-based refusal, Gemini-as-judge self-eval |
| Human-in-the-loop hooks | `agent.py::submit_tool = FunctionTool(..., require_confirmation=should_require_human_confirmation)`; code-level re-check in `submit_expense_report_for_approval` |
| **Observability & Tracing** | |
| Structured JSON logging | `observability/logging_config.py::JsonFormatter`; all modules use `logging` with `extra={...}` |
| Intent vs. outcome capture | `plugins/observability_plugin.py` — `tool_intent` (before) and `tool_outcome` (after) joined by `tool_call_id`; also inside `tools/submission_tools.py` |
| Distributed tracing | `observability/tracing.py` (TracerProvider + Cloud Trace exporter) and `ObservabilityPlugin` spans `llm.call` / `tool.<name>` nested in ADK's invocation span |
| PII redaction | `plugins/pii_redaction.py` — regex + optional Cloud DLP; applied to logs (`ObservabilityPlugin`) and before memory writes (`MemoryConsolidationPlugin`) |
| **Infrastructure & CI/CD** | |
| Automated evaluation suites | `evals/golden_dataset.json` + `evals/test_golden_eval.py` (deterministic layer always; E2E behavioural layer gated in CI) |
| Infrastructure as code | `infra/terraform/*.tf` — APIs, least-privilege SA, Secret Manager, Agent Engine, staging bucket; `deploy/deploy_agent_engine.sh` uses the ADK CLI |
| Secure secret management | `config.py::get_secret` → Secret Manager first, env fallback; `.env.example` only; CI secret-scan step; Terraform creates secret containers, never values |

## Run it locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # put a Gemini API key in GOOGLE_API_KEY
export $(grep -v '^#' .env | xargs)

python main.py "Two days of meals in Austin, 190 USD total with receipts."
# or the ADK dev UI (shows traces, state, and the HITL confirmation prompt):
adk web .
```

Example conversation:

```
You : Two days of meals in Austin, 190 USD total with receipts.
Agent: 150.00 USD is reimbursable; 40.00 USD is over the 2-day meals limit (75.00 USD/day).
       Manager approval is required above 150.00 USD. Want me to file it or open a policy exception?
You : File it. EMP-00042, CC-310, client workshop prep.
Agent: Report total 190.00 USD for EMP-00042 / CC-310 — shall I submit?
You : yes
Agent: Submitted as EXP-7A3F9C21 (pending manager approval). Your manager will review within 2 business days.
```

Submissions of **≥ 500 USD** pause for the ADK confirmation prompt before anything is filed.

## Tests & evals

```bash
pytest tests -q            # unit tests (no network)
pytest evals -q            # golden-dataset regression (deterministic layer)
RUN_E2E_EVALS=1 pytest evals -q   # full multi-agent behavioural evals (needs credentials)
```

## Deploy

```bash
cd infra/terraform && terraform init && terraform apply -var="project_id=<sandbox-project>"
printf '%s' "$GOOGLE_API_KEY" | gcloud secrets versions add GOOGLE_API_KEY --data-file=-
cd ../.. && GOOGLE_CLOUD_PROJECT=<sandbox-project> ./deploy/deploy_agent_engine.sh
```

`AGENT_ENGINE_ID` (Terraform output) switches sessions and long-term memory to Vertex AI
Agent Engine Sessions + Memory Bank; `ENABLE_CLOUD_TRACE=true` ships spans to Cloud Trace.

## Design notes (what I'd tell a customer)

* **Money never flows through the LLM.** Limits and arithmetic come from deterministic
  tools; the model only decides *which* tool to call and how to explain the result.
* **Autonomy is deliberately low.** Reads are free; writes ask; big writes stop for a human.
* **Quality is measured, not assumed.** The golden dataset is the go/no-go gate in CI; a
  thumbs-down in production should become a new case in it.
* **Security is layered.** Deterministic guardrails outside the model, an LLM judge inside
  it, least-privilege identity for the runtime, secrets injected — never committed.

## License

Apache-2.0. Synthetic training project; no affiliation with any real company.
