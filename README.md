# DataPilot · 通用 AI 智能数据分析工作台

<p>
  <strong>面向业务人员与数据分析师的通用 AI 智能数据分析工作台（V1.0）</strong><br/>
  组织完整数据分析闭环：<code>数据接入 → 语义确认 → 自然语言提问 → 查询生成与校验 → 结果理解 → 分析复用 → 反馈迭代</code>
</p>

<p>
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white" />
  <img alt="React" src="https://img.shields.io/badge/React-18-61DAFB?logo=react&logoColor=111" />
  <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-5.7-3178C6?logo=typescript&logoColor=white" />
  <img alt="PostgreSQL" src="https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-336791?logo=postgresql&logoColor=white" />
  <img alt="Redis" src="https://img.shields.io/badge/Redis-7-DC382D?logo=redis&logoColor=white" />
  <img alt="MinIO" src="https://img.shields.io/badge/MinIO-Private%20S3-C72E49?logo=minio&logoColor=white" />
</p>

---

## 核心能力与工程特性

- **账号安全与权限隔离（FR-01 / D-11 / P-01）**：邮箱注册待激活（`PENDING_EMAIL → ACTIVE`）、一次性邮箱验证与密码重置令牌（重置自动撤销全部 Refresh 会话）、Argon2id 口令散列、JWT Access Token + HttpOnly Refresh Cookie 轮换与复用检测、Redis/内存限流、全业务路由严格 `owner_id` 隔离。
- **多源接入与严格解析（FR-02 / P-02 / P-10）**：
  - **Excel（`.xlsx`）与 CSV（`UTF-8` / `UTF-8-BOM` / `GB18030`）**：拒绝旧式 `.xls` 与隐式乱码替换；隐藏 Sheet 默认不勾选；重复列名与非空类型转换错误精确定位到 Sheet、行号与原值并阻断提交，仅完全空白行跳过并精确计数；内置文件大小、Sheet 数、单表/总行数及耗时可配置配额（不静默截断）。
  - **Excel Copy-on-Write 原子替换与版本租约（D-02 / P-08）**：新版本在 `imported` Schema 下独立物化并全量校验通过后原子切换指针，失败保留旧版；在飞查询持有 `dataset_version_ref` 租约直到结束才安全回收旧物理表；Schema 变更仅令受影响语义资产标记 `NEEDS_REVALIDATION`（D-07）。
  - **MySQL 只读连接复用与 SSRF 防护（P-09）**：端口白名单、云元数据/内网/回环地址 SSRF 拦截、Fernet 密文凭证存储、多数据集复用同一连接且严格限定已勾选授权表；删除数据集不级联删除连接，连接仍有引用时返回 `409 DATASOURCE_IN_USE`。
- **渐进式语义治理与人工门控（FR-03 / P-06）**：字段问数权限（`is_query_allowed`）与 PII 敏感提示、低风险字段批量确认、术语/指标/表关联/SQL 示例 CRUD；SQL 示例经 `sqlglot` AST 只读校验并强制 `human_confirmed=True` 人工确认门控后才进入可信上下文。
- **私有对象存储与异步任务恢复（D-05 / D-12）**：MinIO 私有 Bucket + 服务端鉴权签名下载（跨用户拒绝 `403`）；Celery + Redis Broker + Redis Streams 增量进度推送 + PostgreSQL 权威任务状态持久化 + `GET /api/v1/tasks/{id}/events` SSE 断点续传与断线冷恢复。
- **安全基线与 CI（P1-08）**：日志自动脱敏（Bearer/JWT、Cookie、数据库口令、`sk-` 密钥）、安全响应头、`validate_runtime_security` 生产环境强校验、无普通用户 SQL 执行入口红线（P-04），配套 GitHub Actions CI。

---

## 系统架构与技术栈

```mermaid
flowchart LR
  Web["React 18 + AntD 5 + ECharts 5<br/>apps/web (:5173)"] -->|/api/v1 REST & SSE| API["FastAPI 模块化单体<br/>apps/api (:8000)"]
  API -->|元数据 & imported 物理表| PG[("PostgreSQL 16<br/>pgvector (:5432)")]
  API -->|私有上传 & 导出对象| MinIO[("MinIO Private S3<br/>(:9000 / :9001)")]
  API -->|任务入队 & 进度消费| Redis[("Redis 7<br/>Broker + Streams (:6379)")]
  Redis --> Worker["Celery Worker<br/>datapilot.*"]
  Worker -->|状态落库 & 物理表写入| PG
  Worker -->|对象读写| MinIO
  API -->|SMTP 激活/重置邮件| Mailpit["Mailpit (:1025 / :8025)"]
  API -.->|只读受限 Schema/查询| MySQL[("用户自建 MySQL 只读库")]
```

| 层级 | 技术选型 | 说明 |
|---|---|---|
| 前端 SPA | React 18, TypeScript, Vite 6, Ant Design 5, React Router 6, TanStack Query, Zustand 5, ECharts 5 | 内存态 JWT + 单飞 401 无感刷新拦截器、类型化 API 客户端 |
| 后端 API | FastAPI, Pydantic v2, SQLAlchemy 2, Alembic, SQLGlot, PyJWT, Argon2-CFFI, Cryptography | 模块化单体，统一错误信封与敏感日志脱敏 |
| 异步与存储 | Celery 5, Redis 7 (Broker + Streams), MinIO (`pgsty/minio`), openpyxl, PyMySQL | 后台长任务权威落库 + 流式进度推送 + 私有对象存储 |
| 数据库 | PostgreSQL 16 (`pgvector/pgvector:pg16`, psycopg3) | 平台元数据表、`imported` 版本化物理表、向量扩展 |
| 质量与 CI | pytest, ruff, TypeScript `tsc`, GitHub Actions, `scripts/check_security_baseline.py` | SQLite 单测 + 真实 PostgreSQL 16 + MinIO 集成测试 |

---

## 开发进度与里程碑

| 阶段 | 范围 | 状态 | 核心交付与验收覆盖 |
|---|---|---|---|
| **Phase 1 · 平台基座** | `P1-01 ~ P1-08` | ✅ 已完成 | Monorepo、Docker Compose 全栈容器、Alembic `0001`、认证邮件激活/找回/JWT 轮换（AC-41~43）、React 登录与路由守卫、MinIO 私有下载鉴权（AC-40）、Celery/Redis Streams/SSE 恢复（AC-37）、安全基线与 CI |
| **Phase 2 · 数据集与语义** | `P2-01 ~ P2-06` | ✅ 已完成 | Alembic `0002`、Excel/CSV 严格解析与配额（AC-06/07/44~46/58）、CoW 原子替换与版本租约（AC-08~10/56）、MySQL SSRF 防护与 P-09 引用保护（AC-03~05/57）、语义 CRUD/权限/门控（AC-11~13/15/16/36/55） |
| **Phase 3 · 基础问数** | `P3-01 ~ P3-06` | ⏳ 下一阶段 | `QueryIntent` / `QueryPlan` 绑定、S0/S1 SQL 生成、SQLGlot AST Guard、FastAPI POST SSE 与同会话并发锁（AC-17~25/47~49） |
| **Phase 4 · 多策略与多轮** | `P4-01 ~ P4-04` | 📋 规划中 | S2 Plan-First、S3 Divide-and-Conquer、Bounded ReAct 有限修复、多轮 `PlanPatch` |
| **Phase 5 · 资产与反馈** | `P5-01 ~ P5-06` | 📋 规划中 | 我的分析、重跑与临时试算隔离、CSV/XLSX 溯源导出、三态反馈与数据集清理（AC-26~36/50~55） |
| **Phase 6 · 发布前验证** | `P6-01 ~ P6-04` | 📋 规划中 | Golden Text-to-SQL 评测集、安全隔离回归、性能压测与生产部署验收 |

---

## 快速开始（Docker Compose 一键启动）

### 1. 环境准备

- Docker Desktop / Docker Engine（带 `docker compose`）
- 可选本地调试工具：Python `>=3.12`、Node.js `>=22`、`pnpm`

```bash
cp .env.example .env
docker compose up -d --build
```

> **提示**：请按需修改 `.env` 中的密钥与模型配置，切勿将 `.env` 提交至版本库。

### 2. 服务端口与访问地址

| 服务 | 容器名 | 端口 / 地址 | 用途 |
|---|---|---|---|
| Web 前端 | `datapilot-web` | `http://localhost:5173` | React SPA（内置 `/api` 反向代理至 API） |
| FastAPI 后端 | `datapilot-api` | `http://localhost:8000` / `/docs` | REST & SSE 接口、健康检查 `/healthz` |
| Mailpit 邮件沙箱 | `datapilot-mailpit` | `http://localhost:8025`（SMTP `1025`） | 本地开发查看激活邮件与重置密码邮件 |
| MinIO 控制台 | `datapilot-minio` | `http://localhost:9001`（S3 API `9000`） | 私有对象存储管理（默认 Bucket `datapilot-private`） |
| PostgreSQL 16 | `datapilot-postgres` | `localhost:5432` | 主业务库与 `imported` 物理表 Schema |
| Redis 7 | `datapilot-redis` | `localhost:6379` | Celery Broker、Streams 事件与限流 |

---

## 本地开发与测试

### 后端（`apps/api`）

```bash
# 1. 创建虚拟环境并安装依赖
python3 -m venv apps/api/.venv
apps/api/.venv/bin/pip install -e "apps/api[dev]"

# 2. 数据库迁移（连接 Docker PostgreSQL）
cd apps/api && ./.venv/bin/alembic upgrade head && cd ../..

# 3. 代码检查与单元测试（默认临时 SQLite）
apps/api/.venv/bin/ruff check apps/api
apps/api/.venv/bin/pytest -v apps/api/tests

# 4. 真实 PostgreSQL 16 + MinIO 全量集成测试
docker compose exec -T postgres psql -U datapilot -d postgres -c "CREATE DATABASE datapilot_test;"
TEST_DATABASE_URL=postgresql+psycopg://datapilot:datapilot_dev_password@127.0.0.1:5432/datapilot_test \
TEST_MINIO_INTEGRATION=1 \
apps/api/.venv/bin/pytest -v apps/api/tests
```

### 前端（`apps/web`）

```bash
pnpm --dir apps/web install
pnpm --dir apps/web dev
pnpm --dir apps/web typecheck
pnpm --dir apps/web build
```

### 安全基线检查

```bash
python3 scripts/check_security_baseline.py
```

---

## 仓库结构

```text
DataPilot/
├── .github/workflows/ci.yml        # GitHub Actions CI（ruff、SQLite/PostgreSQL pytest、web build、安全检查）
├── apps/
│   ├── api/
│   │   ├── alembic/versions/       # 0001 平台基座 + 0002 数据集与语义迁移
│   │   ├── app/
│   │   │   ├── core/               # 配置、crypto、脱敏日志、存储封装、错误信封、安全与限流
│   │   │   └── modules/            # identity / storage / datasets / semantics / workers / query / analysis / feedback / workspace / system
│   │   └── tests/                  # 覆盖 AC-02~AC-58 关键场景的 37 项单测与集成测试
│   └── web/                        # React + AntD 5 + ECharts 5 前端工作台与 API 客户端
├── docs/
│   ├── PRD_SDD_ANALYSIS.md         # PRD V1.4 / SDD V1.2 核心摘要与红线
│   └── baseline/                   # PRD、SDD、决策冻结记录（D01-D13/P01-P10）、Backlog、验收矩阵（AC01-AC58）
├── infra/postgres/init.sql         # PostgreSQL uuid-ossp / vector 扩展与 imported schema 初始化
├── scripts/check_security_baseline.py
├── .env.example
├── docker-compose.yml
└── package.json
```

---

## 基线文档索引

- [PRD V1.4 & SDD V1.2 核心摘要与开发红线](docs/PRD_SDD_ANALYSIS.md)
- [产品决策冻结记录（D-01～D-13 / P-01～P-10）](docs/baseline/DataPilot_决策冻结记录_D01-D13_P01-P10.md)
- [开发 Backlog V1.1](docs/baseline/DataPilot_开发Backlog_V1.1.md)
- [全量验收矩阵（AC-01～AC-58）](docs/baseline/DataPilot_验收矩阵_AC01-AC58.md)
- [软件设计文档 SDD V1.2](docs/baseline/DataPilot_SDD_v1.2_软件设计文档.md)
