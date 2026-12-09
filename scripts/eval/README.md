# DataPilot V1.5 6D 评测与消融实验脚手架 (`scripts/eval`)

本目录实现对齐 `SDD V1.3 §14.2`（`AC-67` / `AC-68`）的**数据集无关（Dataset-Agnostic）** 6 维意图感知评测 Harness 与 4 组消融对照框架，默认采用 **UCI Machine Learning Repository Online Retail (CC BY 4.0)** 真实英国电商交易记录（2010-12 至 2011-11，共 12 个完整自然月、`516,384` 条原始明细行经严格无篡改聚合形成），**不使用任何合成假数据**。

---

## 1. 数据集来源与制备

- **原始数据源**：[UCI Online Retail Dataset (ID: 352)](https://archive.ics.uci.edu/ml/machine-learning-databases/00352/Online%20Retail.xlsx)（CC BY 4.0）
- **生成/聚合脚本**：`scripts/eval/prepare_real_dataset.py`
  - 保留 `2010-12`～`2011-11` 共 12 个完整月份（剔除仅含 9 天的 `2011-12` 不完整切片，并在 `uci_ground_truth_stats.json` 中如实记录行数统计）；
  - 按 `InvoiceNo` 退单前缀 `C` 与正负数量标记真实状态 `COMPLETED` / `CANCELLED`，生成 3 张业务表：
    1. `MonthlyCountrySales`（439 行：按月 × 国家 × 状态聚合成交订单、件数、GMV、买家数，取消单合计 `713,811.94`，已完成 GMV 合计 `10,027,891.86`）；
    2. `MonthlyProductSales`（Top 50 真实 SKU 月度销量）；
    3. `CustomerDirectory`（Top 200 真实客户档案，用于禁查 PII 字段安全门控测试）。
  - 重新从原始下载文件聚合：
    ```bash
    apps/api/.venv/bin/python scripts/eval/prepare_real_dataset.py
    ```

---

## 2. 六维打分器与 7 节点失败归因

- `D1 factor_scorer`：主因因子定位精度（精确命中 100 / 次级命中 60 / 方向一致 30）
- `D2 tree_scorer`：归因树深度、查询次数预算（`max_depth <= 3, sql_count <= 12`）与贡献之和收敛校验
- `D3 tool_scorer`：调用轨迹（`must_call` 40 + `must_not_call` 25 + `ordering` 20 + `step_budget` 15）
- `D4 conclusion_scorer`：结论 Rubric 评分（支持 `--llm-judge` 调用强模型，离线支持确定性 Rubric 回退）
- `D5 sql_scorer`：`sqlglot` AST 只读检查 + 表级强制规则（`order_status='COMPLETED'`）+ 真实基准确数校对 / 安全拦截校验
- `D6 faithfulness_scorer`：摘要数字忠实度程序化核对（防数值幻觉）

所有不及格或任一启用维度为 `0` 的用例会自动归因到 `intent / retrieval / plan / sql_guard / execution / attribution / synthesis` 首个异常节点，并归档至 `scripts/eval/reports/badcases/<profile>/`。

---

## 3. 常用运行命令

### 运行全部 40 道真实用例（单组完整 V1.5，默认离线安全模式）
```bash
apps/api/.venv/bin/python scripts/eval/run_eval.py --profile full_v15
```

### 运行 4 组标准消融对照实验并输出 Markdown 对比报告
```bash
apps/api/.venv/bin/python scripts/eval/run_eval.py --run-ablations --out-dir scripts/eval/reports/ablations
```

### 对接真实在线服务（含阿里云百炼实测模型与 LLM-as-Judge）
```bash
apps/api/.venv/bin/python scripts/eval/run_eval.py \
  --base-url http://127.0.0.1:8000 \
  --token "<YOUR_JWT>" \
  --dataset-id "<YOUR_DATASET_ID>" \
  --suite scripts/eval/golden_uci_online_retail.json
```

### 自定义其他真实数据集（传入你自己的 Excel/CSV 与 Golden JSON）
```bash
apps/api/.venv/bin/python scripts/eval/run_eval.py \
  --suite path/to/your_golden.json \
  --dataset-file path/to/your_real_data.xlsx
```

### 对比两次评测报告（`--compare`）
```bash
apps/api/.venv/bin/python scripts/eval/run_eval.py \
  --compare scripts/eval/reports/ablations/baseline.json scripts/eval/reports/ablations/full_v15.json \
  --markdown-out scripts/eval/reports/ablations/diff.md
```
