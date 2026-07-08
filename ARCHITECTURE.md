# Architecture

This document describes the design of the deployment platform the
[code samples](./README.md) are drawn from. It is written to give a reviewer
enough context to judge the code without access to the full private system.

> **Scope note.** Auth internals, billing, infrastructure manifests, and secrets
> are intentionally omitted. What is described here is the deployment core:
> repository detection, image building, and rollout to Kubernetes.

---

## 1. System overview

The platform is a self-service PaaS: a user connects a Git repository and the
system takes it from source to a running, publicly-reachable service without the
user writing any Kubernetes YAML.

```
   git push / "Deploy" click
            │
            ▼
   ┌─────────────────────┐     clone repo
   │  FastAPI  (api/)    │─────────────────────────────┐
   │  auth · ownership   │                              ▼
   │  deployments API    │                   ┌──────────────────────────┐
   └─────────┬───────────┘                   │  Detection (detection/)  │
             │ enqueue build (Redis)         │  language → framework    │
             ▼                               │  → entrypoint → resources│
   ┌─────────────────────┐                   │  → env → security scan   │
   │ Build Controller    │◀──── manifest ────│  (+ optional AI summary) │
   │ (build/)            │                   └──────────────────────────┘
   │ • concurrency limit │
   │ • Kaniko K8s Job    │  image → registry
   │   per build         │─────────────────────────────┐
   └─────────┬───────────┘                              ▼
             │ status: success               ┌──────────────────────────┐
             ▼                                │  K8s Deploy (infra/)     │
   deploy_worker picks up ───────────────────▶│  Deployment + Service    │
                                              │  + Nginx Ingress         │
                                              │  create-or-patch (idem.) │
                                              └──────────────────────────┘
                                                         │
                                                         ▼
                                              service live at
                                              http://<slug>.<domain>
```

Every deployment moves through an explicit state machine that is **persisted in
PostgreSQL**, never held only in memory:

```
pending → queued → building → deploying → running
                        │            │
                        ▼            ▼
                  build_timeout    failed
```

Because state lives in the database, the whole system is safe across process
restarts — no build is lost or double-processed.

---

## 2. Components

| Component | Directory | Responsibility |
| --------- | --------- | -------------- |
| **API** | `api/` | FastAPI async endpoints. Every query is scoped by `owner_id` for tenant isolation. |
| **Detection** | `detection/` | Static, heuristics-first analysis of a cloned repo, producing a *Project Manifest*. |
| **Build Controller** | `build/` | Background loop that enforces build concurrency and runs one Kaniko K8s Job per build. |
| **Infra** | `infra/` | Thin, idempotent wrapper over the Kubernetes Python client. |
| **Models** | `models/` | SQLAlchemy 2.0 typed models — the persisted shape of projects, deployments, resources. |
| **Utils** | `utils/` | Small deterministic helpers (DNS-safe slugs, namespace/URL generation). |

---

## 3. Detection pipeline

Detection is **heuristics-first**: deterministic file/content inspection produces
the manifest, and an LLM is only ever an *optional, non-fatal supplement* that
explains findings but never overrides them.

```
analyze_repository(repo_path)
  1. detect_language()        — Python / Node.js / Go from marker files
  2. detect_framework()       — FastAPI / Flask / Express / Gin / ...
  3. detect_entrypoint()      — main.py / package.json scripts / main.go
  4. detect_resources()       — PostgreSQL / Redis / SQLite / RabbitMQ / Kafka
  5. detect_env_vars()        — .env files → resource hints
  6. analyze_dockerfile()     — base image, exposed ports, ENV
  7. detect_monorepo()        — docker-compose / multi-Dockerfile / /services/
  8. scan_security()          — regex-based hardcoded-secret detection
  9. _generate_warnings()     — structural + security warnings
 10. [optional] AI explanation — only if OPENAI_API_KEY is set
```

All blocking file I/O runs in an executor so the event loop stays responsive.
See [`detection/analyzer.py`](./detection/analyzer.py) for the orchestrator and
[`detection/language_detector.py`](./detection/language_detector.py) for a
representative detector.

---

## 4. Project Manifest

The pipeline's output is a single JSON document that drives everything
downstream (build args, resource provisioning, warnings shown to the user):

```json
{
  "language": "python",
  "language_version": "3.12",
  "framework": "fastapi",
  "framework_version": "0.111.0",
  "entrypoint": "main.py",
  "entrypoint_command": "uvicorn main:app --host 0.0.0.0 --port 8080",
  "package_manager": "pip",
  "has_dockerfile": true,
  "has_docker_compose": false,
  "is_monorepo": false,
  "resources": [
    {
      "type": "postgresql",
      "detected_via": "dependency",
      "evidence": ["asyncpg in requirements.txt"],
      "confidence": "high"
    }
  ],
  "env_vars_detected": [
    { "name": "DATABASE_URL", "source": ".env", "resource_hint": "postgresql" }
  ],
  "warnings": [
    { "code": "SQLITE_DETECTED", "message": "...", "severity": "medium" }
  ],
  "detected_at": "2026-02-21T12:00:00Z"
}
```

### Warning codes

| Code | Meaning | Severity |
| ---- | ------- | -------- |
| `UNKNOWN_LANGUAGE` | Language could not be determined | high |
| `NO_ENTRYPOINT` | No runnable entrypoint found | high |
| `NO_DOCKERFILE` | No Dockerfile — one is generated automatically | low |
| `SQLITE_DETECTED` | Local file DB; data lost on restart | medium |
| `SQLITE_NO_SCALE` | SQLite forces max 1 replica | medium |
| `SECRETS_IN_CODE` | Private keys / tokens found in source | high |

### SQLite policies

SQLite is allowed but constrained, and the user chooses how to handle it:

| Policy | Behaviour | Scaling |
| ------ | --------- | ------- |
| `no_persist` | Data not kept between restarts | max 1 replica |
| `persistent_volume` | Data kept, single instance | max 1 replica |
| `migrate_pg` | Migrate to PostgreSQL (recommended) | up to 10 replicas |

---

## 5. Build & rollout

1. The API enqueues a build task in Redis and creates a `Deployment` row
   (`status = queued`).
2. The **Build Controller** ([`build/build_controller.py`](./build/build_controller.py))
   ticks on an interval. It starts new builds only while the number of
   `running` `BuildJob` rows is below `BUILD_MAX_CONCURRENT` — concurrency is
   counted **from the database**, so the limit holds across restarts.
3. Each build is a **Kaniko Job** in a dedicated K8s namespace (daemonless,
   in-cluster image builds). The controller polls each Job and translates its
   terminal state into DB state, then deletes the finished Job.
4. On build success, the deploy worker applies the workload to Kubernetes via
   [`infra/k3s_service.py`](./infra/k3s_service.py): a `Deployment`, a
   `ClusterIP` `Service`, and an Nginx `Ingress` — each written **idempotently**
   (`409 → patch`, `404 → ignore on delete`) so retries and redeploys are safe.

---

## 6. Data model

Deployments are typed SQLAlchemy 2.0 models
([`models/deployment.py`](./models/deployment.py)). Key relationships:

```
Project 1───N Deployment 1───N AIHint
   │              │
   │              └── service_id → ProjectService  (monorepo: which service)
   └── owner_id → User                             (tenant isolation)
```

`ON DELETE CASCADE` from project to deployment, `SET NULL` from a deleted
service to its deployments, and `cascade="all, delete-orphan"` from a
deployment to its AI hints keep referential integrity without orphan rows.

---

## 7. Design principles worth noticing

- **Async-first, event loop stays clean.** Blocking work (file I/O, the K8s
  client) is dispatched with `run_in_executor`, never awaited on the loop.
- **Idempotent infrastructure.** Every K8s write is create-or-patch — safe to
  re-run, which matters for retries and redeploys.
- **State lives in the database.** Concurrency, status, and logs are all
  persisted; a restart never loses or double-processes work.
- **Graceful degradation.** The AI step sits behind a feature flag and is
  wrapped so any failure is logged and ignored — the core pipeline never
  depends on it.
- **Defensive parsing.** File readers catch `OSError` / decode / JSON errors and
  return `None` rather than crashing a whole detection run.
