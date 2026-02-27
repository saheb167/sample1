# LangGraph Customer Service Orchestration — Architecture

## System Overview

```
┌─────────────────────────────────────────────────────────────────────┐
│                        CANVAS UI (Frontend)                         │
│   User designs workflow visually → produces WorkflowDefinition JSON │
└────────────────────────────────┬────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────┐
│                      JSON SCHEMA VALIDATION                         │
│   Validates raw JSON against WORKFLOW_JSON_SCHEMA                   │
└────────────────────────────────┬────────────────────────────────────┘
                                 │
         ┌───────────────────────┼───────────────────────┐
         ▼                       ▼                       ▼
┌─────────────────┐  ┌───────────────────┐  ┌───────────────────────┐
│  SOP INGESTION  │  │  STATE COMPILER   │  │  WORKFLOW VALIDATOR   │
│  ENGINE         │  │                   │  │                       │
│                 │  │  Reads workflow   │  │  Compile-time checks: │
│  Parses SOP     │  │  Infers typed     │  │  - Missing deps       │
│  text into:     │──│  state schema     │──│  - Multi-writer       │
│  - Mandatory    │  │  with namespaces: │  │  - Illegal routing    │
│    nodes        │  │  - input          │  │  - SOP violations     │
│  - Locked edges │  │  - context        │  │  - Namespace clash    │
│  - Invariants   │  │  - working        │  │  - Decision config    │
│  - Validators   │  │  - decisions      │  │                       │
│                 │  │  - outputs        │  │  FAIL = no deploy     │
│                 │  │  - meta           │  │                       │
└─────────────────┘  └─────────┬─────────┘  └───────────────────────┘
                               │
                               ▼
┌─────────────────────────────────────────────────────────────────────┐
│                       GRAPH COMPILER                                │
│                                                                     │
│  Produces CompiledGraph:                                            │
│  - Topological ordering (with cycle detection)                      │
│  - Entry/terminal node identification                               │
│  - Decision routing tables                                          │
│  - SOP constraint enforcement                                       │
│  - Adjacency map                                                    │
└────────────────────────────────┬────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────┐
│                      WORKFLOW ENGINE (Runtime)                       │
│                                                                     │
│  ┌──────────────┐   ┌──────────────┐   ┌────────────────────────┐  │
│  │ Node Wrapper  │   │ Human Loop   │   │ Runtime Guard Layer    │  │
│  │              │   │              │   │                        │  │
│  │ Pre-validate │   │ Pause/Resume │   │ - Write-once integrity │  │
│  │ Execute      │   │ HumanDecision│   │ - Threshold guards     │  │
│  │ Post-validate│   │ injection    │   │ - Namespace isolation  │  │
│  │ Audit capture│   │              │   │ - SOP invariants       │  │
│  └──────────────┘   └──────────────┘   └────────────────────────┘  │
│                                                                     │
│  Routing: ONLY reads decisions.* namespace                          │
│  State: Typed, namespaced, write-once for decisions                 │
└────────────────────────────────┬────────────────────────────────────┘
                                 │
                                 ▼
┌─────────────────────────────────────────────────────────────────────┐
│                     EXECUTION STORE / AUDIT                         │
│                                                                     │
│  - ExecutionTrace with full node-by-node audit                      │
│  - State snapshots at each step                                     │
│  - Decision audit trail                                             │
│  - Routing audit trail                                              │
│  - Deterministic replay from execution ID                           │
└─────────────────────────────────────────────────────────────────────┘
```

## State Namespace Model

```
ExecutionState
├── input.*        ← External workflow inputs (read-only after init)
├── context.*      ← Tool outputs (API results, DB lookups)
├── working.*      ← Agent intermediate outputs
├── decisions.*    ← Boolean/structured decisions (WRITE-ONCE)
├── outputs.*      ← Final workflow outputs
└── meta.*         ← System metadata (execution_id, version, etc.)
```

## Key Design Decisions

1. **Users never define state** — the State Compiler infers it from workflow topology
2. **Decisions are write-once** — once a decision is made, it cannot be overwritten
3. **Routing only on decisions** — no routing on LLM free text or working data
4. **SOPs are structural** — not prompt hints, but compile-time + runtime enforcement
5. **Fail at compile time** — invalid workflows are rejected before deployment
6. **Defense in depth** — runtime guards enforce even if compilation passes

## Module Map

```
langgraph_cso/
├── models/           # Pydantic data models (workflow, state, SOP, execution)
├── compiler/         # State compiler + graph compiler + error types
├── sop/              # SOP ingestion engine (text → structural constraints)
├── validation/       # Compile-time validation layer
├── runtime/          # Execution engine, node wrapper, human-in-the-loop
├── guards/           # Runtime guard layer (defense in depth)
├── persistence/      # Execution store for audit and replay
├── schemas/          # JSON schema definitions for external validation
├── examples/         # Complete refund flow example
└── orchestrator.py   # Top-level API that wires everything together
```

## Scaling Considerations

- **State persistence**: Replace in-memory `ExecutionStore` with PostgreSQL/DynamoDB
- **Human-in-the-loop**: Back with a message queue (SQS, Redis Streams) for async
- **Multi-tenant**: `tenant_id` is threaded through all models and queries
- **Graph versioning**: `graph_version` on every execution for compatibility tracking
- **SOP versioning**: `sop_version` stored with each execution for audit

## Security Considerations

- No `eval()` or dynamic code execution — all routing is structural
- Write-once fields prevent state tampering after decisions
- Namespace isolation prevents cross-contamination
- SOP constraints cannot be bypassed by node implementations
- All violations are logged as structured events for SIEM integration
- Multi-tenant isolation via `tenant_id` on every model
