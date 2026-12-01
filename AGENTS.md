# AGENTS.md · DataPilot Engineering & Design Guidelines

This document defines the mandatory architectural constraints, security redlines, development workflow, and UI/UX standards for **DataPilot**.

---

## 1. Architecture & Module Boundaries

DataPilot is a modular monorepo:

- **Backend (`apps/api`)**: FastAPI modular monolith + Celery worker (`app/modules/{identity,datasets,semantics,query,analysis,feedback,storage,workers,workspace}`) backed by PostgreSQL 16 (with `pgvector`), Redis 7, and private MinIO object storage.
- **Frontend (`apps/web`)**: React 18 + TypeScript + Vite + Ant Design 5 + ECharts 5 + TanStack Query + Zustand.
- Keep module responsibilities strictly separated. Cross-module imports must avoid circular dependencies and never bypass service-layer authorization or validation gates.
- Do not introduce local mock stores or stubbed data in production/integrated UI pages (`apps/web/src/pages/*`, `apps/web/src/components/*`).

---

## 2. Frozen Decisions & Security Redlines

All implementation and refactoring must strictly comply with `docs/baseline/DataPilot_决策冻结记录_D01-D13_P01-P10.md`:

1. **Multi-Tenant Owner Isolation**: Every dataset, datasource, query session, turn, result, background task, export job, saved analysis, feedback record, and private MinIO object (`users/{owner_id}/...`) is strictly scoped to `current_user.id`. Cross-owner lookups must return `404` without existence leakage.
2. **Read-Only SQL Guardrail**: Never expose any endpoint or UI control that accepts or executes user-supplied SQL. All generated SQL must pass `sqlglot` AST read-only validation, table/field authorization, and row/timeout budgets before execution.
3. **External MySQL Security**: Enforce SSRF IP/port validation before connection tests, store passwords encrypted via Fernet, enforce read-only execution, and block deleting a `Datasource` while referenced by any `Dataset` (deleting a dataset must not cascade-delete a shared datasource).
4. **Semantic Governance & Few-Shot Gate**: Draft metrics, unconfirmed table relations, forbidden fields, and unconfirmed SQL examples (`human_confirmed != true` or `status != ACTIVE`) must never enter AI query context. Handling query feedback (`PENDING -> RESOLVED -> CLOSED` + `reopen`) must never auto-promote SQL into Few-shot retrieval.
5. **Version Safety & Lifecycle**: File replacements use Copy-on-Write (`DatasetVersion`) with in-flight version leases; failed replacements preserve the active version. Deleting a session scrubs exclusive exports/results/SQL parameters while keeping independent saved analyses. Deleting a dataset disables semantics/examples and marks saved analyses `DATASET_DELETED`.
6. **Authentication & Secrets**: Passwords use Argon2id; email verification and password reset use single-use, user- and purpose-scoped 6-digit numeric codes (default TTL `10` minutes) hashed at rest with rate limiting; access tokens stay in memory with HttpOnly rotating refresh cookies. Never commit `.env`, API keys, or credentials.

---

## 3. Local Environment & Verification Workflow

- **Do not install native PostgreSQL on macOS**. Run PostgreSQL 16 (`pgvector`), Redis 7, MinIO, Mailpit, `api`, `worker`, and `web` via `docker-compose.yml`.
- **Mandatory checks after backend changes**:
  - `apps/api/.venv/bin/ruff check apps/api`
  - `apps/api/.venv/bin/pytest -v apps/api/tests` (SQLite quick pass, plus live `TEST_DATABASE_URL=... TEST_MINIO_INTEGRATION=1` against Docker Postgres 16 + MinIO for schema/migration/storage changes)
  - `python3 scripts/check_security_baseline.py`
- **Mandatory checks after frontend changes**:
  - `./apps/web/node_modules/.bin/tsc --noEmit -p apps/web/tsconfig.json`
  - `./apps/web/node_modules/.bin/vite build apps/web`
- Keep Alembic revision IDs `<= 32` characters to match PostgreSQL `alembic_version.version_num`.

---

## 4. Product Copy & UI/UX Standards

1. **Zero Internal Engineering Leakage**: Never display specification IDs (`AC-xx`, `P-xx`, `D-xx`, `P1-xx ~ P6-xx`, `PRD`, `SDD`, `Phase`) or internal stack/enum tokens (`JWT`, `HttpOnly`, `Refresh`, `Fernet`, `MinIO`, `Celery`, `Redis`, `CoW`, `SSRF`, `Few-shot`, `SAVED_SNAPSHOT`, `DATASET_DELETED`, etc.) in user-facing UI strings.
2. **Visual Restraint & Clarity**:
   - Prefer clean whitespace, subtle hairline borders (`1px solid #E2E8F0`), quiet neutral surfaces (`#F8FAFC` canvas, `#FFFFFF` cards), and balanced typography hierarchy over heavy gradients, loud warning boxes, or decorative tags.
   - Keep header chrome minimal: avoid redundant subtitle tags, static count suffixes (`(0)`), or defensive status slogans in sidebars.
   - Replace verbose multi-line helper banners inside forms and cards with crisp field labels, intuitive controls, and compact empty states.
   - Keep UI flat and mature B2B enterprise style: no purple/violet "AI-style" accents, no gradient buttons/banners, and no decorative sparkle star icons; use solid enterprise blue (`#2563EB`) and neutral grays (`#111827`, `#4B5563`, `#E5E7EB`, `#F7F8FA`).
   - Avoid unnecessary secondary labels and descriptions. Let the layout do the explaining.
