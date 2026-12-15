# DataPilot

**用自然语言查询 MySQL、Excel 和 CSV，核对每个答案的计算依据。**

[快速开始](#快速开始) · [试问一个问题](#试问一个问题) · [多表问数](#多表问数) · [架构](#架构) · [评测](#评测) · [开发与部署](#开发与部署)

> 买过家居商品的订单，整单成交额是多少？每张订单只算一次。

这个问题涉及商品、订单明细和订单头三张表。只加总家居商品行会漏掉同单的其他商品，直接关联后累加整单金额又可能重复计数。DataPilot 用已确认的表关系检查关联键和聚合粒度，用户可以在回答中展开「计算依据」，核对来源表、统计范围和结果行数。

## 快速开始

需要 Docker 和 Docker Compose。首次运行请在本地配置模型服务。

```bash
git clone https://github.com/xg-debug/DataPilot.git
cd DataPilot
cp -n .env.example .env
```

编辑 `.env`，填入 `LLM_API_BASE`、`LLM_API_KEY` 和 `LLM_MODEL`，按所用服务核对 `LLM_FAST_MODEL` 与 `LLM_STRONG_MODEL`。如需向量检索，配置 `EMBEDDING_*`。请勿提交密钥。在线问数可能将问题、授权元数据和必要统计证据发送给配置的模型服务。

```bash
docker compose up -d --build
docker compose ps
```

已有镜像和配置时，直接运行 `docker compose up -d --no-build`。API 启动时自动执行数据库迁移。

打开 [DataPilot](http://localhost:5173) 注册，在 [Mailpit](http://localhost:8025) 查收验证码。若页面无法连接后端，检查 [API 健康状态](http://localhost:8000/healthz) 或运行 `docker compose logs --tail=80 api`。

## 试问一个问题

1. 在「数据集」上传仓库自带的 [UCI 零售样例](scripts/eval/data/uci_online_retail_real.xlsx)，选择 `MonthlyCountrySales` 工作表。
2. 新建问数，选择刚创建的数据集，依次发送下面的问题。
3. 在回答中核对统计范围，切换图表或展开执行追踪。追问请沿用同一会话。

| 想了解什么 | 示例问题 |
| --- | --- |
| 数据范围 | 这张表覆盖哪些月份？每行代表什么？ |
| 按条件汇总 | 2011 年 10 月 Germany 的已完成订单 GMV 是多少？ |
| 延续上轮条件 | 只把月份换成 11 月呢？ |
| 核对占比 | 按区域统计已完成订单 GMV，Europe 占所有区域的百分之几？ |

样例来自 [UCI Online Retail](https://archive.ics.uci.edu/dataset/352/online+retail)，加工方式与许可见[数据说明](scripts/eval/README.md)。普通上传不会自动创建评测脚本中的业务指标和规则。

## 多表问数

- **已有多张表**　默认按问题自动选表。可在「问数范围」限定候选表，或恢复自动选表。
- **只有一张 MySQL 表**　遇到缺少字段的提示，点击「查看可补充的表」。系统在当前连接中匹配表名、字段和注释，并沿外键推荐中间表。确认补表会扩展该数据集的可用范围。
- **关系有歧义**　在语义管理中核对关联键和关系类型，确认后再提问。未确认关系和未审核的 SQL 示例不会用于模型问数。

<details>
<summary>连接 Docker Desktop 宿主机上的 MySQL</summary>

在 Docker Desktop 上，将数据库端口发布到本机，进入「数据集 → MySQL」填写主机 `localhost`、端口 `3306`、库名和仅有目标表读取权限的账号。测试通过后选择表并创建数据集。查询实时读取源库，账号需允许来自 Docker 的连接。

开发编排将 `localhost`、`127.0.0.1`、`::1` 和 `host.docker.internal` 解析到 Docker 宿主机的私有 IPv4 地址。请勿直接填宿主机内网 IP。此例外仅在 `APP_ENV=development` 且端口与 `MYSQL_DOCKER_HOST_PORT` 匹配时启用，开发编排默认值为 `3306`。仅在可信的本地开发环境使用，所有可登录此开发实例的用户均可尝试连接该端口，仍须通过 MySQL 认证。

如本机映射到 3307，在根目录 `.env` 设置 `MYSQL_DOCKER_HOST_PORT=3307`。端口还须在 `MYSQL_ALLOWED_PORTS` 内（默认 3306、3307、13306）。设 `MYSQL_DOCKER_HOST_PORT=0` 可关闭本机例外。修改后执行 `docker compose up -d --no-build --no-deps api worker`。无需启用全局内网访问。

</details>

## 架构

```mermaid
flowchart TD
    A[问题与会话上下文] --> B[检索授权表、指标与已确认示例]
    B --> C{模型决策}
    C -->|定义或解读| D[依据元数据或已有结果回答]
    C -->|缺少条件| E[请求澄清或补表]
    C -->|查询| F[指标编译或生成 SQL]
    F --> G[只读、权限和关联粒度检查]
    G -->|通过| H[限时执行]
    G -->|校验失败| I[按需探查与有限修复]
    H -->|可修复错误| I
    I -->|预算内| F
    I -->|预算耗尽| J[返回失败原因]
    H -->|成功| K[统计、归因与结果解读]
```

| 模块 | 实现 |
| --- | --- |
| [对话决策](apps/api/app/modules/query/chat) | FastAPI 与 Pydantic 约束模型输出，SSE 推送执行状态 |
| [语义检索](apps/api/app/modules/query/retrieval) | pgvector 与中英文 N-gram 双路召回，RRF 融合排序，沿已确认关系补充关联表 |
| [工具探查](apps/api/app/modules/query/evidence) | 按需检查字段分布、指标定义和表关系，默认最多探查 2 批、修复 SQL 2 轮 |
| [查询执行](apps/api/app/modules/query/execution) | SQLGlot 解析语法树，校验表字段权限、关联键、只读操作和执行预算 |
| [波动归因](apps/api/app/modules/query/attribution) | 根据已配置的指标定义，用 LMDI 或 Shapley 计算贡献度 |
| [交互界面](apps/web/src) | React、TypeScript、Ant Design 和 ECharts 展示对话、图表与执行依据 |

## 评测

仓库提供 40 道基础题、20 道多表专项题和 20 道零售业务题。评测分别核对查询结果、文字结论和安全行为。六维加权分仅用于诊断。

```bash
# 在仓库根目录使用已安装项目依赖的 Python 环境，默认离线执行
apps/api/.venv/bin/python scripts/eval/run_eval.py --suite scripts/eval/golden_uci_business.json --out-dir scripts/eval/reports/business-offline
```

**已知限制**　新增 20 道复杂题的在线首测中，自动修复后 10 道查询结果正确，9 道完整回答通过。4 道多轮追问均未通过。后续已调整追问上下文和分组摘要，尚未在线复测。离线模式用于检查回退行为，不能用于衡量在线模型能力。

[评测方法与复现命令](scripts/eval/README.md) · [问数流程](docs/问数流程与完成度评估.md) · [架构与产品设计](docs/DataPilot_全景架构与产品设计详解.md)

## 开发与部署

<details>
<summary>本地服务与端口</summary>

| 服务 | 容器名 | 端口 / 地址 | 用途 |
|---|---|---|---|
| Web 前端 | `datapilot-web` | `http://localhost:5173` | React SPA（内置 `/api` 代理至 API） |
| FastAPI 后端 | `datapilot-api` | `http://localhost:8000` / `/docs` | REST & SSE 接口、健康检查 `/healthz` |
| Celery Worker | `datapilot-worker` | — | 后台异步大文件导入/替换/导出任务 |
| Mailpit 邮件沙箱 | `datapilot-mailpit` | `http://localhost:8025`（SMTP `1025`） | 本地开发查看激活邮件与重置密码邮件 |
| MinIO 控制台 | `datapilot-minio` | `http://localhost:9001`（S3 API `9000`） | 私有对象存储管理（默认 Bucket `datapilot-private`） |
| PostgreSQL 16 | `datapilot-postgres` | `localhost:5432` | 主业务库、`imported` 物理表、`pgvector` |
| Redis 7 | `datapilot-redis` | `localhost:6379` | Celery Broker、Streams 事件与限流 |

</details>

### 生产部署栈（非 root API + Nginx 静态托管）

```bash
# 确保 .env 已设置 APP_ENV=production 及强随机密钥与数据库密码
docker compose -f docker-compose.prod.yml up -d --build
```

生产栈由 `apps/web/Dockerfile` 多阶段构建并托管于 `nginxinc/nginx-unprivileged`（默认映射宿主 `WEB_PORT=80` 至容器 `8080`），`api` 与 `worker` 均以非 root `datapilot` 用户运行。

---

### 测试、评测与安全验证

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
