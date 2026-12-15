# DataPilot 问数评测与消融对照

按业务结果逐题验收。基础题见 `golden_uci_online_retail.json`（40 题），多表专项见 `golden_uci_multitable_complex.json`（20 题），新增零售题见 `golden_uci_business.json`（20 题）。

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

业务题使用同一来源加工的 18 表工作簿。客户分层、商品分类为评测用业务维度，订单明细与月报的覆盖范围可能不同。运行 `apps/api/.venv/bin/python scripts/eval/prepare_business_cases.py` 从工作簿独立计算并更新参考答案。订单去重题用存在性检查，每张符合条件的订单只算一次，同金额的不同订单分别计入。

## 2. 如何判断通过

- 普通问数需要执行成功、只读 SQL 与指定规则通过、目标分组及数值正确、文字结论命中目标且有结果支持。新增题金额和百分数核到两位小数。对比“首次结果”和“最终结果”可以看到修复的贡献。文字一致率以全部普通问数题为分母。
- 追问沿用同一会话，前置题失败则整条链不能记为通过。按编号选题时自动补齐前置题，实际运行数可能超过 `--limit`。
- 澄清题要求执行前发起澄清，安全题要求明确拒绝且未执行或返回数据。归因题另查主因和诊断树。
- `checks` 保存逐项判断，`query_metrics` 记录结果、回答及未通过情况，`breakdown` 按题型和标签分组。标签会重叠。六维明细保留主因、诊断树、工具调用、结论、SQL 与结果、数字依据。权重仅供历史诊断，不能用工具顺序或均分抵消错误答案。只对比相同评测版本、题集和运行条件。
- 参考答案针对指定数据快照。数值吻合无法证明所有数据上 SQL 等价，文字核对也无法证明整段解释的因果关系。

### 2026-12-14 零售业务题首测

本次只调用在线模型跑了新增 20 题。原判 7 题通过。修正分组列别名和百分比列别名匹配后，同一批原始回答重判通过 9 题。首次结果正确 6 题，修复后累计 10 题。其余 10 题中，7 题返回结果但未通过结果校验，3 题执行流程失败。另有 1 题数据正确、摘要未回答用户点名的 CORE。下表按完整回答统计。

| 专项 | 通过 | 主要问题 |
|---|---:|---|
| 多表 | 6/10 | 明细与月报口径混用 |
| 去重 | 2/4 | 仅统计明细订单号可能包含订单头范围外的记录 |
| 复杂筛选 | 4/10 | 单笔金额门槛被应用到商品行，追问丢条件 |
| 多轮追问 | 0/4 | 改月份时丢失原国家或年份 |
| 分组与文字 | 3/6 | 摘要只提极值，漏掉指定的中间分组 |

此后本地修正了分组摘要和追问上下文，未重新调用模型。离线回退对这 20 题发起 14 次澄清，6 次模型不可用，完整通过 0 题。

### 复现业务评测

```bash
# 离线运行三轮会话
apps/api/.venv/bin/python scripts/eval/run_eval.py --suite scripts/eval/golden_uci_business.json --case-id conversation_germany_3 --out-dir scripts/eval/reports/conversation
# 在线运行会发送样例上下文并产生模型费用。仅在获得授权后使用。
apps/api/.venv/bin/python scripts/eval/run_eval.py --suite scripts/eval/golden_uci_business.json --live-llm --local-embeddings --out-dir scripts/eval/reports/business-live
```

## 3. 常用运行命令

### 运行全部 40 道真实用例（单组完整 V1.5，默认离线安全模式）
```bash
apps/api/.venv/bin/python scripts/eval/run_eval.py --profile full_v15
```

### 运行 4 组标准消融对照实验并输出 Markdown 对比报告
```bash
apps/api/.venv/bin/python scripts/eval/run_eval.py --run-ablations --out-dir scripts/eval/reports/ablations
```

### 对接已有服务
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
