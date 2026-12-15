# DataPilot 全景架构与产品设计详解

> **文档定位**：本文档基于 DataPilot 当前代码库与实测基线（V1.5）编写，系统梳理产品定位、面向用户、核心功能、技术选型理由、端到端主链路、十大模块设计（**为什么这么设计 + 代码如何实现**）、前端 UX 规范，以及双基准在线评测数据与架构 Trade-off 复盘，适合作为项目交接、技术评审与 AI 产品/AI 开发面试的核心参考资料。

---

## 一、产品定位与面向用户

### 1.1 产品定位
**DataPilot 是一款面向企业内“业务消费 + 数据治理”双角色的 AI 智能数据分析工作台（ChatBI）**。
它不是简单的“上传表格 + 大模型套壳写 SQL”聊天插件，而是围绕**可信取数、多维波动归因、受限二次统计与资产复用**构建的企业级闭环系统：

$$\text{数据接入} \rightarrow \text{语义治理与口径锁定} \rightarrow \text{多智能体意图路由与混合检索} \rightarrow \text{确定性/生成式 SQL 与安全守卫} \rightarrow \text{归因诊断树 / 统计沙箱} \rightarrow \text{资产复用与飞轮迭代}$$

### 1.2 面向用户与角色分工
DataPilot V1.x 为聚焦引擎闭环，在账号形态上采用**个人账号与个人数据资产隔离模式**（所有资产按 `owner_id` 严格隔离，跨租户访问统一返回 `404`）；但在工作流设计上天然服务两类协同角色（V2 可平滑拆分为组织空间内的消费态与治理态）：

| 角色定位 | 典型人群 | SQL 门槛 | 核心诉求与高频使用路径 |
|---|---|---|---|
| **消费端（高频）** | 业务运营、财务分析、产品/销售负责人 | **零 SQL 门槛** | 用自然语言直接问数、多轮追问（换维度/加过滤）、追问“为什么跌了”看归因诊断树、做帕累托/分位数分析、导出完整数据或保存常规分析定期重跑。 |
| **治理端（低频）** | 数据分析师、BI 工程师、业务数据负责人 | 懂业务口径与数据结构 | 接入 Excel/CSV 或只读 MySQL 数据源，配置正式指标、乘法拆解公式、表级强制口径规则、多表 JOIN 关系、禁查敏感字段，并人工审核错题反馈与高赞 SQL 示例进入知识库。 |

### 1.3 为什么坚持「先治理解析口径，再开放智能问数」？
在通用大语言模型写 SQL 的落地实践中，单纯依赖底层表结构存在三大致命盲区：
1. **口径幻觉**：业务库常含 `CANCELLED` 取消单、测试单或历史脏字段，模型不知过滤条件，算出的 GMV 看似格式正确实则偏高；
2. **扇出翻倍（Fanout）**：订单头表（1）关联订单明细表（N）时，直接 `SUM(header_gmv)` 会导致指标成倍虚增；
3. **语义与权限失控**：模型可能把敏感字段（如客户手机号/编号 `customer_code`）或未确认草稿表关系带入上下文。

因此 DataPilot 的产品核心准则为：**「宁可提前一步配置治理或对话反问澄清，绝不静默返回看似合理实则口径错误的数字」**。在真实电商数据集在线消融实测中，缺乏语义治理与规则约束的纯底层表基线通过率仅 **45.0%**，引入可信语义层、表级口径规则与归因/沙箱引擎后直接提升至 **100.0%**。

---

## 二、核心功能全景

| 能力域 | 核心功能 | 关键约束与亮点 |
|---|---|---|
| **1. 身份与多租户隔离** | 邮箱注册、6 位数字一次性邮箱验证码激活、登录、密码邮件重置、退出 | `Argon2id` 密码哈希；访问令牌存内存、刷新令牌用 `HttpOnly` 轮换 Cookie；接口全量 `owner_id` 隔离，防越权与账号枚举。 |
| **2. 数据接入与版本治理** | Excel（`.xlsx`）/ CSV（UTF-8 / UTF-8 BOM / GB18030）严格导入；外部 MySQL 只读连接与表选择 | 重复列名/类型转换错误拦截、全空行跳过计数；文件替换采用 **Copy-on-Write（CoW）+ 在飞查询版本租约**，失败保留旧版；MySQL 连接走 **SSRF 校验 + Fernet 加密**，共享连接防误删。 |
| **3. 可信语义治理中心** | 业务术语、指标定义（含乘法漏斗拆解公式）、表关系（`1:1/1:N/N:1/N:M`）、字段级禁查开关、表级强制规则、SQL 示例 Staging 飞轮 | **四态生命周期**（`DRAFT` / `ACTIVE` / `NEEDS_REVALIDATION` / `DISABLED`）；未审核资产与禁查字段绝不入大模型上下文；底层表结构变动通过 Schema Diff 精准失效受影响资产。 |
| **4. 多智能体智能问数** | 单轮问数、多轮追问（`PlanPatch` 上下文继承）、模糊时间/未配置指标主动澄清、同会话并发互斥与中断取消、全链路 `QueryTrace` | `IntentAgent`（快模型）+ `Supervisor` + `QueryAgent / AnalysisAgent` 编排；`S0` 确定性编译优先 + `S1/S2/S3` 递进生成；全链路输入前置拦截 + `SQLGlot` AST 只读校验 + 至多 2 轮受限修复 + 至多 2 批 Bounded ReAct。 |
| **5. 多维波动归因诊断树** | 对声明式乘法/加法/比率指标执行“为什么涨/跌”根因拆解 | **LMDI 对数平均迪氏指数法**，遇零值/负值边界自动切换**对称连环替代（Shapley 均值）**保证因子贡献之和严格收敛；受 `max_depth<=3`、Top-2 剪枝与 `max_sqls<=12` 预算限制，全部子 SQL 经 `SqlGuard`。 |
| **6. 受限二次统计分析** | 帕累托二八集中度分析、分位数统计（P25/P50/P75/P90 等）与结构化摘要/图表推荐 | 独立无网子进程 + Python AST 白名单校验，阻断 `os`/`open`/`__subclasses__` 等逃逸行为，限制输入 `<=5000` 行与 5 秒 CPU/墙钟超时。 |
| **7. 分析资产、导出与反馈** | 保存分析（允许同名区分 ID）、正式重跑与临时试算、完整授权 CSV/XLSX 导出、三态反馈闭环 | 重跑失败保留上次成功快照；删除会话擦除专属结果与密文参数但保留独立分析；删除数据集禁用语义并将分析标为不可运行；反馈处理绝不自动入库 Few-shot，须人工显式确认。 |
| **8. 6D 评测与消融体系** | 意图感知 6 维评分（D1~D6）、7 节点失败定位、`badcases/` 归档、`--run-ablations` 与 `--compare` | 内置 40 题真实 UCI 电商基准集与 18 表 20 题多表 JOIN/窗口/CTE 专项集，支持离线安全模式、在线大模型实测与 `LLM-as-Judge`。 |

---

## 三、技术栈与架构选型理由（Why）

### 3.1 技术栈总览

| 层级 | 技术选型（实际依赖版本） | 核心职责 |
|---|---|---|
| **前端展现与交互** | React `18.3` + TypeScript `5.7` + Vite `6.0` + Ant Design `5.22` + ECharts `5.5` + TanStack Query `5.62` + Zustand `5.0` | 企业级扁平工作台、SSE 流式渲染、诊断树与 ECharts 图表联动、Trace 观测抽屉、异步任务进度抽屉。 |
| **后端 API 与编排** | FastAPI `0.115+` + Pydantic `2.9+` + SQLAlchemy `2.0+` + Alembic `1.14+` | 模块化单体服务、REST API、`POST` SSE 流式查询、多 Agent 协同与状态机管理。 |
| **SQL 解析与安全** | `SQLGlot 25+` + Python `ast` + `subprocess` + `cryptography (Fernet)` + `argon2-cffi` + `PyJWT` | SQL AST 只读语法树守卫、沙箱代码 AST 白名单、MySQL 凭证加密、密码哈希与双 Token 认证。 |
| **数据与异步底座** | PostgreSQL 16（`pgvector` HNSW） + Redis 7（Streams & Broker） + Celery `5.4+` + MinIO（私有 Bucket） + `psycopg 3` + `PyMySQL` + `OpenPyXL` | 业务元数据与物理数据存储、混合向量检索、大文件异步流式导入/导出队列、结果快照与签名下载。 |
| **大模型与向量网关** | `httpx` + OpenAI-compatible 接口（阿里云百炼 `qwen3.5-flash` 轻/强档位 + `qwen3.7-text-embedding-flash` `1024` 维） | 轻重模型分层路由、自动分批向量化（`EMBEDDING_BATCH_SIZE=10`）、`enable_thinking` 透传、离线确定性降级。 |
| **工程质量与部署** | `ruff` + `pytest` + `scripts/check_security_baseline.py` + Docker Compose（开发栈 + `docker-compose.prod.yml` 非 root 生产栈） | 代码规范、自动化回归测试、防密钥泄露基线检查与一键容器化交付。 |

### 3.2 关键架构选型理由（为什么这么设计）

1. **为什么采用「FastAPI 模块化单体 + 独立 Celery Worker」，而不是微服务拆库？**
   - DataPilot 的核心价值在于语义治理、查询规划、权限门控与状态流转之间的强一致性（例如字段禁问会立刻影响 `SemanticRule`、`MetricDefinition` 与 `QueryResult`）。模块化单体（`apps/api/app/modules/*`）通过服务边界隔离与共享 PostgreSQL 事务保证 ACID，同时避免分布式事务复杂度；仅将大文件解析与批量导出剥离给 Celery Worker，兼顾研发效率与重任务隔离。
2. **为什么「普通问数走 FastAPI 直接 SSE 流式返回」，而「大文件导入/导出走 Celery + Redis Streams」？**
   - 普通问数需要百毫秒~秒级的阶段流反馈（理解问题 → 检索语义 → 生成 SQL → 归因节点 → 结果），若经 Celery 队列中转会平白引入调度延迟和断连复杂度；而大文件上传（百兆/数十万行）和完整导出属于长耗时重 I/O 任务，必须交给 Celery Worker，状态权威落 PostgreSQL `background_task` 表并通过 Redis Streams 推送进度（支持用户离开页面后重进恢复终态）。
3. **为什么用 PostgreSQL `pgvector` 合库，而不引入独立向量数据库（Milvus / Qdrant）？**
   - DataPilot 的检索对象主要是表、字段、指标、术语、规则和精选 SQL 示例（每数据集百级~千级对象），**最大的工程风险不是十亿级向量吞吐，而是「跨租户泄露」与「草稿/受限字段污染检索」**。将 `SemanticEmbedding` 直接存在 PostgreSQL 同库中，可以用一条 SQL 在同事务内联合 `owner_id`、`dataset_id` 和 `ACTIVE` 授权白名单过滤，彻底消除外部向量库数据同步延迟导致的越权或草稿泄露。
4. **为什么坚持「轻模型入口 + 确定性 `S0` 编译优先 + 强模型 `S1–S3` 兜底」？**
   - 纯端到端强模型生成存在成本高、延迟抖动大、简单聚合容易飘的问题。DataPilot 让快模型（`IntentAgent`）先做结构化意图分类，常规指标/聚合直接走确定性 `S0Compiler`（0 强模型 Token、毫秒级编译且 100% 稳定注入表级规则），仅把多表 JOIN/窗口（`S2`）和复杂多阶段 CTE（`S3`）交给强模型生成。在 40 题标准基准实测中，这一策略直接将 **Strong 模型 Token 压降为 0**、**P95 延迟降低 52.5%**。

---

## 四、整体核心链路

### 4.1 链路一：多智能体智能问数、安全守卫与 SSE 流式主链路

```mermaid
flowchart TD
    U["用户提问 (Question / Follow-up)"] --> Pre["1. 入口规划与前置安全门控 (resolve_query_plan)"]
    Pre -->|"禁查字段 / 系统表 / 注入 / 脚本逃逸"| Block403["403 SQL_NOT_ALLOWED 硬拦截"]
    Pre -->|"模糊时间 / 未配置指标 / 复合指标"| Clarify["SSE clarification 待澄清暂停"]
    Pre -->|"解析出 ResolvedQueryPlan"| Intent["2. IntentAgent 快模型意图分类 (失败降级规则)"]
    Intent --> Sup{"3. Supervisor 路由分发"}
    Sup -->|"data_query / clarify"| Ret["4. pgvector + 词法 RRF 混合检索"]
    Sup -->|"attribution (声明式指标)"| Attr["4b. AnalysisAgent 归因引擎 (LMDI / Shapley 诊断树)"]
    Sup -->|"deep_analysis"| Deep["4c. S0 取数 + Python AST 无网沙箱 (<=5000行)"]
    Ret --> Prune["5. Schema Linking 剪枝 (仅裁剪 LLM 上下文, 保留 Guard 全量白名单)"]
    Prune --> Router{"6. 复杂度策略路由 (choose_strategy)"}
    Router -->|"常规单表/无扇出"| S0["S0 确定性编译器 (0 Strong Token)"]
    Router -->|"自由查询"| S1["S1 Direct 生成器"]
    Router -->|"JOIN / 窗口 / 防扇出"| S2["S2 Plan-First 生成器"]
    Router -->|"环比 / 同比 / 队列 / 多阶段 CTE"| S3["S3 Divide-and-Conquer DAG"]
    S0 --> Guard["7. SQLGlot AST 只读校验 + 授权表/列 + 已审核 JOIN 门控 + LIMIT"]
    S1 --> Guard
    S2 --> Guard
    S3 --> Guard
    Attr --> Guard
    Guard -->|"失败 (<=2轮)"| Repair["8. Bounded ReAct 补证据 + 策略升级修复 (S1->S2->S3)"]
    Repair --> Guard
    Guard -->|"通过"| Exec["9. 只读执行 (SQLite 物理表 / MySQL ReadOnly)"]
    Exec -->|"deep_analysis"| Deep
    Exec --> Trace["10. 落库 QueryResult + QueryTrace 并推 SSE result / trace.summary"]
    Deep --> Trace
```

### 4.2 链路二：数据接入、CoW 版本替换与 Schema Diff 联动链路

```mermaid
flowchart LR
    File["Excel (.xlsx) / CSV 上传"] --> Parse["严格校验 (编码/重复列/全空行跳过/类型错阻断)"]
    Parse -->|"同步小文件 / 异步 Celery Worker"| Store["物理表写入 + 原文件存私有 MinIO"]
    Store --> Ver["DatasetVersion V1 生效 + 指针切换"]
    Ver -->|"新版本上传替换"| CoW["Copy-on-Write 创建 V2 (先写入后校验)"]
    CoW -->|"校验失败"| KeepV1["原子回滚, V1 继续可用"]
    CoW -->|"校验通过"| Diff["Schema Diff 增量比对"]
    Diff -->|"字段删除或类型不兼容"| Inval["仅将受影响指标/规则/表关系/示例置为 NEEDS_REVALIDATION"]
    Diff -->|"切换指针至 V2"| Lease["在飞旧查询继续绑定 V1 租约直至释放后回收"]
```

### 4.3 链路三：反馈闭环与「零泄露」评测回归链路

1. **反馈与 Staging 飞轮**：用户提交“结果不准确”反馈（`PENDING → RESOLVED → CLOSED` + `reopen`）时，仅记录问题与处理结论，**绝对禁止自动把反馈 SQL 或高赞对话 SQL 晋升为正式 Few-shot**；必须由创建者进入 Staging 队列人工审核确认（`human_confirmed=True` 且 `status="ACTIVE"`）后，才同步向量化并参与后续 RRF 召回。
2. **6D 评测与隔离**：`scripts/eval/run_eval.py` 通过 `check_golden_leakage` 自动核查黄金评测集与在线 `SqlExample` 库的归一化重合度，保证 **0 泄露**，并按意图权重输出 D1~D6 评分与 7 节点失败分布。

---

## 五、各模块设计深度拆解（Why & How）

### 5.1 身份认证与多租户安全（`apps/api/app/modules/identity/`）
- **为什么这么设计**：防止未激活邮箱账号滥用查询资源、防止密码泄露与 Refresh Token 劫持，并确保任何资源 ID 猜测均不泄漏跨租户存在性。
- **怎么实现**：
  - 密码采用 `argon2-cffi`（Argon2id）加盐哈希；注册激活和重置密码使用 **6 位数字一次性验证码**（默认 10 分钟 TTL），服务端仅存储哈希值并做用户/用途隔离与限流（`auth_rate_limit_*`），重置密码后立即撤销名下全部有效刷新会话。
  - Access Token（默认 15 分钟）仅驻留前端内存（`useAuthStore.ts`），Refresh Token（默认 14 天）通过 `HttpOnly` Cookie 轮换并在复用检测时吊销会话链。
  - 所有业务查询均在 Service 层强制带 `owner_id == current_user.id` 过滤，跨用户查询统一抛出 `404 NOT_FOUND`。

### 5.2 数据接入、MySQL SSRF 防护与 CoW 版本控制（`apps/api/app/modules/datasets/`）
- **为什么这么设计**：企业上传报表常见编码乱码（GB18030 vs UTF-8 BOM）、脏数据静默丢失导致算错数，以及替换文件时打断正在执行的问数查询。
- **怎么实现**：
  - **严格解析（`file_parser.py`）**：CSV 支持 `UTF-8` / `UTF-8-BOM` / `GB18030` 自动探测；Excel 仅支持 `.xlsx` 且默认不选中隐藏 Sheet；重复列名与类型错误直接返回定位到行/列的 `422 IMPORT_VALIDATION_FAILED`，全空行跳过并汇报跳过数；支持显式传入 `column_types` 覆盖混合编码列（如含字母的 SKU 编码）。
  - **Copy-on-Write 与租约（`versioning.py` / `physical_store.py`）**：每次导入或替换创建独立版本表（`imported__ds_<8hex>_v<major>_<minor>_<sheet>`）并绑定 `DatasetVersion`，在飞查询在执行期间持有源版本租约，替换切换原子更新指针，失败时保留原版无缝服务。
  - **Schema Diff（`schema_diff.py`）**：版本升级或 MySQL 刷新表结构时对比列集合与类型，**仅将依赖被删/不兼容字段的指标、规则、表关系和 SQL 示例标记为 `NEEDS_REVALIDATION`**，未受影响资产保持 `ACTIVE`。
  - **MySQL 外连安全（`mysql_inspector.py`）**：连接测试前强制执行 SSRF 内网/回环 IP 与端口白名单校验（可通过 `MYSQL_ALLOW_PRIVATE_NETWORKS` 受控开关）；连接密码使用 `Fernet` 对称加密落库；自动读取外键生成 `DRAFT` 候选 `TableRelation`；删除数据集仅解除引用，**不级联删除共享 `Datasource`**，被引用时禁止删除连接。

### 5.3 可信语义治理层（`apps/api/app/modules/semantics/`）
- **为什么这么设计**：把大模型最容易出错的“业务黑话、过滤口径、多表关联基数、敏感列屏蔽”从隐式 Prompt 抽离为显式、可审核、版本化的结构化元数据。
- **怎么实现**：
  - 核心实体：`SemanticTerm`（同义术语映射）、`MetricDefinition`（支持 `SIMPLE` / `MULTIPLICATIVE` / `ADDITIVE` / `RATIO` 与分解定义）、`TableRelation`（左右表、关联键与基数 `1:1 / 1:N / N:1 / N:M`）、`SemanticRule`（表级强制过滤规则，如 `order_status = 'COMPLETED'`）、`SqlExample`（Staging 待审核与精选示例）。
  - `get_trusted_semantic_context()` 严格过滤，只允许 `status == "ACTIVE"` 且 `is_query_allowed == True` 的资产进入规划与模型上下文；`forbidden_fields` 独立收集供安全拦截使用。

### 5.4 多 Agent 协同、轻重模型分层与 `QueryTrace`（`apps/api/app/modules/query/agents/`, `streaming/service.py`）
- **为什么这么设计**：单一长 Prompt 既慢又贵且难以定位失败节点；需要将意图判断、策略路由、预算控制和全链路可观测性解耦。
- **怎么实现**：
  - **入口识别（`intent_agent.py`）**：`IntentAgent.classify` 调用快模型档位（`LLM_FAST_MODEL`）输出严格受控的 `IntentPacket`（区分 `data_query` / `attribution` / `deep_analysis` / `clarify` / `unsupported`），具备多字段过滤、`clarification -> clarify` 规范化、以及快模型异常时自动回退至确定性规则分类（`classify_with_rules`）的高可用能力。
  - **路由分发（`supervisor.py`）**：将 `attribution` / `deep_analysis` 交由 `AnalysisAgent`，常规与复杂 SQL 查询交由 `QueryAgent`。
  - **预算护栏与观测（`harness.py` & `QueryTrace`）**：`ExecutionHarness` 记录 7 大节点状态（`intent` / `retrieval` / `plan` / `sql_guard` / `execution` / `attribution` / `synthesis`）、`fast/strong` 两档模型的调用次数/Token/耗时、检索证据与诊断树/沙箱摘要，最终落库 `query_trace` 表；前端可通过 `GET /api/v1/query/turns/{turn_id}/trace` 查看详细观测数据（而用户 SSE 流中严格屏蔽 `S0~S3` 等内部策略标签）。

### 5.5 混合检索与真实 Schema Linking 剪枝（`apps/api/app/modules/query/retrieval/`）
- **为什么这么设计**：当企业数仓存在十几乃至几十张表时，把全量 Schema 喂给强模型既浪费大量 Prompt Token，又会显著增加模型选错表、幻觉列名的概率。
- **怎么实现**：
  - **自动分批向量化（`embeddings.py`）**：`OpenAICompatibleEmbeddingClient` 支持按 `EMBEDDING_BATCH_SIZE=10` 自动分批调用网关 `/embeddings` 接口并对齐指定维度（默认 `1024`），在未配置网关时平滑降级为确定性 `LocalHashEmbeddingClient`。
  - **RRF 混合融合（`hybrid_search.py`）**：先构建 `owner_id + dataset_id + ACTIVE + is_query_allowed` 严格白名单，在 PostgreSQL 环境中通过 `pgvector` 余弦距离检索（SQLite 测试/本地环境自动回退 Python 余弦计算），与字符 n-gram 词法重叠度按 **Reciprocal Rank Fusion（$K=60$）** 融合重排，召回 Top-K 表并自动补齐已审核关联邻居（`TableRelation`），同时召回相关指标、术语、规则与已确认 `SqlExample`。
  - **无损安全剪枝（`streaming/service.py` 中的 `_prune_llm_context_payload`）**：仅对送给 LLM 的 `llm_context_payload`（`tables` / `metrics` / `table_rules` / `relations`）按检索结果及当前 `ResolvedQueryPlan` 必需表做交并集裁剪，**保留 `tables_by_id` 与 `relations_by_id` 全量供 `SQLGlot` 安全校验使用**，在 18 表真实数仓中实现 **61.1%–61.4% Schema 压缩率**与 **42.1%–55.5% 强模型 Token 节省**。

### 5.6 规划器、四级策略路由与纵深安全守卫（`planner/`, `routing/`, `generators/`, `execution/`, `evidence/`）
- **为什么这么设计**：SQL 生成既要覆盖简单查询的低成本与确定性，又要能处理多表防扇出和跨期 CTE，同时必须守住“绝不执行非授权/写操作 SQL”的工程红线。
- **怎么实现**：
  - **入口前置护栏与规划（`planner/service.py`）**：先拦截禁查字段、系统敏感表探针、DDL/DML/多语句注入（`_SQL_WRITE_INJECTION_RE`）与脚本/环境变量逃逸（`_CODE_EXEC_ESCAPE_RE`）；再处理模糊时间（`AMBIGUOUS_TIME`）与未配置/复合 KPI 澄清（`UNCONFIGURED_METRIC`）；通过最长指标名优先匹配与关联表维度消歧绑定 `ResolvedQueryPlan`，并自动注入表级 `SemanticRule`。多轮追问则由 `plan_patch.py` 增量修订 Plan。
  - **四级路由与生成器（`routing/router.py`, `generators/`）**：
    - `S0Compiler`：基于 SQLAlchemy Core 的确定性编译（优先命中，0 强模型 Token，遇到 `1:N / N:M` 扇出风险或复杂窗口/CTE 自动让权）。
    - `S1DirectGenerator`：直接自由 NL-to-SQL 生成。
    - `S2PlanFirstGenerator`：面向多表 JOIN、窗口排名、子查询，要求先生成结构化 `SQLConstructionPlan` 再产出 SQL，显式防 `1:N` 扇出与窗口 `HAVING` 误用。
    - `S3DivideConquerGenerator`：面向环比/同比/留存/多阶段聚合，生成并执行拓扑无环校验（Kahn 算法）的 `SubtaskDAG`，合成单条 CTE 流水线 SQL。
  - **安全守卫与受限自愈（`sql_guard.py`, `recovery.py`, `react_tools.py`）**：`validate_sql_candidate` 基于 `SQLGlot` 解析 AST，强制单条只读 `SELECT/CTE`、阻断危险函数与系统 Schema、校验所有物理表与列白名单、强制跨表 JOIN 必须存在连通的 `ACTIVE TableRelation`、并注入上限 `LIMIT`（2000）。若执行失败，通过 `decide_recovery` 触发至多 2 轮受限修复与至多 2 批 `BoundedReActAgent`（`get_table_schema` / `get_relation_info` / `sample_distinct_values`）补采证据并支持策略升级。

### 5.7 声明式指标归因引擎（`apps/api/app/modules/query/attribution/`）
- **为什么这么设计**：业务追问“为什么 GMV 跌了”时，通用大模型直接写 SQL 极易漏维度或算错贡献度；需要数学上严格加和收敛、且每条查询均受安全护栏约束的白盒诊断树。
- **怎么实现**：
  - `formula.py` 对 `MULTIPLICATIVE` 指标做符号恒等式校验（例如 $GMV = 订单数 \times 件单量 \times 件单价$ 中分子分母必须精确约分等于总字段），防止配错归因口径。
  - `engine.py` 实现 `decompose_multiplicative_change`：当基期与当期因子均为正数时使用 **LMDI（对数平均迪氏指数法）**；一旦遇到零值或负值边界，自动无缝切换为**对称连环替代法（Shapley 均值）**，保证所有因子的贡献额之和严格等于指标总变化量 $\Delta V$；随后按 `ATTRIBUTION_MAX_DEPTH=3`、每层 Top-2 贡献分支下钻、总子查询预算 `ATTRIBUTION_MAX_SQLS=12` 递归构建可溯源诊断树，每一步下钻 SQL 均通过 `validate_sql_candidate` 校验。

### 5.8 受限 Python 统计分析沙箱（`apps/api/app/modules/query/sandbox/`）
- **为什么这么设计**：帕累托二八分层、分位数分布等统计后处理逻辑用纯 SQL 表达冗长且易错，而直接 `exec()` 模型生成 Python 代码极易造成服务器 RCE 安全事故。
- **怎么实现**：
  - **双重隔离**：先通过 `ast_guard.py` 解析脚本 AST，严格校验仅允许导入白名单模块（`math`, `statistics`, `collections`, `itertools`, `decimal`, `pandas`, `numpy`），封禁 `open` / `eval` / `exec` / `__import__` / `getattr` 及所有双下划线属性；再在 `runner.py` 中以独立无网受限子进程执行（配合 `RLIMIT_CPU` 与 5 秒超时限制），仅接收已授权且 `<=5000` 行的 SQL 结果集。

### 5.9 资产复用、完整导出、三态反馈与异步 Worker（`analysis/`, `feedback/`, `storage/`, `workers/`）
- **导出（`query/exports.py` & `storage/`）**：支持完整授权结果导出与当前展示范围导出（CSV/XLSX），明确标注来源（Excel 绑定版本号、MySQL 重查询时间与范围完整性），文件存私有 MinIO Bucket，下载走租户鉴权与短效预签名 URL（默认 900s）。
- **我的分析（`analysis/`）**：保存结构化 `QueryPlan` 与最近成功快照，支持同名不同 ID 独立资产；正式重跑成功覆盖快照、失败保留旧快照；临时改参试算不污染正式定义；底层数据集删除时清理快照并标记分析为 `DATASET_DELETED`。
- **反馈与 Worker（`feedback/`, `workers/`）**：支持三态流转（`PENDING` / `RESOLVED` / `CLOSED`）与重开；Celery Worker 采用持久化 `background_task` + Redis Streams 实时事件流实现异步大文件导入与导出。

### 5.10 前端 B2B 信息架构与体验规范（`apps/web/src/`）
- **路由与页面骨架（`App.tsx`）**：分为认证页（`/auth`）、工作台总览（`/workbench`）、数据集列表/创建/详情（`/datasets/*`）、语义管理（`/semantics`）、智能问数工作区（`/query`）和我的分析（`/analyses`），配合全局任务进度抽屉（`TasksDrawer`）、反馈抽屉（`FeedbackDrawer`）与全链路观测抽屉（`QueryTraceDrawer`）。
- **设计语言与工程约束**：采用成熟扁平 B2B 企业级规范（主色 `#2563EB`、中性灰白画布 `#F7F8FA` / `#FFFFFF`、`1px solid #E5E7EB` 细线边框，禁用渐变与娱乐化装饰），严格禁止在用户态文案中泄露任何内部工程编号或底层架构枚举，所有页面直连真实后端接口（零本地 mock store）。

---

## 六、6D 评测体系、双基准实测数据与核心 Trade-off 复盘

### 6.1 意图感知 6D 评测与 7 节点失败归因（`scripts/eval/`）
- **六大评测维度**：`D1` 归因主因命中精度、`D2` 归因诊断树深度/预算/加和收敛度、`D3` 工具调用轨迹与步骤预算、`D4` 结论 Rubric 质量（支持 `LLM-as-Judge` 与确定性回退）、`D5` SQL 只读 AST/规则注入/真实数值准确度、`D6` 摘要数值忠实度（程序化核对防数字幻觉）。
- **防刷分机制**：通过 `check_golden_leakage` 在每次评测后核查评测题与示例库重合度，确保 **0 泄露**；任一启用维度得 0 分即判不通过，并自动定位首个故障节点归档至 `badcases/`。

### 6.2 双基准在线大模型实测结果（`qwen3.5-flash` + `qwen3.7-text-embedding-flash`）

| 评测集 | 实验组 | 6D 均分 | 通过率 | Schema 压缩率 | P50 / P95 (ms) | Fast / Strong Tokens | 核心结论 |
|---|---|---:|---:|---:|---:|---:|---|
| **标准基准**（40 题，UCI 3 表，51.6 万行聚合） | Baseline（纯底表） | 71.09 | 45.0% | 0.0% | 1,367 / 4,315 | 13,411 / 17,605 | 缺口径规则与归因引擎，问数口径偏差严重 |
| **标准基准**（40 题） | **完整 V1.5** | **98.54** | **100.0%** | — | **1,605 / 2,050** | **13,800 / 0** | 意图零误判；`S0`+归因+沙箱使 **Strong Token 归零**，P95 **-52.5%** |
| **复杂多表基准**（20 题，自建 **18 表**星型/雪花数仓） | Baseline（纯底表） | 54.40 | 40.0% | 0.0% | 7,918 / 14,511 | 8,982 / 157,649 | 无已审核 `TableRelation`，9 题 JOIN 被 `sql_guard` 阻断 |
| **复杂多表基准**（20 题） | + 语义规则（全量 18 表） | 85.20 | 75.0% | 0.0% | 8,358 / 22,151 | 9,543 / 311,710 | 解锁多表 JOIN 与规则，`S2` 8/12、`S3` 4/5，但强模型 Token 飙升 |
| **复杂多表基准**（20 题） | **完整 V1.5（+ 混合检索剪枝）** | **85.20** | **75.0%** | **61.4%** | **7,824 / 18,909** | 9,573 / **180,417** | 18 表剪枝至 ~7 表，**强模型 Token 降低 42.1%**（`311,710 → 180,417`），0 泄露 |

### 6.3 关键产品与工程 Trade-off 复盘（面试高频问题）

1. **准确率（口径安全） vs 零配置易用性**：坚持未确认草稿（指标/表关系/示例）绝不自动生效；后续向普通业务人员演进时，通过「导入后业务化表关系推荐卡（隐藏 `1:N` 术语）+ 对话按需澄清沉淀」降低上手成本，而不放弃审核门控。
2. **确定性编译（`S0`） vs 端到端大模型生成（`S1–S3`）**：用确定性编译吃掉常规取数与归因下钻，把有限的强模型 Token 预算集中用在真正需要多表规划、窗口函数和多阶段 CTE 的长尾问题上。
3. **规则前置护栏 vs 模型自带安全提示词**：实测中发现 Prompt 约束会让模型“静默洗掉”用户输入中的 `; UPDATE ...` 而返回 200；企业审计要求显式拒答与留痕，因此必须采用「输入前置拦截 + `SQLGlot` AST 校验 + 只读数据库权限」三层纵深防御。
4. **全量 Schema 注入 vs 混合检索剪枝召回边界**：18 表场景下 `top_k_tables=5` + 1-hop 关系邻居可稳定拿到 61.4% 压缩率与 42.1% 强模型省流，但也暴露出 3+ 跳雪花链（如 `mt_join_05`）可能因邻居配额截断遗漏最末端维表——后续可通过「多跳关系图扩展 + 1~2 条人工确认窗口 Few-shot 示例」进一步将复杂集通过率从 75% 推向 90%+。
