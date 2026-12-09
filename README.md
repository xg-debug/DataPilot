# DataPilot · 企业级 Multi-Agent 智能数据分析与归因平台

<p>
  <strong>面向业务人员与数据分析师的企业级 AI 智能问数与根因诊断工作台（V1.5）</strong><br/>
  组织完整数据分析闭环：<code>多源数据接入 → 语义治理与规则门控 → 多智能体问数与追问 → 归因诊断与统计沙箱 → 分析资产与评测迭代</code>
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

- **Multi-Agent 编排与 S0–S3 分级查询路由**：构建 `IntentAgent → Supervisor → QueryAgent / AnalysisAgent` 多智能体协同链路；基于 Join 深度、窗口函数、CTE/子查询及多阶段 DAG 复杂度特征路由 **S0（确定性编译）~ S3（分治拆解）** 四级策略与快/慢模型分层调度；支持受控 Bounded ReAct 有限步修复与基于结构化 `PlanPatch` 的多轮追问增量改写。
- **渐进式语义治理与 pgvector + RRF 混合检索**：基于 PostgreSQL `pgvector` 与中英文 N-gram 词法匹配执行 RRF 融合排序与 Schema Linking 表/字段剪枝；支持表级强制业务规则（`semantic_rule`）、字段问数权限与 PII 敏感拦截、术语/指标/表关系管理，以及“对话 SQL 推荐入 Staging → 人工审核启用并向量化”的闭环飞轮。
- **LMDI / Shapley 波动归因引擎与 AST 安全计算沙箱**：支持声明式乘法/加法/比率指标拆解与恒等式校验，遇零/负值边界自动退化为 Shapley 精确连环替代，生成可溯源多层诊断树；高阶统计分析通过 Python `ast` 模块/内置函数白名单与无网超时沙箱执行，严防代码注入与大模型数值幻觉。
- **多源接入与生产级安全基线**：
  - **Excel / CSV 严格解析与异步 CoW 替换**：拒绝旧式 `.xls` 与隐式乱码替换，支持 `async_mode=true` 提交 Celery 后台导入/替换任务；Copy-on-Write 版本指针切换配合在飞查询租约，保证并发查询不中断。
  - **MySQL 只读连接与 SSRF 防护**：支持三步向导式数据源接入与实时表/字段结构探测、Fernet 密文凭证存储、SSRF 内网/元数据拦截及引用删除保护。
  - **全栈安全隔离**：Argon2id + 一次性邮箱验证/重置 + JWT/HttpOnly Refresh 轮换、全路由 `owner_id` 隔离、`sqlglot` AST 只读 SQL 门禁（无直连 SQL 执行入口）、MinIO 私有 Bucket 鉴权下载与 7 节点 `QueryTrace` 全链路可观测。

---

## 系统架构与技术栈

```mermaid
flowchart LR
  Web["React 18 + AntD 5 + ECharts 5<br/>Dev :5173 / Prod Nginx :8080"] -->|/api/v1 REST & SSE| API["FastAPI 模块化单体<br/>apps/api (:8000)"]
  API -->|Intent / Supervisor / S0-S3| Agents["Multi-Agent & Attribution<br/>LMDI/Shapley + AST Sandbox"]
  API -->|元数据 & imported 物理表 & HNSW 向量| PG[("PostgreSQL 16<br/>pgvector (:5432)")]
  API -->|私有上传 & 导出对象| MinIO[("MinIO Private S3<br/>(:9000 / :9001)")]
  API -->|任务入队 & SSE Streams| Redis[("Redis 7<br/>Broker + Streams (:6379)")]
  Redis --> Worker["Celery Worker<br/>异步导入/替换/导出"]
  Worker -->|物化物理表 & 状态落库| PG
  Worker -->|对象读写| MinIO
  API -->|SMTP 激活/重置邮件| Mailpit["Mailpit (:1025 / :8025)"]
  API -.->|只读受限 Schema/查询| MySQL[("外部 MySQL 只读库")]
```

| 层级 | 技术选型 | 说明 |
|---|---|---|
| 前端 SPA | React 18, TypeScript, Vite 6, Ant Design 5, React Router 6, TanStack Query, Zustand 5, ECharts 5 | 三步向导接入、极简对话工作区、7 节点 `QueryTrace` 抽屉、V1.5 语义治理与公式拆解 UI |
| 后端 API | FastAPI, Pydantic v2, SQLAlchemy 2, Alembic (`0001`–`0006`), SQLGlot, PyJWT, Argon2-CFFI | 模块化单体、POST SSE 流式推送、同会话原子锁、敏感日志脱敏与统一错误信封 |
| AI 与检索 | `IntentAgent` / `Supervisor` / `AnalysisAgent`, `pgvector` HNSW + N-gram RRF, LMDI/Shapley, AST Sandbox | 轻重模型分层调度、Schema 剪枝、受控 Bounded ReAct、多轮 `PlanPatch` |
| 异步与存储 | Celery 5, Redis 7 (Broker + Streams), MinIO (`pgsty/minio`), openpyxl, PyMySQL | 大文件异步导入/CoW 替换、Redis Streams + DB 断点续传、私有签名下载 |
| 数据库 | PostgreSQL 16 (`pgvector/pgvector:pg16`, psycopg3) | 业务元数据、`imported` 版本化物理表、`semantic_embedding` 向量表 |
| 评测与交付 | `scripts/eval/` 6D Harness, `pytest`, `ruff`, `tsc`, GitHub Actions, Nginx + Prod Compose | 40 题真实数据集 6D 评测与消融对比、非 root 容器镜像与一键 E2E 冒烟脚本 |

---

## 开发进度与里程碑

| 阶段 | 范围 | 状态 | 核心交付与验收覆盖 |
|---|---|---|---|
| **Phase 1 · 平台基座** | `P1-01 ~ P1-08` | ✅ 已完成 | Monorepo、Docker Compose、Alembic `0001`、Argon2id 认证与 Refresh 轮换、MinIO 私有鉴权、Celery/Redis Streams/SSE 恢复、安全基线与 CI |
| **Phase 2 · 数据集与语义** | `P2-01 ~ P2-06` | ✅ 已完成 | Alembic `0002`、Excel/CSV 严格解析、CoW 原子替换与租约回收、MySQL SSRF 防护与实时表/字段探测、三步向导接入与语义权限门控 |
| **Phase 3–4 · 问数与多轮引擎** | `P3-01 ~ P4-04` | ✅ 已完成 | Alembic `0003`–`0004`、`QueryPlan` 绑定、S0–S3 策略路由、`sqlglot` AST 只读校验、Bounded ReAct 修复、多轮 `PlanPatch` 与 SSE 并发锁 |
| **Phase 5 · 分析资产与反馈** | `P5-01 ~ P5-06` | ✅ 已完成 | Alembic `0005`、我的分析（同名隔离、正式重跑、临时试算）、CSV/XLSX 授权溯源导出、三态反馈闭环与资源清理 |
| **Phase 7 · V1.5 智能体与归因** | `P7-01 ~ P7-07` | ✅ 已完成 | Alembic `0006`、Multi-Agent + `QueryTrace` 前端可视化、`pgvector` RRF 混合检索、表级规则与 SQL Staging 审核 UI、LMDI/Shapley 归因树、AST 沙箱、Celery 异步文件导入/替换 |
| **Phase 6 · 评测与生产交付** | `P6-01 ~ P6-04` | ✅ 已完成（持续扩展在线 LLM 实测） | 40 题真实 UCI 数据集 6D 评测与 4 组消融实验、非 root API/Nginx 生产镜像、`docker-compose.prod.yml` 与全链路 E2E 冒烟脚本 |

---

## V1.5 40 题 6D 评测与消融实验结果（离线确定性基线）

基于真实 **UCI Machine Learning Repository — Online Retail（516,384 条真实交易明细聚合，40 道评测用例）** 在**离线确定性基线模式**（`Fast/Strong Tokens: 0/0`，未调用外部大模型计费 API）下的 4 组消融对照实测结果如下（评测脚本与复现说明见 [scripts/eval/README.md](scripts/eval/README.md)）：

| 实验组 | 6D 综合均分 | 用例通过率 | D1 因子精度 | D2 诊断树 | D3 工具轨迹 | D5 SQL 校验 | D6 数值忠实度 | P50 延迟 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Baseline（纯底层表结构） | 62.02 | 37.5% | 0.0 | 0.0 | 81.5 | 34.0 | 89.3 | 7 ms |
| + 语义指标与表级规则库 | 73.22 | 65.0% | 0.0 | 0.0 | 82.0 | 65.0 | 89.3 | 7 ms |
| + 混合检索（Schema 剪枝） | 73.22 | 65.0% | 0.0 | 0.0 | 82.0 | 65.0 | 89.3 | 27 ms |
| 完整 V1.5（+ 归因引擎 + 统计沙箱） | **91.09** | **92.5%** | **98.1** | **100.0** | **88.1** | **92.5** | **97.3** | 27 ms |

> 注：如需在接入真实大模型（如阿里云百炼 / OpenAI 兼容网关）后运行完整在线评测与 LLM-as-Judge，请配置 `.env` 后执行 `scripts/eval/README.md` 中的在线命令：
> ```bash
> apps/api/.venv/bin/python scripts/eval/run_eval.py \
>   --base-url http://127.0.0.1:8000 \
>   --token "<YOUR_JWT>" \
>   --dataset-id "<YOUR_DATASET_ID>" \
>   --suite scripts/eval/golden_uci_online_retail.json
> ```

---

## 快速开始

### 1. 本地开发环境（Docker Compose）

```bash
cp .env.example .env
docker compose up -d --build
```

| 服务 | 容器名 | 端口 / 地址 | 用途 |
|---|---|---|---|
| Web 前端 | `datapilot-web` | `http://localhost:5173` | React SPA（内置 `/api` 代理至 API） |
| FastAPI 后端 | `datapilot-api` | `http://localhost:8000` / `/docs` | REST & SSE 接口、健康检查 `/healthz` |
| Celery Worker | `datapilot-worker` | — | 后台异步大文件导入/替换/导出任务 |
| Mailpit 邮件沙箱 | `datapilot-mailpit` | `http://localhost:8025`（SMTP `1025`） | 本地开发查看激活邮件与重置密码邮件 |
| MinIO 控制台 | `datapilot-minio` | `http://localhost:9001`（S3 API `9000`） | 私有对象存储管理（默认 Bucket `datapilot-private`） |
| PostgreSQL 16 | `datapilot-postgres` | `localhost:5432` | 主业务库、`imported` 物理表、`pgvector` |
| Redis 7 | `datapilot-redis` | `localhost:6379` | Celery Broker、Streams 事件与限流 |

### 2. 生产部署栈（非 root API + Nginx 静态托管）

```bash
# 确保 .env 已设置 APP_ENV=production 及强随机密钥与数据库密码
docker compose -f docker-compose.prod.yml up -d --build
```

生产栈由 `apps/web/Dockerfile` 多阶段构建并托管于 `nginxinc/nginx-unprivileged`（默认映射宿主 `WEB_PORT=80` 至容器 `8080`），`api` 与 `worker` 均以非 root `datapilot` 用户运行。

---

## 测试、评测与安全验证

```bash
# 1. 后端代码检查与全量测试（SQLite 快速验证）
apps/api/.venv/bin/ruff check apps/api
apps/api/.venv/bin/pytest -v apps/api/tests

# 2. 真实 PostgreSQL 16 + MinIO 全量集成测试
TEST_DATABASE_URL=postgresql+psycopg://datapilot:datapilot_dev_password@127.0.0.1:5432/datapilot_test \
TEST_MINIO_INTEGRATION=1 \
apps/api/.venv/bin/pytest -v apps/api/tests

# 3. 40 题 4 组消融实验与对比报告
apps/api/.venv/bin/python scripts/eval/run_eval.py --run-ablations --out-dir scripts/eval/reports/ablations
apps/api/.venv/bin/python scripts/eval/run_eval.py \
  --compare scripts/eval/reports/ablations/baseline.json scripts/eval/reports/ablations/full_v15.json \
  --markdown-out scripts/eval/reports/ablations/diff.md

# 4. 实时容器环境端到端 E2E 冒烟验证（注册/Mailpit 激活/导入/规则指标/SSE 问数/QueryTrace/Staging 确认/清理）
apps/api/.venv/bin/python scripts/verify_e2e_smoke.py

# 5. 前端类型检查、生产构建与安全基线检查
./apps/web/node_modules/.bin/tsc --noEmit -p apps/web/tsconfig.json
./apps/web/node_modules/.bin/vite build apps/web
python3 scripts/check_security_baseline.py
```

---

## 仓库结构

```text
DataPilot/
├── .github/workflows/ci.yml        # GitHub Actions CI（ruff、SQLite/PostgreSQL pytest、web build、安全检查）
├── apps/
│   ├── api/
│   │   ├── Dockerfile              # 非 root Python 3.11 API/Worker 镜像
│   │   ├── alembic/versions/       # 0001~0006 完整数据库迁移
│   │   ├── app/
│   │   │   ├── core/               # 配置、crypto、脱敏日志、存储封装、错误信封、安全与限流
│   │   │   └── modules/            # identity / storage / datasets / semantics / workers / query / analysis / feedback / workspace / system
│   │   └── tests/                  # 覆盖 AC-01~AC-68 与异步 Worker 的完整单测与集成测试
│   └── web/
│       ├── Dockerfile              # 多阶段 Vite 构建 + Nginx 非 root 托管镜像
│       └── src/                    # React + AntD 5 + ECharts 5 工作台、三步数据接入、对话/Trace、V1.5 语义管理
├── docs/
│   ├── PRD_SDD_ANALYSIS.md         # PRD / SDD 核心摘要与红线
│   └── baseline/                   # PRD v1.5、SDD v1.3、决策冻结记录（D01-D17/P01-P10）、Backlog、验收矩阵（AC01-AC68）
├── infra/
│   ├── nginx/default.conf          # 生产 Nginx 配置（SPA 路由、SSE 代理无缓冲、上传限制）
│   └── postgres/init.sql           # PostgreSQL uuid-ossp / vector 扩展与 imported schema 初始化
├── scripts/
│   ├── check_security_baseline.py  # 密钥/环境文件追踪安全门禁
│   ├── verify_e2e_smoke.py         # 实时栈端到端 E2E 验证脚本
│   └── eval/                       # UCI 真实数据 6D 评测与 4 组消融实验框架
├── docker-compose.yml              # 本地开发环境全栈编排
└── docker-compose.prod.yml         # 生产环境非 root 全栈编排
```
