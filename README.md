# DataPilot · 通用 AI 智能数据分析工作台

> 基于 [PRD V1.4](file:///D:/work/workspace/DataPilot_开发基线/DataPilot_PRD_v1.4_产品需求文档.md) 与 [SDD V1.2](file:///D:/work/workspace/DataPilot_开发基线/DataPilot_SDD_v1.2_软件设计文档.md)（决策冻结基线 `D-01～D-13`、`P-01～P-10`）搭建的本地 Monorepo 工程。

## 技术架构总览

- **前端 (`apps/web`)**：React 18 + TypeScript + Vite + Ant Design 5 + React Router + TanStack Query + Zustand + ECharts 5
- **后端 (`apps/api`)**：FastAPI + Pydantic v2 + SQLAlchemy 2 + Alembic + SQLGlot + Celery + Redis Streams + MinIO + PostgreSQL (pgvector)
- **部署基础设施**：Docker Compose（`postgres`, `redis`, `minio`, `api`, `worker`, `web`）

## 目录结构

```text
DataPilot/
├── apps/
│   ├── api/                  # FastAPI 模块化单体 + Celery Worker
│   │   ├── alembic/          # 数据库迁移配置
│   │   ├── app/
│   │   │   ├── core/         # 配置、预算、统一错误码、数据库与安全底座
│   │   │   └── modules/      # identity / datasets / semantics / query / analysis / feedback / workers / workspace / system
│   │   └── tests/            # 接口与契约测试骨架
│   └── web/                  # React + Ant Design + ECharts 前端工程 & 全链路交互原型
├── docs/
│   └── PRD_SDD_ANALYSIS.md   # PRD V1.4 & SDD V1.2 深度分析与开发启动手册
├── infra/
│   └── postgres/init.sql     # PostgreSQL 扩展、imported schema 与角色隔离说明
├── .env.example              # 环境变量与 D-06/P-10 可配置资源预算模板
├── docker-compose.yml        # 本地容器编排（PostgreSQL+pgvector / Redis / MinIO / API / Worker / Web）
└── package.json              # 根快捷脚本
```

## 快速启动前端交互原型

当前 `apps/web` 已内置完整的状态化交互原型引擎，覆盖认证（P-01）、工作台（FR-09）、Excel/CSV 严格导入与 MySQL 连接复用（P-02/P-08/P-09）、语义管理（FR-03）、三栏智能问数与 SSE 流式状态及同会话互斥（P-03/P-04）、分析资产保存/重跑/试算（P-07/D-08）、CSV/XLSX 溯源导出（P-05）和三态反馈闭环（P-06）。

```bash
cd D:\work\workspace\DataPilot\apps\web
pnpm install
pnpm dev
```

或在根目录执行：

```bash
pnpm run dev:web
pnpm run typecheck:web
pnpm run build:web
```

## 后端与基础设施说明

- 后端依赖清单与模块契约位于 `apps/api/pyproject.toml` 与 `apps/api/app/modules/`。
- 容器编排位于 `docker-compose.yml`（需安装 Docker Desktop / Docker Engine 后执行 `docker compose up -d`）。
- 完整分析文档请参阅 `docs/PRD_SDD_ANALYSIS.md`。
