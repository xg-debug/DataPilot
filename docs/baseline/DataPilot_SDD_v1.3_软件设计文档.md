---
title: "DataPilot 软件设计文档（SDD）"
subtitle: "V1.3 · 对齐 PRD V1.5 · V1.5 智能数据分析 Agent 架构设计稿"
author: "DataPilot 项目组"
date: "2026-12-02"
lang: zh-CN
---

# DataPilot 软件设计文档（SDD）V1.3

> **文档状态：V1.3 技术设计稿（对齐 PRD V1.5）。** 完整继承 D-01～D-13、P-01～P-10 已冻结基线，并落实 V1.5 决策 D-14～D-17 与 FR-11～FR-13 的模块、数据模型、安全沙箱、归因引擎与 6D 评测设计。  
> **约定：** 标注“已确认”的属于既定决策；“实施建议/可调整初值”属于待编码或压测验证的设计。具体模型配置默认采用阿里云百炼 OpenAI-compatible 服务，同时保留供应商可替换性。

| 文档信息 | 内容 |
|---|---|
| 产品名称 | DataPilot · 通用 AI 智能数据分析平台 |
| 文档类型 | SDD（软件设计文档） |
| 版本 | V1.3 |
| 修订日期 | 2026-12-02 |
| 上位文档 | `DataPilot_PRD_v1.5` |
| 主要决策依据 | D-01～D-13、P-01～P-10、D-14～D-17；Intent+Supervisor+双专家协同、S0～S3+Bounded ReAct、LMDI/Shapley 归因树、受限 Python 沙箱、6D 评测 |


## V1.3 修订摘要与冻结基线

本版以 **PRD V1.5** 为上位文件，**V1.0 阶段已完成 Phase 1～5 全部代码与全量测试基线**；V1.5 在保持所有安全红线、只读 AST 门禁、`DatasetVersion` CoW 与反馈审核红线不变的前提下，新增以下设计落点：

| 重点 | V1.3 设计落点 | 决策 |
|---|---|---|
| 多 Agent 与百炼分层 | 新增入口 `IntentAgent`（单次轻模型 + 规则降级）+ `Supervisor` 分发至 `QueryAgent`/`AnalysisAgent` + `Harness` 预算守卫；默认阿里云百炼 `qwen-turbo`（轻）/`qwen-plus`（强）/`text-embedding-v3`（向量）；全链路 `query_trace` 落库 | D-14 |
| `pgvector` 混合检索与规则 | 统一 `semantic_embedding` 表（HNSW + RRF 融合重排），覆盖 Schema Linking 剪枝与语义/SQL 示例召回；新增 `semantic_rule` 表级必带过滤规则；对话高赞 SQL 进 `sql_example` Staging 队列（`DRAFT`），仍须人工确认启用 | D-15 |
| 声明式归因树与沙箱 | `metric_definition` 扩展乘法/加法/比率拆解（乘法强校验恒等式）；归因引擎采用 LMDI + 连环替代边界兜底（`max_depth<=3`、Top-2 剪枝、子 SQL 全过 `SqlGuard`）；`python_analyze` 采用 AST 白名单 + 无网子进程（`<=5000` 行/5s/256MB） | D-16 |
| 6D 自动化评测 | `scripts/eval/` 构建消费 SSE/`query_trace` 的 6D 意图感知评测 Harness + 7 节点失败归因 + `badcases/` 自动归档 + `--compare` 消融对比脚本 | D-17 |

| 重点 | V1.2 设计落点 | 决策 |
|---|---|---|
| 账号 | 邮箱验证后激活、邮件找回密码、JWT 刷新会话轮换与撤销 | P-01、D-11 |
| 文件解析 | CSV 三种编码处理、只收 XLSX、多 Sheet、隐藏 Sheet 显式选择、重复列名/类型错误阻断 | P-02 |
| 问数 | 同会话原子互斥执行、澄清续答例外、不同会话遵守全局预算 | P-03、D-06 |
| SQL | 对用户只读展示与复制，禁止任意 SQL 编辑执行 API | P-04 |
| 导出 | CSV/XLSX；完整/当前展示；Excel 版本、MySQL 重新查询时间、快照模式明确记录 | P-05 |
| 反馈 | `PENDING / RESOLVED / CLOSED`，关闭可重新打开；人工核验案例后生效 | P-06 |
| 我的分析 | 独立 ID，名称不唯一；同名提示不覆盖；正式重跑与临时执行隔离 | P-07、D-08 |
| Excel 替换 | 查询绑定物理版本、引用释放后清理；切换失败旧版有效 | P-08、D-02 |
| MySQL 连接 | 删除数据集只解除引用；引用非零禁止删除连接；零引用需显式删除 | P-09 |
| 限额 | 上传初始建议 100MB；表/行/耗时均配置化并由压测锁定 | P-10、D-06/D-09 |

**冲突检查**：无阻断性产品冲突。旧文档中“认证邮件待定”“文件本地或 MinIO 二选一”“同名分析是否唯一”“用户可编辑 SQL”“P 项尚未批准”等表述在本版废止。保留的实现建议（邮件时效、数据锁类型、索引与具体容量）仍需 PoC/安全测试，不改变产品规则。

## 0. 设计目标和实现边界

### 0.1 设计目标

- 以 FastAPI 模块化单体构建后端，优先保证端到端问数可用、权限明确和故障可恢复；V1 不拆成多微服务。
- 让 Excel/CSV 与 MySQL 使用统一的数据集、元数据和 QueryPlan 接口；实际查询始终在单一物理执行域内进行。
- 通过 S0 Compiler、S1 Direct、S2 Plan-First、S3 Divide-and-Conquer 和 Bounded ReAct 构建自适应 SQL 生成执行链。
- SQL 验证直接整合于 Generator 与 Executor；不用首版实现通用 SQL 语义证明器。
- 实时问数使用 FastAPI 直接 SSE，耗时后台作业使用 Celery + Redis；持久任务状态存 PostgreSQL。
- 历史错误与用户反馈可沉淀为经确认的 SQL 示例，并支持后续检索增强和离线评测。

### 0.2 非目标

跨数据源联邦 JOIN、行级动态授权系统、跨用户共享、在线模型训练、通用 SQL 等价证明、对每个请求并行运行所有生成策略、浏览器端直接访问数据源均不属于 V1。

### 0.3 术语和安全不变量

| 术语/不变量 | 说明 |
|---|---|
| `ExecutionDomain` | 一个 QueryPlan 绑定一个物理数据库执行域：内部 PostgreSQL 或一个 MySQL 连接 |
| `ResolvedQueryPlan` | 语义与字段 ID 已绑定的规范化业务查询计划 |
| `SQLConstructionPlan` | S2/S3 内部的 SQL 结构规划，不替代业务 QueryPlan |
| `SQLCandidate` | 含 SQL、参数、策略及生成元数据的候选，不直接表示安全 |
| `SqlGuard` | 对 AST、权限、范围、资源进行可执行的程序校验；LLM 自检不能绕过 |
| `QueryAttempt` | 一次实时问数尝试或澄清后继续的尝试；可有多个 SQL 候选/修复记录 |
| `SemanticRevision` | 数据集级业务语义修订号；关键资产保留必要修订号/快照 |
| `ProgressEvent` | SSE 进度事件；普通问数与后台 Worker 使用不同事件来源 |

## 1. 技术架构和运行环境

### 1.1 技术选型

| 层 | 技术 | 用途 |
|---|---|---|
| 前端 | React + TypeScript + Vite | Web SPA |
| UI | Ant Design | 表单、表格、抽屉和后台界面 |
| 路由/状态 | React Router、TanStack Query、Zustand | 路由、服务端缓存、轻量状态 |
| 图表/关系 | ECharts、AntV X6 | 数据结果图、可选关联编辑器 |
| API | FastAPI + Pydantic v2 | REST、流式 SSE、数据契约 |
| 元数据与业务库 | PostgreSQL | 用户、数据集元数据、语义、查询、分析及内部 Excel 表 |
| 向量检索 | pgvector（优先复用 PostgreSQL） | 精选 SQL 示例和术语的 Embedding 检索 |
| SQL Compiler | SQLAlchemy Core | S0 确定性构造、绑定参数和方言输出 |
| SQL AST | SQLGlot | 解析、AST 白名单及元数据引用检查 |
| 背景任务 | Celery + Redis Broker | 导入、替换、导出、Schema 刷新、向量生成 |
| 进度推送 | Redis Streams + FastAPI SSE | Worker 进度传输；PostgreSQL 为权威状态 |
| 文件存储 | MinIO + 私有 Bucket + 受控签名 URL | **D-12 已确认**：Excel/CSV 上传原件、临时对象及导出文件；服务端授权后访问 |
| LLM | 平台统一配置 OpenAI-compatible API（默认阿里云百炼） | 轻模型 `qwen-turbo`（意图/摘要）+ 强模型 `qwen-plus`（SQL/归因/脚本） |
| Embedding | 独立 OpenAI-compatible 模型接口（默认阿里云百炼） | `text-embedding-v3`（维度锁定 `1024`），写入 `pgvector` HNSW 索引 |
| 二次统计沙箱 | Python `ast` 静态白名单 + 无网隔离子进程 | 对授权小结果集（`<= 5000` 行）运行受限 Pandas/NumPy 分析 |
| AI 评测框架 | 独立 Python Harness (`scripts/eval/`) | 6D 意图感知打分、7 节点失败归因、`badcases/` 归档与 `--compare` 消融对比 |

### 1.2 部署结构

![DataPilot 总体技术架构](diagrams/sdd_system_architecture.png)

后端为模块化单体，Web、API、Worker、PostgreSQL、Redis 与 MinIO 均通过 Docker Compose 进行开发部署，正式环境部署在 Linux（D-13）。用户自有 MySQL 仅由 API 的受限查询执行组件通过配置的只读连接访问。正式部署不得将数据库直接开放到公网上供前端访问。

### 1.3 三条关键执行链

1. **实时问数**：React POST 请求→FastAPI Orchestrator→语义解析/SQL 生成→安全校验→受限 SQL Executor→结果处理→当前 HTTP 流直接 SSE。无需经 Redis/Celery 转发问数 Token 或阶段事件。
2. **后台长任务**：React 提交导入/替换/导出→API 创建 PostgreSQL 任务记录→Celery 排队→Worker 执行→PostgreSQL 更新状态+Redis Streams 写增量进度→FastAPI SSE 推送至 React。
3. **知识使用**：Schema/语义资产/精选 SQL 示例→授权过滤→QueryPlan 和知识上下文→S0～S3；用户反馈关联已有 query_execution，并在创建者确认后成为可检索示例。

## 2. 后端模块划分与职责

| 包 | 核心职责 | 对应 PRD |
|---|---|---|
| `identity` | 注册、登录、授权上下文、账号资源隔离 | FR-01 |
| `datasets` | 数据源管理、Excel/CSV 导入、MySQL Schema、Schema 修订 | FR-02 |
| `semantics` | 术语、指标、表关系、SQL 示例、知识检索 | FR-03/08 |
| `query.planner` | QueryIntent、QueryPlan、PlanPatch、语义绑定 | FR-04 |
| `query.agents` | `IntentAgent`、`Supervisor`、`QueryAgent`、`AnalysisAgent`、`Harness` 预算守卫 | FR-04/11/12 |
| `query.retrieval` | `pgvector` + 词面 RRF 混合检索、Schema Linking 表剪枝与语义/示例召回 | FR-03/13 |
| `query.routing` | SQLStrategyRouter、预算、RecoveryPolicy | FR-04/05 |
| `query.generators` | S0 Compiler、S1 Direct、S2 Plan-First、S3 Divide | FR-05 |
| `query.evidence` | 受限 ReAct 工具与证据缓存 | FR-05 |
| `query.attribution` | 声明式指标公式恒等式校验与 LMDI/Shapley 波动归因树引擎 | FR-11 |
| `query.sandbox` | AST 白名单校验 + 无网隔离 Python 二次分析沙箱 | FR-12 |
| `query.execution` | SqlGuard、SQL 执行、结果处理、失败记录 | FR-05/06 |
| `query.streaming` | 直连 SSE 事件、取消、阶段上报 | FR-04/05 |
| `scripts/eval` | Golden Dataset、6D 意图感知评测 Harness 与 7 节点失败归因 | D-17 |
| `analysis` | 保存分析、快照、重跑、另存为、失效处理 | FR-07 |
| `feedback` | 查询反馈、错误归因、案例候选关联 | FR-08 |
| `workers` | Celery 导入/刷新/导出、进度、失败恢复 | FR-02/06/10 |
| `system` | 模型配置、系统预算、审计与健康检查 | FR-01/10 |

**组件设计原则**：生成策略只返回 SQLCandidate，不自行访问数据库执行原始 SQL；SqlGuard/Executor 是唯一允许访问源数据库的执行入口。模型工具调用统一经 EvidenceAgent 的工具白名单，不直接拥有任意 SQL 连接。

## 3. 数据模型与存储设计

### 3.1 逻辑 ER 关系

![DataPilot 核心 ER 关系图（简化）](diagrams/sdd_data_model.png)

数据模型既要覆盖数据集与语义，也要覆盖实时查询和后台任务。为降低首版复杂度，不单独建设 `error_case` 多级状态机或统一 `knowledge_review` 表；错误由查询执行记录与用户反馈承载。

### 3.2 主数据与元数据表

| 表 | 主字段（建议类型） | 关键约束与索引 |
|---|---|---|
| `app_user` | id UUID、email VARCHAR、password_hash TEXT、status(`PENDING_EMAIL/ACTIVE/DISABLED`)、email_verified_at、created_at | email 规范化唯一；登录校验邮箱已激活；密码散列 |
| `auth_email_token` | id、user_id、token_hash、purpose(`VERIFY_EMAIL/RESET_PASSWORD`)、expires_at、consumed_at、created_at | 只存 Token 哈希/摘要；单次使用、用途隔离、速率限制 |
| `auth_refresh_session` | id、user_id、jti_hash、expires_at、revoked_at、rotated_from_id | HttpOnly Cookie 会话轮换/注销/找回密码后撤销 |
| `datasource` | id UUID、owner_id、kind、name、config_ciphertext、status、last_checked_at | owner_id+name 索引；密码加密存放 |
| `dataset` | id UUID、owner_id、datasource_id、name、active_version_id、schema_revision INT、semantic_revision INT、status | `active_version_id` 指向已校验版本；owner_id 列表索引 |
| `dataset_version` | id、dataset_id、revision、physical_schema、status、committed_at、retired_at | 物理表 Copy-on-Write 版本，更新指针原子切换 |
| `dataset_version_ref` | id、version_id、query_attempt_id、expires_at、released_at | 已启动查询持有版本引用/租约；回收需验证无活跃引用 |
| `dataset_table` | id UUID、dataset_id、physical_schema、physical_name、display_name、row_estimate、active_revision | dataset_id+physical_name 索引 |
| `dataset_field` | id UUID、table_id、physical_name、data_type、nullable、is_query_allowed、metadata_json JSONB | table_id+physical_name；禁止字段不能进入 Context |
| `table_relation` | id UUID、dataset_id、join_keys JSONB、cardinality、status、revision | 两侧字段必须属于同一执行域 |
| `semantic_term` | id UUID、dataset_id、name、aliases JSONB、target_type、target_id、status、revision | dataset_id+name 索引 |
| `semantic_rule`（V1.5） | id UUID、dataset_id、table_id、name、filter_spec_json JSONB、description、status、affected_reason、revision | 表级必带口径过滤规则；审核启用后注入检索与生成上下文 |
| `metric_definition` | id UUID、dataset_id、name、aggregation、field_id、filters JSONB、formula_type、decomposition_json JSONB、attribution_dimensions_json JSONB、status、revision | 审核后才可用于正式指标；乘法公式须过恒等式校验 |
| `sql_example` | id UUID、dataset_id、question、sql_text、dialect、source(`MANUAL/STAGING_FROM_TURN/FEEDBACK_FIX`)、source_turn_id、status、schema_revision、semantic_revision | 仅 active 且 `human_confirmed=true` 可召回 |
| `semantic_embedding`（V1.5） | id UUID、owner_id、dataset_id、target_type(`TABLE/FIELD/METRIC/TERM/RULE/SQL_EXAMPLE`)、target_id、content_text、content_hash、embedding vector(1024)、embedding_model、updated_at | PostgreSQL 建 HNSW 余弦索引；SQLite 单测回退 JSON 向量 |

`table_relation.join_keys` 在 V1 可保留结构化数组（如 `[{left_field_id,right_field_id}]`），API 必须验证两端字段引用有效，支持复合键但不允许任意 SQL 条件字符串。指标 `filters` 只支持限定的运算符/字段 ID/值类型，不能存任意可执行 SQL 文本。

### 3.3 问数与分析表

| 表 | 主字段（建议类型） | 用途 |
|---|---|---|
| `query_session` | id、owner_id、dataset_id、title、created_at、deleted_at | 会话绑定数据集 |
| `query_turn` | id、session_id、question、parent_turn_id、status、created_at | 用户一轮问数/追问 |
| `query_attempt` | id、turn_id、attempt_no、status、started_at、ended_at、error_code | 澄清后继续/重试的执行尝试 |
| `query_plan_version` | id、turn_id、version_no、plan_json JSONB、schema_revision、semantic_revision | 不可变 Plan 快照 |
| `query_execution` | id、attempt_id、strategy、sql_redacted、bind_params_cipher_or_ref、duration_ms、rows_returned、status、error_code | SQL 生成、执行与修复审计；完整参数严格受限 |
| `query_result` | id、execution_id、result_location、schema_json、row_count、created_at、expires_at | 结果与快照引用，实际大数据不塞入行 JSON |
| `query_clarification` | id、turn_id、question_text、answer_text、status | 澄清输入及继续请求关联 |
| `saved_analysis` | id、owner_id、dataset_id、title、plan_json、dependency_snapshot JSONB、latest_result_id、last_success_at、status | 独立分析定义/快照；**title 不设唯一约束**，同名仅前端提示 |
| `query_feedback` | id、turn_id、execution_id、owner_id、feedback_type、reason_type、comment、status、resolution_type、resolution_note、resolved_at、closed_at、reopened_at | 三态反馈；处理结论必须记录；关闭可重新打开 |
| `background_task` | id、owner_id、dataset_id、task_type、status、progress、error_code、idempotency_key、created_at、updated_at | 后台任务权威状态 |
| `export_job` | id、owner_id、execution_id、background_task_id、file_ref、format、scope、source_mode、source_dataset_version_id、export_executed_at、snapshot_id、row_count、expires_at、status | CSV/XLSX；完整/当前展示；可追踪版本与重新查询时间 |
| `query_trace`（V1.5） | id、attempt_id、owner_id、dataset_id、intent_json JSONB、routed_agent、model_tier_usage_json JSONB、retrieved_evidence_json JSONB、node_statuses_json JSONB、diagnosis_tree_json JSONB、sandbox_summary_json JSONB、total_duration_ms、created_at | 记录轻/强模型 Token 与耗时、Schema 剪枝率、7 节点状态、归因树与沙箱摘要 |

实施建议：实体 ID 使用 UUID，时间使用 UTC timestamptz 存储，展示层转换为数据集配置时区；数据库内部 Excel 数据表独立命名空间及版本表映射，禁止由 LLM 生成物理表名。

### 3.4 关键关系与生命周期

- 每个 `dataset` 归属一个用户，可绑定单一执行域；不同用户即使连接相同 MySQL 服务器，语义与查询记录依然隔离。
- `query_turn`、`query_attempt`、`query_execution` 分开，避免把用户对话、SQL 候选与真实执行混在一条记录中。
- `query_plan_version` 只新增不覆盖，为追问、失败修复和保存分析提供可追溯上下文。
- `saved_analysis.plan_json` 为正式定义快照；运行时可新建临时 Plan，不自动覆盖。
- `sql_example` 只有确认状态才检索使用；Schema/指标受影响时设为 `needs_revalidation`，不参与检索。
- PostgreSQL 的 `background_task` 记录是状态事实来源；Redis Streams 只携带进度事件而不是最终业务真相。

### 3.5 推荐的数据库索引

- `query_session(owner_id, created_at DESC)`、`query_turn(session_id, created_at)`。
- `query_attempt(turn_id, attempt_no)` 唯一；`query_plan_version(turn_id, version_no)` 唯一。
- `saved_analysis(owner_id, status, updated_at DESC)`（**不**对 `owner_id/dataset_id/title` 建唯一约束）、`dataset(owner_id, status, updated_at DESC)`。
- `sql_example(dataset_id, status, dialect)`，向量量级达到需要时构建 pgvector ANN 索引。
- `background_task(owner_id, status, created_at DESC)`、`background_task(idempotency_key)`（按用户/任务类型限定唯一性）。
- 导出文件的物理路径不能作为绕过用户权限校验的永久公开链接。

## 4. 数据接入与 Schema 修订

### 4.1 Excel/CSV 创建流程

1. API 验证文件类型/大小，写入受控临时存储，创建 `background_task=QUEUED`。
2. Celery Worker 流式解析工作簿或 CSV；Sheet 名、字段名做规范化并保留显示名称；检测空表、重复列名、类型冲突、异常日期、超长文本等。
3. 建立内部 PostgreSQL 新物理版本表，批量写入并校验行数、字段类型、失败数；不静默舍弃错误行。
4. 所有 Sheet 校验完成后，在同一受控元数据事务中切换数据集指针；提交成功后清理旧版本（可延迟清理，避免在飞查询被切断）。
5. Worker 写进度、错误码和最终状态；前端通过 SSE 接收。

**P-02 解析契约**：CSV 解码尝试 UTF-8/UTF-8 BOM/GB18030，无法保证可靠判别时由用户选择编码；错误编码不可默默替换非法字节。Excel 只接收 `.xlsx`；列出所有 Sheet，隐藏 Sheet 默认未勾选、用户显式选中才导入。表头重复（含规范化名称冲突）应报错并中止正式导入；完全空白行允许跳过并统计；非空数据中的类型转换异常必须提示原位置并阻止事务提交，禁止部分成功掩盖丢失。通过预览的样例数据不能替代全量校验。

**P-10 预算契约**：文件大小、Sheet/表数量、单表和总行数、数据解析/写入任务耗时均由配置提供上限，文件 100MB 仅初始建议；Worker 和 API 双端检查，超限时拒绝/失败回滚并输出受控错误码，阈值通过代表性文件压测冻结。

### 4.2 原子替换方案（D-02）

![Excel 原子替换与进度推送](diagrams/sdd_excel_replace.png)

推荐采用 **copy-on-write / 版本切换**：`dataset_table` 的有效物理表引用始终指向一组已校验的数据表。新版本未完成导入前，旧版本表和元数据仍为有效快照。全部校验通过后，事务提交“版本指针 + schema_revision”，再对旧版本进行安全回收。失败则保留旧版本且可记录失败任务。

需要关注并发读：切换时已开始的旧查询应继续使用其绑定的版本快照，旧物理表直到活跃查询结束或安全清理窗口才移除。不能“先 TRUNCATE 旧表再尝试写入新数据”。

**P-08 查询版本协议**：请求受理时在一致的事务边界读取 `active_version_id` 并建立版本引用/租约，然后才发起 SQL；已受理请求在切换完成后仍访问原物理版本，新请求在切换提交后绑定新版本。失败从未修改 `active_version_id`。旧版删除采用 `retired + no-active-refs + grace/cleanup` 规则，后台清理必须与取消、超时、Worker 崩溃后的租约恢复兼容；版本被删后不得用新版静默替换旧版导出。

### 4.3 Schema 兼容性处理（D-07）

- 生成 Schema Diff：新增字段、删除字段、字段类型变化、表更名/删除、主外键变化。
- 对语义资产建立轻量依赖引用（字段 ID、关系 ID、指标 ID）；仅受影响的指标、关联、SQL 示例和保存分析标记 `needs_revalidation`。
- 不受影响的术语与指标继续可用；新增字段可产生 AI 推荐草稿。
- 自动重命名推断只用于提示，未经创建者确认不得直接修改正式指标或关联。
- 保存分析在重跑前检查依赖版本与当前 Schema；不兼容时返回明确的修复提示。

### 4.4 MySQL 只读连接

- 由后端连接池访问 MySQL，连接密钥仅在服务端加密存储；只允许用户配置可达且有权使用的目标。
- 校验只读授权尽量通过元数据或测试执行上下文；检查不足时提示风险，但 SqlGuard 与数据库最小权限不变。
- 获取表/字段/注释/主外键及可用索引元数据；源库数据保持在 MySQL，不进行全量复制。
- Schema 刷新可由后台 Worker 执行；版本变更与 Excel 同样进行差异比对。
- 防止服务器端请求伪造（SSRF）：对主机地址、私网访问策略、端口白名单和网络出口做后端配置控制；连接超时，避免无限重试。
- **P-09 连接引用与删除**：`datasource` 到 `dataset` 为可复用的一对多；`DELETE dataset` 仅撤销所属数据集的引用和资产，不自动销毁 `datasource`。`DELETE datasource` 需行锁/约束检查关联数据集数；大于 0 返回 `DATASOURCE_IN_USE`，等于 0 也需用户单独显式确认才能删密文。多请求并发创建数据集/删除连接须事务防竞态；严禁数据库外键级联破坏其他数据集。

## 5. 入口意图识别、多 Agent 调度与 QueryPlan 设计

### 5.1 业务对象分层（V1.5 扩展）

1. `IntentPacket`（V1.5 新增）：入口 `IntentAgent`（单次轻模型 `qwen-turbo` 调用，失败自动降级规则解析）输出的严格 Pydantic v2 契约：`intent_type`（`data_query | attribution | deep_analysis | clarify | unsupported`）、`secondary_intents`、`confidence`、`metric_hints`、`dimension_hints`、`time_window`、`compare_window`。由 `Supervisor` 注入租户身份、版本租约与会话记忆后分发至 `QueryAgent` 或 `AnalysisAgent`。
2. `QueryIntent`：用户自然语言在目标专家内映射后的查询意图（可能尚含歧义）。
3. `ResolvedQueryPlan`：业务语义与字段 ID 已解析、明确执行域和约束的结构化契约。
4. `SQLConstructionPlan`：S2/S3 的结构性 SQL 执行方案，可拆子任务。
5. `SQLCandidate`：来自 S0～S3 的 SQL 与参数；仅经安全门控才可执行。

### 5.2 QueryPlan V1 最小 Schema（示例）

```json
{
  "plan_version": 2,
  "dataset_id": "ds_demo",
  "execution_domain_id": "domain_mysql_01",
  "query_type": "aggregation",
  "base_table_id": "tbl_orders",
  "metric_refs": [{"metric_id": "metric_recharge_amount", "alias": "recharge_total"}],
  "dimensions": [{"field_id": "field_channel"}],
  "filters": [{"field_id": "field_region", "op": "eq", "value": "华东"}],
  "time_range": {
    "field_id": "field_paid_at",
    "expression": "last_30_days",
    "timezone": "Asia/Shanghai"
  },
  "join_relation_ids": [],
  "order_by": [{"target": "recharge_total", "direction": "desc"}],
  "limit": 10,
  "schema_revision": 12,
  "semantic_revision": 6
}
```

以上字段为概念契约，生产环境使用 Pydantic v2 严格模型（禁止额外字段、限定枚举、稳定 ID 绑定）。LLM 不直接提供未审核的物理表名、数据库凭据或任意 SQL 片段。`last_30_days` 的具体时间边界在执行前依据时区和约定日历规则生成，采用半开区间 `[start,end)`，并在 `query_execution` 中保存本次实际边界。

### 5.3 指标及关联解析

- `metric_refs` 解析到创建者已确认的指标定义，常用函数支持 SUM/COUNT/COUNT DISTINCT/AVG/MAX/MIN 与简单过滤。
- `join_relation_ids` 必须属于当前数据集且已审核；关系元数据包含连接键、基数与粒度风险。
- 简单聚合若在 JOIN 后存在一对多的重复统计风险，编译器不得直接生成错误的 SUM；无法保证安全时提示不支持/澄清。
- 字段级禁问和动态数据源权限在计划解析与 SQL 执行前均执行；不信任 LLM 输出中的“已获授权”声明。

### 5.4 多轮 PlanPatch

建议支持以下限定动作：`add_filter`、`replace_filter`、`remove_filter`、`replace_time_range`、`add_dimension`、`remove_dimension`、`replace_metric`、`replace_sort`、`replace_limit`、`reset_plan`。

```json
{
  "base_plan_version": 2,
  "operations": [
    {"op": "replace_time_range", "value": {"expression": "last_7_days"}},
    {"op": "remove_filter", "target_id": "filter_region_01"}
  ]
}
```

PlanPatch 使用稳定对象 ID 与乐观版本号，不允许 LLM 任意通过 JSON Pointer 修改权限或数据源。服务端按 Base Plan 生成新快照，再进行语义绑定与权限验证。版本冲突时提示重新理解当前上下文，不覆盖旧 Plan。

## 6. 自适应 SQL 生成引擎

### 6.1 总体流程

![自适应 SQL 生成、受限 ReAct 与校验执行链](diagrams/sdd_sql_pipeline.png)

**已确认完整策略集合**：

| 策略 | 触发条件 | 输出 | 运行成本特点 |
|---|---|---|---|
| S0 Compiler | QueryPlan 在编译器能力范围内且业务语义完整 | 参数化 SQLAlchemy Core/SQLCandidate | 无额外 SQL 生成 LLM 调用 |
| S1 Direct | 简单自由查询，S0 不覆盖，语义已确定 | SQLCandidate | 通常 1 次生成调用 |
| S2 Plan-First | 中等复杂 JOIN、子查询、CTE、窗口等 | SQLConstructionPlan + SQLCandidate | 规划/生成 1～2 次调用 |
| S3 Divide-and-Conquer | 多阶段依赖、队列分析、层次聚合等 | Subtask DAG + SQLCandidate | 多步推理，成本较高 |
| Bounded ReAct | 有明确可验证证据缺口或可修复反馈 | 证据及修正候选 | 按需启用，工具预算封顶 |

S0 优先原则：如果计划已能确定性编译，不因 SQL 文本长度长就转向 LLM。ReAct 是跨 S1～S3 的工具验证能力，不是所有查询都必须经历的第五条生成路径。

### 6.2 Router 判定规则

建议先采用规则路由而非单独 LLM Router：

1. 检查语义是否可确定、用户是否有权限、执行域是否唯一；不满足则澄清/拒绝。
2. 通过 `compiler.supports(plan)` 判定 S0 覆盖；覆盖就走 S0。
3. 不覆盖且逻辑结构简单：S1。
4. 含多表 JOIN、CTE、窗口函数或较复杂的组织结构：S2。
5. 含多个相互依赖的聚合、队列/留存或多时间段对比：S3。
6. 发现可通过授权工具消除的证据缺口，可在生成前或候选生成后触发 Bounded ReAct；关键业务定义缺失仍应澄清。

结构复杂度特征建议包括 `join_count`、`aggregation_depth`、`needs_window`、`needs_subquery`、`subtask_dependencies`、`compiler_coverage`、`semantic_evidence_gap`。阈值通过独立评测集调整，不引入不可解释的“模型自评置信度阈值”作唯一判据。

### 6.3 统一生成器接口（伪代码）

```python
from typing import Protocol
from pydantic import BaseModel, ConfigDict

class SQLCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strategy: str
    sql: str
    dialect: str
    params: dict
    plan_version: int
    # 非可信声明，仅用于审计/辅助检查
    referenced_metric_ids: list[str] = []

class SQLGenerator(Protocol):
    async def generate(self, ctx: "SQLGenerationContext") -> SQLCandidate: ...

async def run_query(ctx):
    plan = await resolve_and_authorize_plan(ctx)
    ctx = await resolve_known_evidence_gaps(ctx, plan)
    strategy = strategy_router.choose(plan, ctx)
    for attempt in range(3):  # 初始 + 最多两次修复
        cand = await generators[strategy].generate(ctx)
        check = sql_guard.validate(cand, plan, ctx.identity)
        if not check.allowed:
            ctx, strategy = await recovery_policy.decide(check, ctx, strategy)
            if ctx.stop: break
            continue
        try:
            return await executor.execute_bounded(cand, ctx)
        except RecoverableSqlError as exc:
            ctx, strategy = await recovery_policy.decide(exc, ctx, strategy)
            if ctx.stop: break
    raise QueryFailed("NO_SAFE_SQL")
```

伪代码故意省略 SSE、会话持久化、数据库异常类型与取消语义；生产实现必须将 DB 执行失败纳入统一修复预算。权限拒绝、越权、来源未获批准的 JOIN 等不可通过重试自动绕过。

### 6.4 S0 Compiler

- 通过 SQLAlchemy Core 构造 AST/表达式树，再根据 MySQL/PostgreSQL 方言编译。
- 对用户值使用绑定参数；数据库标识符必须来自可信元数据白名单，不允许将用户输入当作 SQL 标识符或拼接成字符串。
- 对已审核指标的默认筛选条件、时间字段与聚合函数按结构化定义编译；输出列别名由后端安全生成。
- V1 Compiler 先覆盖单表标准查询、已确认安全的简单 JOIN、分组、排序、Top N；更复杂能力通过测试逐步扩展。
- S0 因确定性程序缺陷失败时应告警，不应静默通过 S1 替代并掩盖故障；只有明确的“不支持特性”才可回退。

### 6.5 S1/S2/S3 Prompt 契约

公共输入：用户问题、已解析 QueryPlan、当前授权 Schema、已启用指标/关联、方言、少量相关已审核 SQL 示例以及输出 JSON Schema。

公共约束：只用授权表字段、不改变已审核指标、不引入未经批准的关联、不臆造时间口径、只读、不确定时返回 `clarification_required`。要求模型在同一次生成中检查缺失过滤、JOIN 粒度和排序；`self_checks` 仅是模型声明，不构成独立验证证据。

S1 一次生成候选；S2 要求可检查的 SQLConstructionPlan（读取→过滤→关联→聚合→排序）；S3 先输出子任务依赖 DAG、每步输出粒度和组合方式，再生成 CTE/子查询 SQL。默认不为每个子任务实际执行一次源库查询。

### 6.6 混合语义检索与 Schema 剪枝（V1.5 升级）

1. **强前置过滤**：所有检索必须先按 `owner_id`、`dataset_id`、`status='ACTIVE'`（示例需 `human_confirmed=true`）及依赖有效性严格隔离过滤，禁止草稿或失效资产入池。
2. **双路召回 + RRF 融合重排（`pgvector` + 词面检索）**：
   - 使用统一 Embedding 模型（`text-embedding-v3`，维度 `1024`）将表/字段元数据块、指标、术语、表级口径规则及 SQL 示例写入 `semantic_embedding`；PostgreSQL 走 HNSW 余弦距离 `<=>` 检索，SQLite 单元测试环境自动回退纯 Python 余弦计算以保障离线快速测试通过；
   - 与中文/英文 n-gram 词面检索通过 RRF（Reciprocal Rank Fusion，`score = sum(1 / (60 + rank))`）融合重排。
3. **三类召回与 Schema 剪枝**：
   - **Schema Linking 表/字段剪枝**：多表场景按 RRF 分数筛选 Top-K 关联表与高相关字段进入 Prompt（强制保留已审核关联路径必需连接键与表级规则字段），在 `query_trace.retrieved_evidence_json` 记录 Schema 压缩率；
   - **语义与规则召回**：合并命中的指标、术语及所属表 `ACTIVE` 的 `semantic_rule` 必带过滤规则；
   - **Few-shot 示例召回**：默认取 Top 3，复杂查询最多 5 条；待审核 Staging（`DRAFT`）严禁召回。
4. **不可信参考约束**：检索结果仅作为 Prompt 上下文参考，不得覆盖系统权限、表级硬规则与 `SqlGuard` 校验。

### 6.7 Bounded ReAct 与 Harness 运行时守卫（V1.5 升级）

限定工具：`get_table_schema`、`get_column_profile`、`get_relation_info`、`get_metric_definition`、`validate_sql`、`explain_sql`、`preview_sql`。`Harness` 在多 Agent 运行期统一执行刹车守卫：

- **预算封顶**：ReAct 工具批次数（`<= 2`）、SQL 自动修复次数（`<= 2`）、归因下钻深度（`<= 3`）与子 SQL 数量（`<= 12`）、沙箱行数（`<= 5000`）与超时（`5s`）以及单轮总 Token 预算全部受 `Harness` 硬性控制。
- **鉴权不变性**：每次工具调用与归因/沙箱子步骤均由服务端重新校验 `owner_id`、数据集权限、禁止字段与版本租约；严禁依赖 LLM 声明跳过安全门控。
- **重验铁律**：任何修复或 ReAct 产生的最终 SQL 必须重新通过完整 `SqlGuard` AST 检查。

### 6.8 验证、修复与安全边界

**验证直接内嵌执行链（已确认）**：

- `Generator`：公共 Prompt 自检、已审核指标应用、基础必要条件核对。
- `SqlGuard`：SQLGlot AST 解析、方言、单条查询、只读操作白名单、表字段及数据集权限、简单关键约束与资源限制。
- `Executor`：只读数据库身份、驱动参数化执行、超时、并发、取消和查询结果封装。
- `ResultProcessor`：结果类型、分页、异常空值/截断状态及图表候选，不声称证明业务正确。
- `RecoveryPolicy`：按错误类型允许最多两次修复；权限/业务口径缺失/未审核 JOIN 禁止自动绕行。

SQLGlot 只是通用解析与 AST 工具，解析成功不保证目标数据库接受，也不等于业务语义正确。禁止把 `checks: true` 之类 LLM 输出当作授权判定。需要额外注意 MySQL 文件写入语法、带副作用的函数、锁定读和跨库引用等只读风险，最终须叠加源库最小权限及网络级限制。

## 7. SQL Executor 与结果处理

### 7.1 执行前安全检查

1. 服务端解析 SQL AST，要求单条受支持 SELECT/CTE 查询；拒绝 DDL、DML、CALL、危险函数、多语句与未批准跨库引用。
2. 从 AST 展开真实引用表与字段，在当前身份和数据集规则下校验；禁止引用另一个执行域的表。
3. 校验已确认关键业务约束（只检查可被系统可靠判断的范围）；检查不充分的高风险 SQL 不应自动标记通过。
4. 使用实际只读 DB 凭据和连接级会话限制；SQL 超时、连接取消、行数/导出资源预算生效。
5. 为每次查询记录执行 ID、策略、版本、时长、错误码和必要的审计元数据。

### 7.2 异步处理

FastAPI 事件循环中不得直接运行阻塞型数据库驱动。外部 MySQL 若使用同步驱动，放入有界线程池并设置独立数据库连接数上限；也可采用经兼容性验证的异步驱动。需要支持取消和超时，但数据库端取消能力取决于具体驱动/服务器，不以简单中断 HTTP 视为已中断 SQL。

### 7.3 结果策略

**P-04 与 P-05 用户可见约束**：SQL 详情 API 严格只读展示/复制，没有开放自由 SQL 编辑或直接执行能力；导出支持 CSV、XLSX 两格式、`FULL_RESULT / CURRENT_VIEW` 两种范围。必须额外记录 `source_mode`、Excel 版本、MySQL 重查询时间或快照时间。若重查询 MySQL 实时数据，须在结果页和下载元信息显示“重新查询导出”，不暗示与先前预览完全一致；只有真实全量保存的快照才允许以“完整历史快照”形式导出，首屏分页缓存不等于完整快照。

- SSE 只发送结果摘要与 `result_id`，不把大规模结果数据塞进 SSE。
- 表格首屏建议 200 行，后续通过分页 API 获取；图表数据由服务端按完整授权结果或适当聚合形态生成。
- 对大结果设置受控分页/缓存或重新执行方案，标注数据时间。V1 不宣称所有源数据库在多页查询间具有统一快照保证。
- 完整导出走 Worker；实际导出必须保持条件与字段权限一致，超过预算明确失败而非静默少导。
- 数据库执行成功、返回非空行并不等于业务答案被证明正确；必要时提示所使用的业务口径。

### 7.4 波动归因诊断引擎（AnalysisAgent · V1.5）

1. **声明式指标拆解与恒等式校验**：
   - `metric_definition.formula_type` 支持 `SIMPLE | MULTIPLICATIVE | ADDITIVE | RATIO`。
   - `MULTIPLICATIVE`（乘法漏斗，如 `GMV = IPVUV × CVR × AOV`）在启用或保存时强制执行符号分子分母约分恒等式检查：各因子的 `numerator / denominator` 连乘必须严格约分为 `total_col`，否则返回 `422 INVALID_METRIC_IDENTITY`。
2. **因子贡献数学分解（LMDI + 边界退化连环替代）**：
   - 设总指标从基期 $V^0 = \prod_i x_i^0$ 变化至现期 $V^1 = \prod_i x_i^1$，总变化 $\Delta V = V^1 - V^0$；
   - 默认采用对数平均迪氏指数法（LMDI）：$\Delta V_{x_i} = L(V^1, V^0) \cdot \ln(x_i^1 / x_i^0)$，其中 $L(a, b) = (a - b) / (\ln a - \ln b)$（当 $a=b$ 时取 $a$）；
   - **零值/负值/异号边界自愈**：当任一因子或总值 $\le 0$ 时自动切换至对称连环替代均值（Shapley 分解），保证 $\sum_i \Delta V_{x_i} \equiv \Delta V$ **100% 恒等收敛**，绝不抛出除零或 `NaN`。
3. **可控递归维度下钻**：
   - 受 `Harness` 硬约束：`ATTRIBUTION_MAX_DEPTH=3`、每层仅对贡献绝对值排名前 `Top-2` 的异常主分支继续沿未使用的正交维度展开、每个节点只下发 1 条按维度 `GROUP BY` 的聚合 SQL（均须过 `SqlGuard`），整轮归因子 SQL 预算 `<= 12` 条；
   - 输出结构化 `diagnosis_tree` JSON，节点保留 `node_id`、`label`、`base_value`、`curr_value`、`delta`、`contribution_pct`、`is_primary_driver` 与对应 `query_execution_id` 溯源。

### 7.5 受限 Python 数据分析沙箱（`python_analyze` · V1.5）

1. **输入数据隔离**：仅允许读取已通过 `SqlGuard` 执行出的授权小结果集（行数严格 `<= SANDBOX_MAX_ROWS`，默认 `5000`），序列化为只读临时输入文件传给沙箱，不向沙箱暴露数据库连接串、环境变量或 MinIO 凭据。
2. **AST 静态白名单门禁**：执行前由 Python `ast` 遍历语法树：
   - 仅放行 `pandas`、`numpy`、`math` 模块导入；
   - 明确禁止 `os`、`sys`、`subprocess`、`socket`、`pathlib`、`shutil`、`urllib`、`requests`、`importlib`、内置 `open`/`eval`/`exec`/`compile`/`__import__`、以及 `__subclasses__`/`__builtins__`/`__globals__` 等双下划线属性逃逸节点。
3. **无网子进程执行隔离**：在独立子进程中以受限环境运行，设置内存上限（`RLIMIT_AS = 256MB`）与超时强杀（`SANDBOX_TIMEOUT_SECONDS = 5`），标准输出仅返回结构化 JSON 摘要/表格结果与可选图表规格。

## 8. SSE 协议与查询状态机

**P-03 会话互斥**：`query_session` 内仅允许一个 `RUNNING` 的有效查询轮次；事务锁或数据库部分唯一索引/原子租约二选一落实，不能依赖前端按钮。`WAITING_CLARIFICATION` 轮次通过带 `clarification_id`、`base_plan_version`、幂等键的续答请求进入下一 attempt，不占用“新独立问数”入口；同一会话的独立提交必须返回 `SESSION_QUERY_IN_PROGRESS`（HTTP 409）。不同会话可并发执行，受用户全局并发预算（初始建议 2）限制；断连、取消及失败释放锁并写持久终态。具体事务隔离和锁实现属工程验证。

### 8.1 普通问数：FastAPI 直接 SSE

![问数与后台任务两条进度链路](diagrams/sdd_streaming_architecture.png)

建议接口使用 `POST /api/v1/query/stream`，浏览器通过 `fetch` + `ReadableStream` 读取 `text/event-stream`；原生 `EventSource` 主要用于 GET，因此 V1 不以其直接发送 POST 问数正文。

**事件类别**：`query.created`、`intent.resolved`（V1.5）、`agent.routed`（V1.5）、`stage.started`、`stage.completed`、`clarification.required`、`sql.ready`、`attribution.node`（V1.5）、`sandbox.completed`（V1.5）、`result.ready`、`trace.summary`（V1.5）、`query.completed`、`query.failed`，以及可选 `query.cancelled`。

```text
id: 1
event: stage.started
data: {"query_id":"q_01","stage":"sql_generation","timestamp":"2026-11-18T10:00:00Z"}

id: 2
event: result.ready
data: {"query_id":"q_01","result_id":"r_01","row_count":125,"preview_rows":20}

id: 3
event: query.completed
data: {"query_id":"q_01","status":"SUCCEEDED"}
```

事件必须包含 `query_id`（或 attempt_id）、事件序号与稳定阶段名称。用户可见文案由前端统一映射；内部策略名称用于开发日志与分析，不必直接暴露给普通用户。

### 8.2 状态机

| 状态 | 含义 | 可发生的后续动作 |
|---|---|---|
| `CREATED` | 已建立查询记录 | RUNNING |
| `RUNNING` | 理解、生成、执行中 | SUCCEEDED / FAILED / WAITING_CLARIFICATION / CANCELLED / INTERRUPTED |
| `WAITING_CLARIFICATION` | 关键语义待用户回答 | 用户回答后创建新的 attempt |
| `SUCCEEDED` | 本次尝试完成 | 终态 |
| `FAILED` | 执行失败或验证拒绝 | 终态，可由用户再次发起问数 |
| `CANCELLED` | 用户取消 | 终态 |
| `INTERRUPTED` | 客户端断连/服务器中断 | 终态，V1 不承诺继续流式恢复 |

客户端取消：`AbortController` 终止 SSE 读取，并通过 `POST /api/v1/query/{query_id}/cancel` 显式请求服务端取消；服务端必须做幂等处理。断连时标记中断并停止新步骤，已在进行中的数据库动作按驱动支持范围执行取消或等候超时，然后释放资源。

**澄清**：当前 SSE 发送 `clarification.required` 并结束；用户提交答案到后续接口，产生新的 QueryAttempt，继续使用上一轮 QueryPlan/澄清关联，而不是在旧 HTTP 连接中等待用户输入。

### 8.3 后台任务 SSE

`GET /api/v1/tasks/{task_id}/events` 由 FastAPI 先读取 PostgreSQL 当前状态，再监听授权的 Redis Stream 进度事件。Redis 事件允许有短暂丢失/过期，但任务终态必须以 PostgreSQL 为准；断线重连重新读取状态即可，不依赖无限事件回放。SSE endpoint 检查任务归属，禁止读取他人任务。

## 9. Celery + Redis 后台任务

### 9.1 任务清单

| 任务 | 输入 | 幂等/一致性要求 |
|---|---|---|
| `import_dataset` | 上传文件标识、dataset_id | 新版本表 + 完整校验 + 成功切换 |
| `replace_dataset` | 旧 dataset_id、新文件标识 | 替换失败保留旧版，切换事务原子 |
| `refresh_schema` | datasource_id | 只生成差异和失效标记，不自动改口径 |
| `build_embeddings` | 待启用术语/示例 ID | 去重，删除/失效时撤销向量 |
| `export_result` | result/plan 引用及授权快照 | 有效性、权限、完整性和过期管理 |

### 9.2 Worker 运行策略

- Redis 作为 Celery Broker（D-05），可按任务类型设置导入/导出/向量队列；Redis Streams 用于前端进度事件，并非 Celery 自身队列的替代。
- Worker 任务必须幂等，以应对重投递；根据任务类型配置 `acks_late`、重试、可见性超时与死信/失败处理机制。
- 对导入任务使用幂等 key/版本号，在数据库事务里确认“同一替换仅切换一次”。
- PostgreSQL 持久化 task status：`QUEUED → RUNNING → SUCCEEDED/FAILED/CANCELLED`。
- 进度事件仅包含任务阶段、百分比、错误代码等，不传输原始敏感行数据。
- 每个 Worker/数据源设资源池限制；大文件处理时避免把完整 Excel 一次加载至内存。

## 10. API 设计（V1 初稿）

### 10.1 统一约定

- REST 路径前缀 `/api/v1`；JSON 请求/响应，SSE 接口例外。
- 资源 ID 由服务端关联当前身份，不允许前端通过修改 `owner_id` 越权。
- 错误响应建议统一 `{ "error": { "code", "message", "details", "request_id" } }`，HTTP 状态码区分 400/401/403/404/409/422/429/5xx。
- 写接口中的重要操作（Excel 替换、导出创建、另存为分析）建议支持幂等键，避免重复提交。
- 分页统一 cursor 或 page/size；普通结果可用 page/size，规模大时切换游标模型。

### 10.2 端点清单

| 类别 | 方法与路径 | 核心说明 | PRD |
|---|---|---|---|
| 用户 | `POST /auth/register` | 注册未验证账号并发验证邮件（P-01） | FR-01 |
| 用户 | `POST /auth/verify-email`、`POST /auth/resend-verification` | 验证邮箱、限频重发（P-01） | FR-01 |
| 用户 | `POST /auth/forgot-password`、`POST /auth/reset-password` | 邮件重置密码，撤销旧刷新会话（P-01） | FR-01 |
| 用户 | `POST /auth/refresh` | 轮换 Refresh Token（D-11） | FR-01 |
| 用户 | `POST /auth/login`、`POST /auth/logout` | 登录、退出 | FR-01 |
| 数据集 | `GET /datasets`、`POST /datasets` | 我的数据集与创建 | FR-02 |
| 文件 | `POST /datasets/import` | 上传文件并生成导入任务 | FR-02 |
| 文件 | `POST /datasets/{id}/replace` | Excel 原子替换任务 | FR-02 |
| MySQL | `POST /datasources/test`、`POST /datasources` | 连接检测、创建 | FR-02 |
| MySQL | `DELETE /datasources/{id}` | 只有无数据集引用时可显式删连接（P-09） | FR-02 |
| 元数据 | `GET /datasets/{id}/schema`、`POST /datasets/{id}/refresh` | 查看与刷新 | FR-02 |
| 删除 | `DELETE /datasets/{id}` | 删除与关联清理 | FR-02/07 |
| 语义 | `GET/POST/PATCH /datasets/{id}/terms` | 术语管理 | FR-03 |
| 指标 | `GET/POST/PATCH /datasets/{id}/metrics`、`POST /datasets/{id}/metrics/draft-formula` | 指标管理、恒等式校验与 AI 公式草拟（V1.5） | FR-03/11 |
| 规则 | `GET/POST/PATCH /datasets/{id}/rules` | 表级必带口径规则管理（V1.5） | FR-13 |
| 关联 | `GET/POST/PATCH /datasets/{id}/relations` | JOIN 管理 | FR-03 |
| 示例 | `GET/POST/PATCH /datasets/{id}/sql-examples`、`POST /sql-examples/{id}/confirm` | SQL 示例与 Staging 队列人工确认入库（V1.5） | FR-03/08/13 |
| 问数 | `POST /query/stream` | 普通问数、归因与二次分析直接 SSE | FR-04/05/11/12 |
| 轨迹 | `GET /query/turns/{id}/trace` | 获取该轮全链路 Trace 与归因树详情（V1.5） | FR-10/11 |
| 澄清 | `POST /query/{id}/clarify` | 回答澄清并启动后续 attempt | FR-04 |
| 取消 | `POST /query/{id}/cancel` | 显式取消 | FR-04 |
| 结果 | `GET /results/{id}`、`GET /results/{id}/rows` | 结果摘要和分页 | FR-06 |
| SQL | `GET /results/{id}/sql` | 仅已授权 SQL 展示和复制，无任意 SQL 执行接口（P-04） | FR-05/06 |
| 导出 | `POST /results/{id}/export` | 指定 CSV/XLSX、完整/当前展示、快照/重查模式及版本元数据（P-05） | FR-06 |
| 历史 | `GET/DELETE /sessions/{id}`、`GET /sessions` | 会话管理 | FR-07 |
| 分析 | `GET/POST /analyses`、`GET/PATCH/DELETE /analyses/{id}` | 保存分析资产 | FR-07 |
| 重跑 | `POST /analyses/{id}/run`、`POST /analyses/{id}/save-as` | 重跑/另存为 | FR-07 |
| 反馈 | `POST /query/{id}/feedback`、`GET /datasets/{id}/feedback`、`PATCH /feedback/{id}` | 纠错、处理结论、关闭/重新打开（P-06） | FR-08 |
| 任务 | `GET /tasks/{id}`、`GET /tasks/{id}/events` | 后台任务状态/SSE | FR-10 |
| 工作台 | `GET /workspace/summary` | 最近使用、待办 | FR-09 |

上述“GET/POST/PATCH”表示同类资源的多个 REST 端点，不是同一次请求混用三种方法；具体 Schema 由 OpenAPI 自动生成并与 PRD 的 AC 验收项对齐。

### 10.3 问数请求与响应示例

**请求**：

```http
POST /api/v1/query/stream
Content-Type: application/json
Accept: text/event-stream
```

```json
{
  "session_id": "s_01",
  "dataset_id": "ds_01",
  "question": "最近30天各渠道的充值总额是多少？",
  "base_plan_version": 1,
  "client_request_id": "dedupe-20261118-01"
}
```

**阶段事件**：

```text
event: stage.started
data: {"query_id":"q_01","stage":"semantic_retrieval"}

event: sql.ready
data: {"query_id":"q_01","sql_available":true}

event: result.ready
data: {"query_id":"q_01","result_id":"r_01","row_count":7}

event: query.completed
data: {"query_id":"q_01","status":"SUCCEEDED"}
```

不要在 SSE 中回传数据库连接信息、API 密钥或大规模原始结果。`sql.ready` 的 SQL 详情由鉴权后的结果 API 按需获取，响应中敏感参数应受控处理。

### 10.4 重跑分析请求示例

```json
{
  "mode": "original",
  "overrides": null
}
```

`mode=original` 成功时更新该 `saved_analysis` 的最近成功快照。若用户传入临时变更，服务端应采用 `mode=temporary` 并返回新的临时执行结果，不改变原定义和快照；用户选择另存为时才创建新的 `saved_analysis`。

**接口约束**：问数的 canonical 入口为 `POST /api/v1/query/stream`（请求携带 `session_id`），澄清使用 `/api/v1/query/{id}/clarify`。不得另行在公开文档提供可绕过同会话串行规则的并发问数路径；SQL 编辑执行不对 V1 普通用户提供任何接口。

### 10.5 API 错误码建议

| 错误码 | 触发场景 | 用户提示原则 |
|---|---|---|
| `DATASET_NOT_FOUND` | 数据集不存在/已删除/无权限 | 不泄露其他用户资源存在性 |
| `SEMANTIC_CLARIFICATION_REQUIRED` | 关键指标或时间口径模糊 | 给出具体澄清问题 |
| `SCHEMA_CHANGED` | 字段或关联版本不兼容 | 提示修复配置或刷新分析 |
| `SQL_NOT_ALLOWED` | SQL 写操作、越权或危险模式 | 阻断并说明安全原因 |
| `SQL_GENERATION_FAILED` | 超过生成/修复预算 | 提示简化或澄清条件 |
| `QUERY_TIMEOUT` | SQL/端到端超时 | 保留安全日志，说明已停止/取消结果不可用 |
| `MODEL_UNAVAILABLE` | 模型提供方故障 | 提示稍后再试，不暴露密钥 |
| `TASK_FAILED` | 导入/导出等后台任务失败 | 提供失败阶段与原数据是否保留 |
| `RESOURCE_LIMIT_EXCEEDED` | 并发、上传、导出限制 | 明确限制、可行替代行动 |
| `ACCOUNT_EMAIL_UNVERIFIED` | 未验证账号尝试登录 | 提示验证邮箱，禁止签发可正常用的访问令牌 |
| `INVALID_VERIFICATION_TOKEN` | 验证/重置凭证过期或已使用 | 提示重新发起流程，不透露敏感字段 |
| `SESSION_QUERY_IN_PROGRESS` | 同会话已有运行中问数 | 提示等待或取消，不吞并后续提问 |
| `DATASOURCE_IN_USE` | MySQL 连接仍被数据集引用 | 返回引用数量/本人数据集列表，阻止删除 |
| `DATASET_VERSION_UNAVAILABLE` | 指定 Excel 版本不再存在 | 不以新版本代替，提示需重新问数 |
| `EXPORT_SOURCE_CHANGED` | MySQL 导出需重新查询 | 标注导出执行时间与数据来源方式 |

## 11. 账户、权限与安全设计

### 11.1 身份认证（P-01 / D-11）

- 注册产生 `app_user.status=PENDING_EMAIL` 并发送一次性邮箱验证凭证；验证成功转 `ACTIVE`，否则不得签发可用于业务访问的登录凭证。
- 验证邮件与重置密码邮件使用不同 `purpose`，数据库仅存 Token 哈希，单次消费、到期失效；重发和发起重置统一限速、防枚举和审计。邮件服务失败应标识可重试而不错误激活账号。
- 邮箱验证通过后，邮箱密码登录签发短时 JWT Access，Refresh Token 经 `Secure/HttpOnly` Cookie 管理，设置适当 SameSite/CSRF 策略；Refresh 服务端存哈希，轮换并支持单设备注销撤销。
- 密码重置成功后撤销该用户既有 Refresh Session，旧 Access Token 依有效期/服务端撤销策略控制；更新密码采用 Argon2id 或经安全审查等效实现。
- 具体 Token 过期时长、邮件投递服务与限流值属于部署/安全配置；验收以验证、过期、重复使用、撤销与抗枚举行为为准。

### 11.2 授权模型

- 资源级：`owner_id == authenticated_user_id` 是基础不变量；系统内部管理权限另设独立边界，不能由普通用户请求声明。
- 字段级：`dataset_field.is_query_allowed` 对 Schema 检索、LLM 上下文、AST 和执行均生效。
- MySQL 行级：依赖源库只读账号授权；V1 不新增自定义动态行级策略。
- SQL 示例和向量召回：必须先按用户/数据集隔离、已启用与版本兼容过滤，再计算相似度。
- 工具调用：EvidenceAgent 的 Tool Registry 统一鉴权、资源预算和输出脱敏。

### 11.3 安全执行纵深防御

1. 前置模型上下文最小化；不将不可查询字段送给 LLM。
2. SqlGuard AST 白名单、单语句、表字段授权、跨域限制及参数绑定。
3. 数据库最小权限只读身份、超时、连接池和资源预算。
4. 审计记录使用脱敏 SQL，敏感参数加密或仅保留必要摘要。
5. 对上传文件、CSV 注入、导出文件、模型工具返回和字段注释按不可信输入处理。

## 12. 分析资产、反馈与删除生命周期

### 12.1 保存分析的一致性（D-08）

`analysis_definition = {plan_json, semantic_dependencies, dataset_id, time_interpretation}`。**P-07：同名分析允许并存**，新建时不设置名字唯一限制或 upsert；前端服务端可报告同名提示，但保存必须通过新 UUID 插入独立对象，不能根据标题覆盖已有定义/快照。正式重跑先验证依赖，再按原 QueryPlan 执行；成功时原子更新 `latest_result_id` 与 `last_success_at`，失败不替换快照。临时条件通过新的 PlanPatch 执行且不得更新原资产。相对时间每次正式执行重新解释，执行快照中保存具体参数以便审计。

### 12.2 错误反馈和精选案例（P-06）

- `query_feedback.status ∈ {PENDING, RESOLVED, CLOSED}`；提交时 `PENDING`，处理时必须填写 `resolution_type`（修正/无需修正）和 `resolution_note` 并进入 `RESOLVED`，后续归档为 `CLOSED`。
- `CLOSED` 支持 `reopen` 转回 `PENDING`，旧结论、操作者与时间作为历史审计事件保留；不创建独立多角色工单状态机。
- SQL 生成/执行失败写入 `query_execution` 与错误码；用户反馈关联 `turn_id`、`execution_id`、Plan 版本，避免只凭标题归因。
- 进入精选 SQL `sql_example.status=active` 需要人工确认业务口径、对象/字段授权、Schema 版本和可运行结果；“已处理”反馈与用户点赞均不自动形成可信训练/检索样本。
- 审核通过前 `sql_example` 不参与 Few-shot；指标/Schema 依赖变化后标 `needs_revalidation`；离线评测集与可检索 SQL 示例隔离，避免数据泄漏。

### 12.3 删除场景与清理任务

| 操作 | 必须同步阻断 | 可异步清理 |
|---|---|---|
| 删除数据集 | 禁止新查询/下载/案例检索；分析标记数据源已删除 | 内部表版本、结果文件、历史 SQL/参数、Embedding、上传和导出文件 |
| 删除会话 | 隐藏会话及授权访问 | 其专属结果与导出文件；独立保存分析保留 |
| 删除精选示例 | 停止检索 | 删除向量及缓存 |
| 注销账户 | 撤销登录/禁止资源访问 | 全量个人资源和敏感内容清理 |

数据集删除完成之前必须确保不会再有可用下载链接或后台导出写出敏感结果。保留的历史普通对话文本应进行敏感信息清理；不能借由“保留执行元数据”保存完整 SQL 参数或用户数据。

## 13. 运维、部署与性能

### 13.1 最小部署拓扑

开发环境建议通过 Docker Compose 管理 `frontend`、`api`、`worker`、`postgres`、`redis`。可选对象存储服务在大文件量时再部署。生产环境按可用区、数据库持久化、备份和密钥管理实际情况配置，避免将项目样例 Docker Compose 作为生产安全配置。

### 13.2 运行配置（可调整初值）

| 参数 | V1 建议初值 | 备注 |
|---|---|---|
| `MAX_ACTIVE_QUERY_PER_USER` | 2 | 跨进程需用 Redis 原子计数/租约 |
| `SQL_TIMEOUT_SECONDS` | 60 | 数据库端执行超时与 API 超时配合 |
| `QUERY_TIMEOUT_SECONDS` | 180 | 包含模型调用和 ReAct |
| `UPLOAD_MAX_MB` | 100 | 上传和解析两端同时限制 |
| `RESULT_INITIAL_ROWS` | 200 | 分页结果 API 单独设置 page_size 上限 |
| `MAX_SQL_REPAIRS` | 2 | 总候选生成/修复预算统一管理 |
| `MAX_REACT_TOOL_BATCHES` | 2 | 额外工具预算独立记录 |
| `FEW_SHOT_TOP_K` | 3（复杂查询最多 5） | 随测试调整 |
| `LLM_FAST_MODEL`（V1.5） | `qwen-turbo`（阿里云百炼） | 入口意图识别、时间解析与摘要 |
| `LLM_STRONG_MODEL`（V1.5） | `qwen-plus`（阿里云百炼） | S1～S3 SQL 生成、修复、归因总结与分析脚本 |
| `EMBEDDING_MODEL / DIMENSIONS`（V1.5） | `text-embedding-v3 / 1024` | `LLM_API_BASE` 默认 `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| `ATTRIBUTION_MAX_DEPTH / MAX_SQLS`（V1.5） | `3 / 12` | 归因树最大下钻深度与单轮子 SQL 上限 |
| `SANDBOX_MAX_ROWS / TIMEOUT / MEM`（V1.5） | `5000 / 5s / 256MB` | Python 二次统计沙箱硬限制 |

### 13.3 可观测性

- 统一 `request_id`、`query_id`、`attempt_id`、`task_id`，关联 API 日志、模型调用和数据库执行。
- 监控响应时间（P50/P95）、策略分布、SQL 首次通过率、超时率、修复次数、ReAct 触发率、后台任务失败率、导出量和成本。
- 指标不能代替独立业务正确性评测；SQL 执行成功、非空结果不表示业务口径正确。
- 对于模型 Prompt 记录，优先保存版本和内容哈希；若保存正文，应具备权限、脱敏及生命周期控制。

## 14. 测试、评测和验收实施

### 14.1 PRD 验收映射

| PRD 验收项 | SDD 测试策略 |
|---|---|
| AT-01 注册隔离 | 鉴权、资源归属、IDOR、下载越权测试 |
| AT-02 Excel | 解析、故障注入、原子切换、版本引用和并发读测试 |
| AT-03 MySQL | 只读账号、权限不足、连接失败、Schema 刷新测试 |
| AT-04 语义 | 草稿不生效、指标聚合、JOIN 基数和字段禁问测试 |
| AT-05 生成策略 | S0～S3 固定问题集及成功/拒绝用例 |
| AT-06 ReAct | 工具白名单、无证据、预算耗尽、敏感输出拦截 |
| AT-07 多轮 | PlanPatch 继承、替换、冲突和澄清继续 |
| AT-08 SQL 安全 | DDL/DML、SQL 多语句、锁定读、危险函数、字段越权 |
| AT-09 错误修复 | 两次修复封顶、错误分类与拒绝回退 |
| AT-10 保存分析 | 正式重跑、临时修改、另存、旧快照保留 |
| AT-11 删除 | 逻辑阻断、物理清理、任务取消、缓存失效 |
| AT-12 反馈和示例 | 用户反馈→确认→Few-shot 检索，权限隔离 |
| AT-13 导出 | 大数据量、完整性、授权、时效链接 |
| AT-14 性能 | P50/P95、单用户并发、Worker 与数据库资源压测 |
| AT-15 准确率 | 标注 Golden SQL/结果及业务口径评测，检索/评测隔离 |

### 14.2 6D 意图感知评测体系与消融对照实验（V1.5 升级，D-17）

评测框架落地于 `scripts/eval/`，直接调用真实问数链路收集 SSE 与 `query_trace` 构建 `EvalTrace`：

1. **6D 打分器（0～100 分）**：
   - `D1 factor_scorer`：精确匹配主因子（100）/ 模糊命中（60）/ 变化方向一致（30）/ 未命中（0）；
   - `D2 tree_scorer`：诊断树深度 `min_tree_depth`、分支合理性与因子贡献之和误差检测；
   - `D3 tool_scorer`：`must_call`（40）+ `must_not_call`（25）+ `ordering`（20）+ `step_budget`（15）；
   - `D4 conclusion_scorer`：LLM-as-Judge（默认调用 `LLM_STRONG_MODEL` 按意图 Rubric 评分）；
   - `D5 sql_scorer`：AST 语法、表/字段白名单、表级规则命中与基准数据执行结果比对；
   - `D6 faithfulness_scorer`：程序数值核对 + 幻觉检测（引用数值必须能在查询结果或沙箱输出中精确回溯）。
2. **意图感知权重矩阵**：支持在 `scripts/eval/metrics_config.json` 配置各意图的维度权重（权重 0 不计入总分，如 `data_query` 中 `D1=D2=0`、`attribution` 中重点考察 `D1/D2/D4/D6`、`security_boundary` 中 `D5/D3=100%` 强阻断）。
3. **7 节点自动根因定位与版本对比**：
   - 从 `EvalTrace` 提取 `intent / retrieval / plan / sql_guard / execution / attribution / synthesis` 7 个节点状态；
   - 总分 `< 60` 或任一启用维度为 `0` 时自动归档至 `reports/badcases/` 并标注首次异常节点；
   - CLI 支持 `--compare old.json new.json` 对比版本间分数变化、延迟与 Token，并固定执行 4 组消融实验对照：
     1. Baseline（纯 DDL Prompt）
     2. + 语义层与表级规则库
     3. + `pgvector` 混合检索（Schema Linking 剪枝 & Few-shot）
     4. + Bounded ReAct 与 LMDI/Shapley 归因引擎（完整 V1.5）

### 14.3 版本发布门槛

- **功能门槛**：P0 AC/AT 通过，安全与数据隔离项不能带高危遗留问题。
- **准确率门槛**：首轮实测后基于真实标注样本设定，记录平均水平与复杂问题分层表现。
- **性能门槛**：首轮实测后设定 P50/P95、并发和导入时间范围；不使用未经测试的数值做最终验收。
- **回归门槛**：修复历史错题后相关 Golden Cases 不能倒退；Few-shot 与独立评测必须做防泄漏检查。

## 15. 开发阶段与里程碑

| 阶段 | 技术交付 | 验证闭环 |
|---|---|---|
| M1 基座 | 注册登录、数据集、Excel/CSV 与 MySQL 接入、权限 | 从登录到读取 Schema |
| M2 语义 | 术语/指标/关系、QueryPlan、Compiler/Direct | 标准问数可执行 |
| M3 多策略 | Plan-First、Divide、Router、受限 ReAct、执行修复 | 复杂 SQL 和证据缺口处理 |
| M4 产品闭环 | SSE、多轮澄清、结果图表、我的分析、导出与 Worker | 端到端用户场景 |
| M5 质量闭环 | 反馈、精选 SQL 示例检索、回归评测、性能压测 | V1 功能和质量验收 |

此表是建议的实施先后，不代表 SQL S2/S3 或 ReAct 被排除出 V1；它们是本次已确认的 V1 目标，开发可分阶段集成。

## 16. 决策追踪与待定事项

### 16.1 D-01～D-09 追踪

| 决策 | 在 SDD 中的落实位置 |
|---|---|
| D-01 自助注册登录 | §2 identity、§10 auth API、§11 认证 |
| D-02 Excel 原子替换 | §4.1～4.2、§9 Worker |
| D-03 不共享个人数据集 | §3 owner、§11 授权 |
| D-04 平台统一模型配置 | §1.1 LLM、§6 Generators、§11 密钥 |
| D-05 Celery/Redis/Streams，问数直 SSE | §1.3、§8、§9 |
| D-06 默认预算可配置 | §6.8、§13.2 |
| D-07 Schema 影响范围失效 | §4.3、§12.1 |
| D-08 原定义重跑更新快照 | §3.3、§10.4、§12.1 |
| D-09 功能+SQL 评测+性能 | §14 |

### 16.2 工程参数仍待测试锁定（产品决策已完成）

已确认：认证必须邮箱验证及找回（P-01），Refresh Cookie（D-11）、MinIO（D-12）、Compose/Linux（D-13）、CSV/XLSX 导出（P-05）、反馈三态（P-06）、同名分析（P-07）、Excel 版本绑定（P-08）、连接复用删除（P-09）。这些不再是待评审的产品需求。

**仍需工程验证**：邮件服务商与邮件 Token 时效；依赖/镜像锁定版本；模型及 Embedding 的真实兼容性；Schema/QueryPlan Prompt 和路由阈值；导入的 Sheet/行数/超时与上传 100MB 初始预算压测；MySQL 重新查询导出容量与时间；Docker Compose 资源配置、P50/P95 和预算阈值。不得以“参数尚未定”回退已经确认的产品规则。

## 17. 参考实现与技术文档

- SQLAlchemy Core：https://docs.sqlalchemy.org/en/20/core/ （SQL 表达式及方言编译）
- SQLGlot：https://sqlglot.com/ （SQL AST、解析与方言处理；并非完整语义验证器）
- FastAPI StreamingResponse：https://fastapi.tiangolo.com/advanced/custom-response/ （SSE/流式响应实现基础）
- Celery Redis Broker：https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html
- Redis Streams：https://redis.io/docs/latest/develop/data-types/streams/ （进度事件）
- pgvector：https://github.com/pgvector/pgvector （向量检索）
- SQLBot：https://github.com/dataease/SQLBot （术语、SQL 示例及问数场景参考；复用代码前核查许可）
- Wren AI：https://github.com/Canner/WrenAI （业务语义模型与确认查询案例的参考）

> **交付说明**：本 SDD 以“能指导下一步实现”为标准，详细代码、实际数据库迁移、全部 OpenAPI Schema 和压测基线作为后续开发工件补充；未把未经验证的实现建议冒充既定事实。

## 18. PRD V1.4 对齐：开发级补充契约（V1.2 更新）

### 18.1 需求—模块—接口—验收追踪矩阵

| FR | 主要能力 | 责任模块 | 核心 API（建议路径） | 关键验收 |
|---|---|---|---|---|
| FR-01 | 注册/验证/找回/个人隔离 | identity | POST /auth/register、/auth/verify-email、/auth/forgot-password、/auth/reset-password、/auth/login、/auth/refresh、/auth/logout | AC-01/02/41/42/43、跨用户资源拒绝 |
| FR-02 | 数据集、Excel/CSV、MySQL、Schema 变更 | datasets / workers | GET/POST /datasets、POST /datasets/imports、POST /datasets/{id}/replace、GET /datasets/{id}/schema、POST /datasources/mysql/test | 失败保旧版、只读连接、受影响资产失效 |
| FR-03 | 术语、指标、关联、精选 SQL | semantics | /datasets/{id}/semantics/{terms,metrics,relations,examples} | 草稿不可直接生效、审核后的口径进入 QueryPlan |
| FR-04 | 单轮/多轮、澄清、互斥与取消 | query.planner/streaming | POST /query/stream、POST /query/{id}/clarify、POST /query/{id}/cancel | SSE 状态、PlanPatch、澄清续问、同会话互斥 AC-47/48 |
| FR-05 | SQL 生成/校验/修复 | query.routing/generators/execution | 内部生成器接口；不开放任意 SQL 执行接口 | S0～S3、ReAct、最多两次修复、安全拦截 |
| FR-06 | 结果/图表/CSV-XLSX 导出 | query.execution / workers | GET /results/{id}、GET /results/{id}/sql、POST /results/{id}/export | 分页、SQL 仅查看/复制、完整/当前展示、版本与重查时间 AC-49～52 |
| FR-07 | 我的分析/历史 | analyses / query | GET/POST /analyses、POST /analyses/{id}/run、POST /analyses/{id}/save-as、GET /sessions | 定义快照隔离、同名新建不覆盖 AC-53、原定义重跑更新 |
| FR-08 | 三态反馈与案例 | feedback / semantics | POST /query/{id}/feedback、GET /datasets/{id}/feedback、PATCH /feedback/{id}、POST /datasets/{id}/sql-examples | 三态、重新打开、未审核示例不得召回 AC-54/55 |
| FR-09 | 工作台 | dashboard | GET /dashboard/overview | 最近数据集/分析/待办与快捷问数 |
| FR-10 | 模型/任务/资源 | system / workers | GET /jobs、GET /jobs/{id}/events、GET /system/limits（只读用户配置） | 任务断线重进读取 PostgreSQL、预算生效 |

> 路径为 SDD 层建议，进入编码前需用 OpenAPI/Pydantic 明确字段、错误码、幂等键与鉴权依赖；不把表格当成已实现 API。

### 18.2 必需数据库权限分离

1. `platform_app_role` 只访问平台元数据及特定内部表的写入权限；认证/连接密文不对 LLM 提供 Schema。
2. `import_worker_role` 可以在受控 `imported` Schema 创建版本化表，独立于查询角色。
3. `excel_query_role` 对已授权物理版本表只读；必要时通过受限视图/指定关系访问，严禁全库可读。
4. 对外 MySQL 使用独立只读凭据；禁止复制源数据到 PostgreSQL 作为默认同步。
5. 每条 SQL 必经 AST/字段授权校验、只读连接、执行超时、资源预算；模型输出的自检结果不得替代服务端安全判断。

### 18.3 SSE 消息与状态约束

前端通过 `fetch` + ReadableStream 发起 POST 流式问数，服务端返回 SSE 帧，至少支持事件 `query.created`、`stage.started`、`stage.completed`、`clarification.required`、`sql.ready`、`result.ready`、`query.completed`、`query.failed`。事件中包含 `query_id`、`turn_id`、`attempt_id`、`stage`、`timestamp`、`payload`；不得在普通日志里返回数据库密钥、完整敏感 SQL 或业务行数据。

澄清事件代表**当前流结束、查询轮次等待用户补充**，不是整个查询最终成功；回答澄清后创建新 attempt。取消是独立 API；浏览器断连后即时问数不承诺自动续接原流，查询状态持久化。结果行采用分页接口而非一次性全部塞进 SSE。

### 18.4 异步后台任务与 MinIO

文件接收→经授权上传 MinIO 临时私有对象→后台任务读取并校验→写入 PostgreSQL 新物理版本→事务切换→标记受影响语义资产→清理旧版本。失败必须保留旧数据版本和原定义。导出文件写 MinIO 私有位置，仅通过 API 鉴权后的短时签名 URL 或代理下载；生成任务进度 Redis Streams 推送，最终状态由 PostgreSQL 读取。

### 18.5 P-01～P-10 决策全部冻结及对应技术门槛

**当前状态：10/10 正式批准**；不存在未批准的 P 项。需求优先以 PRD V1.4 的附录 C 为准。逐项主要技术落点如下：

| P | 技术落实 | 验收 |
|---|---|---|
| P-01 | 账户待验证态、一次性邮箱/重置 Token、认证刷新会话撤销 | AC-41～43 |
| P-02 | 受控解码、XLSX Sheet 选择、重复列名/类型错误阻断 | AC-44～46 |
| P-03 | 同会话事务互斥、澄清续答、跨会话用户预算 | AC-47/48 |
| P-04 | SQL 只读资源接口，无公开原生 SQL 执行端点 | AC-49 |
| P-05 | 格式/范围/source_mode/版本/重查时间/快照覆盖元数据 | AC-50～52 |
| P-06 | PENDING/RESOLVED/CLOSED、处理结论、重开、人工确认案例 | AC-54/55 |
| P-07 | 同名提示、UUID 独立创建、不以标题覆盖 | AC-53 |
| P-08 | 查询版本引用/租约、原子切换、安全清理 | AC-56 |
| P-09 | 引用计数/事务删除校验/独立连接删除 | AC-57 |
| P-10 | 运行配置/限额校验/压测锁定 | AC-58 |

**开工条件**：产品规则已冻结；P-01 邮件服务与验证开发、P-02/P-10 文件压测、P-08 引用释放/租约策略须在各自模块编码时进行工程验证，任何工程替代方案不能改变上述验收含义。

### 18.6 发布前安全与一致性验收闸门

- 账号 A 不能读取账号 B 的数据集、查询、导出、任务进度或 SQL 示例。
- SQL 写入、未经授权字段、跨数据集表均无法通过执行器门控。
- Excel 上传失败或字段转换失败不得替换旧数据；按 P-08 已确认规则安全保留正在查询使用的旧物理版本。
- 单轮问数修复预算跨策略不重置，最多两次修复。
- S0～S3、Bounded ReAct 均具备可观察测试案例，ReAct 工具调用最多两批。
- 旧分析临时调整不覆盖正式 Plan 和最近成功快照；正式重跑失败保留旧快照并注明时间。
- 数据集删除清理敏感 SQL、参数、结果、导出与示例索引；必要非敏感定义只按批准范围保留。


## 19. V1.2 决策实现细则与迁移任务（新增）

### 19.1 数据库迁移顺序（Alembic）

1. `app_user` 增 `email_verified_at` 与待验证状态；新建 `auth_email_token`，旧用户迁移时根据既有认证合法性设置迁移策略，**不能随意把未知邮箱视为已验证**；Refresh 会话单独存储以支持密码重置后撤销。
2. 新建 `dataset_version` 和查询版本引用/租约表；`dataset.active_version_id` 建外键；替换使用同一提交事务更新数据集指针与关联 Schema 修订号。
3. `saved_analysis` 保持 `(owner_id,title)` 非唯一；如果先前已有唯一约束，在迁移中明确撤销，旧分析 ID/快照引用必须保持不变。
4. `query_feedback` 增 `status`、`resolution_type`、`resolution_note`、`resolved_at`、`closed_at`、`reopened_at`；既有反馈状态数据通过审计迁移，不能粗暴地统一设为“已处理”。
5. `export_job` 增 `format`、`scope`、`source_mode`、`source_dataset_version_id`、`snapshot_id`、`export_executed_at`、`row_count`；原有导出记录无可验证来源信息时标记“未知/旧版”，不得伪造版本或时间。
6. 数据集与 MySQL 连接之间保持显式外键/引用关系，删除数据集使用应用层事务和保护性数据库约束；外键不得为连接引用误删采用危险的级联配置。
7. **V1.5 迁移 `0006_v15_agent_attribution`（修订号 `<= 32` 字符）**：
   - `metric_definition` 增 `formula_type`、`decomposition_json`、`attribution_dimensions_json`（既有指标默认回填 `SIMPLE`）；
   - 新建 `semantic_rule`（表级口径规则）；
   - 新建 `semantic_embedding`（PostgreSQL 使用 `pgvector` `vector(1024)` 与 HNSW 余弦索引；支持配置化维度迁移重建）；
   - `sql_example` 增 `source`、`source_turn_id`；
   - 新建 `query_trace`（全链路意图、模型分层 Token、检索压缩率、7 节点状态与归因树快照）。

### 19.2 API 参数最小契约

| 操作 | 关键字段 | 必需的服务端检查 | 错误或结果 |
|---|---|---|---|
| `POST /auth/register` | email、password | 邮箱规范化唯一、密码策略、限速、邮件投递 | 账户待验证，发送邮件任务状态 |
| `POST /auth/verify-email` | verification_token | Token 哈希、目的、有效期、消费状态 | 激活/已过期/已使用 |
| `POST /auth/reset-password` | reset_token、new_password | Token 目的、单次消费、密码策略、旧会话撤销 | 重置成功与登录态重新建立 |
| `POST /query/stream` | session_id、dataset_id、question、base_plan_version、idempotency_key | session 所有权、只有一个 RUNNING、用户级预算、版本绑定 | SSE 事件或 409 `SESSION_QUERY_IN_PROGRESS` |
| `POST /query/{id}/clarify` | clarification_id、answer、base_plan_version | 同一轮待澄清、仅一次有效消费、计划版本匹配 | 新 attempt/继续流 |
| `GET /results/{id}/sql` | result_id | 所有者/表字段可见性检查、敏感参数遮蔽 | 只读 SQL；无 SQL 直接执行 |
| `POST /results/{id}/export` | format、scope、source_mode、snapshot_id?、expected_version? | 结果所有权、权限、数据版本/快照完整性、预算 | 后台任务 ID、执行时间/版本来源 |
| `POST /analyses` | name、plan_json、query_result_id | 所有者、指标依赖和快照所有权；名称不唯一 | 新分析 UUID（不覆盖已有 ID） |
| `PATCH /feedback/{id}` | action、resolution_type?、resolution_note? | 所有权、合法状态转换、结论完整 | 状态/时间/审计记录 |
| `DELETE /datasources/{id}` | datasource_id | 连接所有权、数据集引用数为零、事务删除互斥 | 删除或 `DATASOURCE_IN_USE` |

### 19.3 数据版本与导出的一致性测试矩阵

| 数据源 | 情况 | 允许的数据来源 | 必须显示的元信息 | 禁止行为 |
|---|---|---|---|---|
| Excel/CSV | 查询启动于 V1，切换 V2 | 本轮继续使用 V1 | 数据集版本 V1 | 用 V2 伪装 V1 结果 |
| Excel/CSV | V1 已安全回收 | 如果存在完整快照，可导出完整快照；否则重新问数 | 快照时间或版本不可用原因 | 读取已删除版本或不提示重新查询 |
| MySQL | 预览后源数据变化 | 在当前权限范围内重新查询 | “重新查询导出”、执行时间 | 冒称与旧预览一致 |
| 任意数据源 | 只持有前端分页缓存 | 仅“当前展示数据”，或重新执行完整授权查询 | 导出范围及行数 | 将 200 行缓存标记为完整数据 |
| 已保存分析 | 最近一次重跑失败 | 上一次成功且仍保留的快照 | 快照生成时间、最近失败状态 | 把失败时间改写为成功快照时间 |

### 19.4 测试与回归矩阵（产品门槛）

- `AC-41～43`：邮箱未验证不可业务登录、验证链接一次性、密码重置后旧刷新会话失效；进行基本抗枚举和限流测试。
- `AC-44～46/58`：编码、隐藏 Sheet、重复列、空行统计、类型错误及资源上限测试，重点验证没有隐形行丢失。
- `AC-47/48/49`：两个并发请求竞态、跨会话并发、澄清续答、不能从用户接口直接执行任意 SQL。
- `AC-50～52`：CSV/XLSX、结果范围与行数、Excel 物理版本、MySQL 重新查询时间、历史快照覆盖校验。
- `AC-53～57`：同名独立资产、反馈三态与重开、人工确认示例门控、Excel 原子切换与连接保护删除。
- D-09 精准性能阈值仍需实测；安全与数据完整性为不因压测而放宽的硬约束。

### 19.5 需求追踪与版本关系

`PRD V1.5` → `SDD V1.3` → `AC-01～AC-68` → `Backlog V1.2`；D-01～D-13、P-01～P-10 与 D-14～D-17 可通过独立决策记录逐项追踪。V1.0 基线（Phase 1～5）已实现并通过核心集成测试；V1.5（Phase 7）与 Phase 6 评测/压测收口按本设计稿推进，实际评测与消融对比结果将在对应阶段交付。
