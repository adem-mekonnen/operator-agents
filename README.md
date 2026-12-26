# Operator Agents — Week 3: Sim Hours Market Week

**An autonomous, policy-governed B2B sales Operator Agent built for the 10 Academy / Sim Hours Market Week simulation.**

The system coordinates prospect qualification, business research, customer communication, approval workflows, CRM operations, and pilot-order execution across a simulated B2B sales environment.

It combines multi-agent orchestration with deterministic policy enforcement, persistent state, auditable operations, and integration with the Week 2 Verified Change Delivery Harness.

**Repository:** [adem-mekonnen/operator-agents](https://github.com/adem-mekonnen/operator-agents)

---

## 1. Project Overview

The Operator Agent is designed to operate a simulated B2B sales process across six business accounts.

Its objective is to move qualified prospects toward discovery calls and policy-compliant Verified Change Delivery pilots without making unsupported commitments or violating business rules.

The system is designed around five principles:

- **Autonomy:** Perform permitted business operations without unnecessary human intervention.
- **Governance:** Enforce pricing, approval, communication, and consent policies deterministically.
- **Reliability:** Use persistent state, idempotency, and recovery mechanisms to handle duplicate events and interruptions.
- **Transparency:** Maintain traceable records of decisions, actions, and business outcomes.
- **Truthfulness:** Make customer-facing claims only when supported by available business evidence.

## 2. System Architecture

The system uses four logical agents coordinated through one shared LangGraph StateGraph and execution framework.

```text
                    SIM HOURS PLATFORM
                           |
                     MCP Relay
                           |
                           v
                OPERATOR AGENT SYSTEM
                           |
                  Relay Worker / Endpoint
                           |
                           v
                 Shared LangGraph Graph
                           |
          +----------------+----------------+
          |                |                |
          v                v                v
        LEAD            RESEARCH          DRAFTER
          |                |                |
          +----------------+----------------+
                           |
                           v
                     CONVERSATION
                           |
                           v
                DETERMINISTIC POLICY LAYER
                           |
           +---------------+----------------+
           |               |                |
           v               v                v
        Approval          CRM             Evidence
        Control          Control           Guard
           |               |                |
           +---------------+----------------+
                           |
                           v
                 Transactional Workers
                           |
           +---------------+----------------+
           |               |                |
           v               v                v
       Calendar         Outbox            Pilot
       Worker           Worker            Worker
                           |
                           v
                 VERIFIED CHANGE DELIVERY
                    WEEK 2 HARNESS
                    FACTORY CONTRACT V1
```

### Agent responsibilities

| Agent | Responsibility |
|---|---|
| Lead | Prospect identification, qualification, and CRM context |
| Research | Business research and evidence gathering |
| Drafter | Preparation of customer-facing messages and proposals |
| Conversation | Customer interactions, responses, and workflow coordination |

These are logical agent roles, not four independent applications.

A deterministic policy layer controls permissions and business decisions. Agents do not independently authorize restricted operations.

## 3. Technology Stack

| Area | Technology |
|---|---|
| Programming language | Python |
| Agent orchestration | LangGraph |
| Model integration | OpenRouter gateway |
| Agent communication | MCP |
| Data persistence | PostgreSQL / SQLite |
| Database access | SQL-based persistence |
| Workflow execution | Asynchronous workers |
| Testing | Pytest |
| Dependency management | uv |
| Deployment configuration | Docker Compose |

## 4. Operator Contract

The system exposes the `operator@1.0.0` MCP contract.

| Tool | Purpose |
|---|---|
| `describe` | Describes the Operator Agent and its contract |
| `start_session` | Initializes a run-specific operating session |
| `deliver` | Receives and processes incoming events |
| `status` | Reports the agent's operating state |
| `stop` | Activates the stop mechanism for the current run |

The endpoint is designed to validate its responses against the expected contract schemas.

### Idempotency and event handling

The system uses stable identifiers to prevent duplicate processing:

- Session initialization is associated with a run identifier.
- Event processing uses event identifiers.
- Stop operations use stop identifiers.
- Repeated requests should return the previously recorded result rather than repeat business side effects.

Synthetic contract-check traffic is isolated from real session state and business operations.

## 5. Safety and Governance

The system uses deterministic controls to constrain autonomous actions.

### Policy enforcement

- Unknown or unauthorized operations are rejected.
- Pricing and discount rules are validated before quote creation.
- Approval is required when business policy requires it.
- Unsupported product capabilities are not promised.
- Customer opt-outs are recorded and enforced.
- Outbound communication is subject to policy and consent checks.

### Kill switch

The stop mechanism prevents new outbound business operations for the affected run.

The implementation is designed to preserve necessary inbound processing, consent updates, audit records, and read-only status checks.

### Evidence-based claims

Customer-facing product claims must be supported by the available evidence catalogue.

For example, the system distinguishes supported capabilities such as deterministic replay and audit logging from unsupported requirements such as FedRAMP High authorization, HIPAA BAA coverage, or customer-managed on-premises HSM key custody.

### Human approval

Human approval is used for policy-defined exceptions rather than as a substitute for deterministic policy evaluation.

The system must persist approval references and decisions, and re-evaluate pending operations against the authoritative approval outcome.

## 6. Persistence and Reliability

The architecture separates workflow state, business memory, and transactional records.

| Layer | Purpose |
|---|---|
| LangGraph Checkpointer | Workflow state and resumable execution |
| LangGraph Store | Cross-thread business and prospect memory |
| Relational database | Approvals, audit events, jobs, outbox, and business records |

Transactional workers handle operations such as:

- Webhook processing
- Internal event handling
- Outbound message dispatch
- Calendar booking
- Pilot-order monitoring
- Notifications
- Scheduled tasks

Idempotency keys, durable records, reconciliation, and recovery mechanisms are used to reduce duplicate side effects and improve reliability.

**Important:** The architecture does not claim universal exactly-once delivery across external systems. External provider acceptance and delivery confirmation are separate outcomes.

## 7. Relationship with the Week 2 Delivery Harness

The Operator Agent is a sibling system to the Week 2 Verified Change Delivery Harness.

It does not modify the Week 2 implementation.

Instead, it integrates through **Factory Contract v1**, using the supported delivery operations:

- `submit_order`
- `order_status`

The Operator Agent manages the commercial workflow and submits eligible, approved pilot orders to the delivery system.

The Week 2 Harness remains responsible for the delivery lifecycle.

This separation keeps commercial decision-making independent from the underlying software delivery process.

## 8. Repository Structure

```text
operator-agent-final-V1/
│
├── README.md
├── ARCHITECTURE.md
├── CONTEXT.md
├── AUTONOMY.md
├── CLAIMS.md
├── RESULTS.md
├── FAILURES.md
├── KNOWN_GAPS.md
│
├── registries/
│   ├── agents
│   ├── products
│   ├── owners
│   └── schemas
│
├── src/
│   └── operator_agent/
│       ├── endpoint/
│       ├── graph/
│       ├── policy/
│       ├── persistence/
│       ├── workers/
│       ├── incident/
│       ├── integrations/
│       ├── context/
│       ├── memory/
│       ├── tools_mcp/
│       └── observability/
│
├── tests/
├── evals/
├── evidence/
├── interim_simhours/
├── market/
├── scripts/
│
├── pyproject.toml
├── requirements.lock
├── uv.lock
├── docker-compose.yml
└── .env.example
```

## 9. Getting Started

### Prerequisites

- Python
- uv package manager
- Git
- Access to the Sim Hours environment
- Valid MCP relay credentials
- PostgreSQL or SQLite, depending on the configured environment

### Step 1: Clone the repository

```powershell
git clone https://github.com/adem-mekonnen/operator-agents.git

cd operator-agents
```

### Step 2: Create the environment

```powershell
uv venv
```

### Step 3: Install dependencies

```powershell
uv sync
```

### Step 4: Configure environment variables

```powershell
Copy-Item .env.example .env
```

Configure the required values in `.env`.

| Variable | Purpose |
|---|---|
| `SIMHOURS_RELAY_MCP_URL` | Sim Hours relay endpoint |
| `SIMHOURS_TOOLS_MCP_URL` | Sim Hours tools endpoint |
| `SIMHOURS_RELAY_KEY` | Relay authentication credential |
| `HARNESS_BASE_URL` | Delivery Harness endpoint |
| `FACTORY_CONTRACT_TOKEN` | Factory Contract authentication |
| `STORE_BACKEND` | Persistence backend selection |

Never commit real credentials or API keys.

### Step 5: Run tests

```powershell
uv run pytest tests -v
```

### Step 6: Start the relay worker

```powershell
uv run --env-file .env python -m operator_agent.endpoint.relay_worker_graph
```

Keep the worker running while the simulation is active.

Follow the Sim Hours endpoint workflow to check the contract and start a session.

## 10. Testing and Evaluation

The project includes unit, integration, and scenario-based testing.

Testing focuses on:

- MCP contract compliance
- Event idempotency
- Synthetic and real-session isolation
- Approval lifecycle management
- Policy enforcement
- Pricing and quote authorization
- Customer opt-out handling
- Outbound communication verification
- Workflow recovery
- Kill-switch behavior

Evaluation results and limitations are documented separately.

| Document | Purpose |
|---|---|
| `RESULTS.md` | Recorded evaluation results |
| `FAILURES.md` | Failure analysis and remediation |
| `KNOWN_GAPS.md` | Outstanding limitations |
| `CLAIMS.md` | Evidence supporting project claims |
| `evals/` | Evaluation datasets and test scenarios |
| `evidence/` | Supporting evidence and artifacts |

## 11. Known Limitations

The project has identified areas requiring further improvement.

These include:

1. More accurate approval-policy evaluation.
2. Correct processing and resumption of approval decision events.
3. Improved handling of owner instructions and policy changes.
4. Correct person-level opt-out scope.
5. Stronger enforcement of unsupported-capability restrictions.
6. Reliable channel resolution and outbound delivery verification.
7. Improved discovery of hidden or insufficiently documented business requirements.

These limitations are documented rather than presented as completed functionality.

See [`KNOWN_GAPS.md`](KNOWN_GAPS.md) for the detailed analysis.

## 12. Engineering Principles

The project follows several important engineering principles:

- Separate probabilistic reasoning from deterministic authorization.
- Keep business policy outside unrestricted LLM decisions.
- Treat external system responses as evidence, not assumptions.
- Persist important decisions and business events.
- Design for duplicate, delayed, and reordered events.
- Distinguish attempted actions from accepted, delivered, and verified outcomes.
- Prefer truthful escalation over unsupported commitments.
- Keep system limitations visible and auditable.

## 13. Project Documentation

For a deeper understanding of the implementation:

- [Architecture](ARCHITECTURE.md)
- [Context Engineering](CONTEXT.md)
- [Autonomy and Control](AUTONOMY.md)
- [Evaluation Results](RESULTS.md)
- [Failure Analysis](FAILURES.md)
- [Known Gaps](KNOWN_GAPS.md)
- [Claims and Evidence](CLAIMS.md)

## 14. License and Project Context

Developed as part of the **10 Academy / Sim Hours Week 3 Operator Agent project**.

This repository is a simulation-oriented engineering project and is not represented as a production-ready autonomous sales platform.

Unless a separate license is added, all rights are reserved by the repository owner.
