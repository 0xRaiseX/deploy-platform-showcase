# Deploy Platform — Code Samples

A curated slice of source code from a **self-service deployment platform** I build and
maintain. Connect a Git repository and the platform auto-detects its stack, builds a
container image, and rolls the service out to Kubernetes — with live logs, a visual
pipeline, and one-click rollbacks.

> **This is an excerpt, not the full system.** These files are hand-picked to show *how I
> write code* — structure, async patterns, error handling, and how the pieces talk to each
> other. Infrastructure manifests, auth internals, billing, and secrets are intentionally
> left out.

**Stack:** Python 3.12 · FastAPI · async SQLAlchemy 2.0 · PostgreSQL · Redis ·
Kubernetes (official client) · Kaniko · Docker · Celery-style background workers.

📐 **A deeper design write-up lives in [`ARCHITECTURE.md`](ARCHITECTURE.md)** —
detection pipeline, manifest schema, build/rollout flow, and data model.

---

## How a deployment flows through the system

```
   git push / "Deploy" click
            │
            ▼
   ┌─────────────────────┐     clone repo
   │  FastAPI  (api/)    │─────────────────────────────┐
   │  auth · ownership   │                              ▼
   │  deployments API    │                   ┌────────────────────────┐
   └─────────┬───────────┘                   │  Detection (detection/) │
             │ enqueue build (Redis)         │  language → framework   │
             ▼                               │  → entrypoint → resources│
   ┌─────────────────────┐                   │  → env → security scan   │
   │ Build Controller    │◀──── manifest ────│  (+ optional AI summary) │
   │ (build/)            │                   └────────────────────────┘
   │ • concurrency limit │
   │ • creates Kaniko    │  image pushed to registry
   │   K8s Job per build │─────────────────────────────┐
   └─────────┬───────────┘                              ▼
             │ status: success                ┌────────────────────────┐
             ▼                                │  K8s Deploy (infra/)    │
   deploy_worker picks up ───────────────────▶│  Deployment + Service   │
                                              │  + Nginx Ingress        │
                                              │  create-or-patch (idem.)│
                                              └────────────────────────┘
                                                         │
                                                         ▼
                                              service live at
                                              http://<slug>.<domain>
```

State for every deployment (`pending → building → deploying → running / failed`) is
persisted in Postgres so the system is **safe across restarts** — nothing lives only in
memory.

---

## What each file demonstrates

| File | What it shows |
| ---- | ------------- |
| [`api/deployments.py`](api/deployments.py) | FastAPI **async endpoints** with dependency-injected DB sessions and auth. Every query is scoped by `owner_id` — **no cross-tenant data leaks**. Uses SQLAlchemy 2.0 `select()` with explicit joins and `response_model` typing. |
| [`detection/analyzer.py`](detection/analyzer.py) | The **orchestrator** of the repo auto-detection pipeline. Runs blocking file I/O in an executor to keep the event loop free; treats the LLM step as an **optional, non-fatal supplement** that explains but never overrides heuristics. |
| [`detection/language_detector.py`](detection/language_detector.py) | Pure, dependency-light **heuristics** — language, version and package manager from marker files (`requirements.txt`, `package.json`, `go.mod`, `.nvmrc`, …). Small functions, defensive file reads, easy to unit-test. |
| [`build/build_controller.py`](build/build_controller.py) | A **background control loop** that enforces build concurrency, launches one **Kaniko K8s Job** per build, polls for completion, and translates job outcomes into DB state. Concurrency is counted from the DB, not memory, so it survives restarts. |
| [`infra/k3s_service.py`](infra/k3s_service.py) | Thin wrapper over the **Kubernetes Python client**: create-or-patch Deployment, Service and Ingress **idempotently** (409 → patch, 404 → ignore on delete). Blocking client calls are pushed to an executor. |
| [`models/deployment.py`](models/deployment.py) | A **SQLAlchemy 2.0 typed model** (`Mapped[...]`, `mapped_column`) with cascade rules and relationships — the shape of a deployment record. |
| [`utils/naming.py`](utils/naming.py) | Small, correct utilities: DNS-safe `slugify` and deterministic namespace/URL generation (respecting the 63-char Kubernetes label limit). |

---

## Patterns worth noticing

- **Async-first, but the event loop stays clean.** Anything blocking (file I/O, the K8s
  client) is dispatched with `run_in_executor` rather than blocking `await` points.
- **Idempotent infrastructure.** Every K8s write is "create, and on 409 patch" — safe to
  re-run, which matters for retries and redeploys.
- **State lives in the database.** Build concurrency, deployment status and logs are all
  persisted, so a restart never loses or double-processes work.
- **Graceful degradation.** The AI explanation is behind a feature flag (`OPENAI_API_KEY`)
  and wrapped so a failure is logged and ignored — the core pipeline never depends on it.
- **Defensive parsing.** File readers catch `OSError` / decode / JSON errors and return
  `None` instead of crashing the whole detection run.

---

*Some comments and user-facing messages are in Russian — that's the original production
code, kept verbatim for authenticity.*
