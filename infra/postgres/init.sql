-- DataPilot PostgreSQL 初始化脚本 (SDD V1.2 §3 / §18.2)
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";
CREATE EXTENSION IF NOT EXISTS vector;

-- 独立的内部 Excel/CSV 版本化物理表 Schema，禁止普通用户与 LLM 直接访问 platform 元数据表
CREATE SCHEMA IF NOT EXISTS imported;

-- 最小权限角色分离说明 (SDD §18.2，生产环境需按真实口令创建角色并授权)：
-- 1. platform_app_role: 仅访问平台元数据表（app_user / dataset / semantic_* / query_* / saved_analysis / background_task）
-- 2. import_worker_role: 允许在 imported schema 下创建与写入物理版本表（dataset_version）
-- 3. excel_query_role: 仅对已授权的物理版本表拥有 SELECT 只读权限，严禁写操作及跨用户读取
