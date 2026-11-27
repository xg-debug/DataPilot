# DataPilot PRD V1.4 & SDD V1.2 研发启动分析报告

> 资料基线目录：`D:\work\workspace\DataPilot_开发基线\`  
> 核心上位文档：`DataPilot_PRD_v1.4_产品需求文档.md`、`DataPilot_SDD_v1.2_软件设计文档.md`、`DataPilot_决策冻结记录_D01-D13_P01-P10.md`、`DataPilot_验收矩阵_AC01-AC58.md`、`DataPilot_开发Backlog_V1.1.md`

---

## 1. 产品定位与核心边界

DataPilot 是面向业务人员与数据分析师的 **通用 AI 智能数据分析工作台（V1.0）**，组织一条完整的数据分析闭环：

`数据接入 → 语义确认 → 自然语言提问 → 查询生成与校验 → 结果理解 → 分析复用 → 反馈迭代`

### V1 明确不包含（开发红线）
- 不建设跨用户数据集共享、团队协作空间或复杂动态行级权限规则（D-03）。
- 不支持跨不同数据源的联邦 JOIN（一个 QueryPlan 严格绑定单一 `ExecutionDomain`）。
- 不建设传统 BI 自由拖拽仪表板/大屏，不建设定时推送或模型在线微调。
- **不向普通用户开放 SQL 编辑和任意 SQL 直接执行入口/接口（P-04）**。
- **不向前端普通用户界面暴露内部策略名（`S0～S3`）或模型思维链（PRD §4.5.5 / §4.6.5）**。

---

## 2. 已冻结决策矩阵（D-01～D-13 & P-01～P-10）

| 决策项 | 核心工程约束 | 前端落点 | 后端落点 |
|---|---|---|---|
| **D-01 / P-01 / D-11** | 邮箱注册需邮件激活（`PENDING_EMAIL -> ACTIVE`），忘记密码一次性重置并撤销全部旧 Refresh 会话；JWT Access + HttpOnly Refresh Cookie | 登录/注册/待激活/重发验证/找回密码页 | `identity` 模块、`auth_email_token`、`auth_refresh_session` |
| **P-02 / P-10** | CSV 支持 UTF-8/BOM/GB18030；Excel 仅 `.xlsx`；多 Sheet 自选且隐藏 Sheet 默认不选；重复列名/类型错误阻断提交，全空行跳过计数；100MB 为初始配置值，表/行/超时配置化 | 创建数据集向导（编码切换、Sheet 勾选、异常行定位） | `datasets`、`workers` 流式校验与 `Settings` 配额 |
| **P-08 / D-02 / D-07** | Excel Copy-on-Write 物理版本原子切换；在飞查询继续持有旧版租约；切换失败保留旧版；Schema 变更仅令受影响语义资产标 `needs_revalidation` | 数据集详情原子替换演示与 Schema Diff 提示 | `dataset_version`、`dataset_version_ref`、事务指针切换 |
| **P-09** | MySQL 连接可被多数据集复用；删数据集仅解除引用，不自动删连接；有引用时禁止删连接（`DATASOURCE_IN_USE`） | MySQL 连接管理页、删除阻断提示 | `datasource` 引用计数与事务校验 |
| **P-03 / D-06** | 同会话最多 1 个 `RUNNING` 查询（澄清续答例外），并发返回 `409 SESSION_QUERY_IN_PROGRESS`；跨会话受用户并发预算（初值 2）限制 | 流式执行锁定发送按钮、保留草稿与错误提示 | `query` 会话互斥原子锁与用户并发计数器 |
| **D-05** | 普通问数 FastAPI 直接 SSE；后台长任务 Celery + Redis Broker，Redis Streams 推进度，PostgreSQL 存权威任务状态 | 智能问数 `fetch` 流式阶段条 + 全局后台任务中心抽屉 | `query.streaming`、`workers`、`background_task` |
| **P-04** | SQL 默认折叠，只允许查看和复制 | 折叠 SQL 卡片（仅复制） | `GET /results/{id}/sql`，严禁任何 SQL 执行入口 |
| **P-05** | 导出 CSV/XLSX；默认完整授权结果，另可选当前展示范围；标注 Excel 版本、MySQL 重新查询时间、完整快照完整性 | 导出弹窗展示格式、范围与数据来源溯源 | `export_job` + `workers` + MinIO 私有签名 URL |
| **P-07 / D-08** | 允许同名分析并存（前端提醒），通过独立 UUID 保存；正式重跑成功更新快照、失败保旧并标明时间；临时试算不覆盖原分析，支持另存为 | “我的分析”同名提醒、正式重跑与临时试算隔离 | `saved_analysis` 无 `(owner_id, title)` 唯一约束 |
| **P-06** | 反馈三态 `PENDING / RESOLVED / CLOSED`，处理记录`修正/无需修正`结论，已关闭可重新打开；精选 SQL 必须人工确认后才进入 Few-shot | 反馈三态管理抽屉 + 精选 SQL 人工确认门控 | `query_feedback`、`sql_example` |

---

## 3. 后端模块与三条关键执行链（SDD V1.2 §1.3 & §2）

1. **实时问数链**：`React POST /api/v1/query/stream` → `query.planner`（QueryIntent / ResolvedQueryPlan / PlanPatch）→ `query.routing`（S0 Compiler / S1 Direct / S2 Plan-First / S3 Divide-and-Conquer + Bounded ReAct）→ `query.execution`（SqlGuard AST 白名单 + 只读 Executor + 最多 2 次有限修复）→ `query.streaming`（FastAPI 直接 SSE）。
2. **后台长任务链**：`import_dataset` / `replace_dataset` / `refresh_schema` / `build_embeddings` / `export_result` → PostgreSQL `background_task` 持久化权威状态 → Celery Worker 执行 → Redis Streams 推送增量进度 → `GET /api/v1/tasks/{id}/events`。
3. **语义与反馈知识链**：`semantics`（术语、指标、字段权限、表关联、SQL 示例）+ `feedback`（三态归因）→ 仅人工确认且依赖有效的 `sql_example` 进入 pgvector Few-shot 召回。

---

## 4. Phase 1～6 实施路径与待 PoC 工程参数

- **当前已完成**：目录基线搭建、Docker Compose 编排、`apps/api` 模块化单体骨架与完整端点/模型契约、`apps/web` 高保真交互原型。
- **下一步优先切片（Backlog Phase 1）**：`P1-01 → P1-02 → P1-03 → P1-04 / P1-04A → P1-06 → P1-07 → P1-08`，优先跑通数据库迁移、邮箱验证/重置/JWT 认证、MinIO 私有存储与 Celery 任务恢复。
- **开发前待 PoC 锁定的工程参数（非未确认产品需求）**：
  1. LLM 与独立 Embedding 模型型号兼容性（结构化输出、Tool Calling、维度）。
  2. 邮件服务商选型及验证/重置 Token 有效期与限流阈值。
  3. Excel/CSV 大文件压测（确定单文件 100MB 及表数/行数/超时的最终生产配额）。
  4. `dataset_version_ref` 查询租约与 Worker 崩溃回收窗口实现。
  5. MySQL 重新查询导出的容量控制与 D-09 Golden 评测集准确率/P95 基准线。
