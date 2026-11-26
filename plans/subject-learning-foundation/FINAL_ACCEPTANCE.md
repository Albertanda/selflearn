# FINAL ACCEPTANCE — Subject Learning Foundation

日期：2026-11-07。状态：**worker_verified；accepted=false**。本文件是供协调者审查的最终验收材料，不是 worker 自批准；不自动开始其它阶段、真实迁移或用户发布。

## 1. 验收维度

| 维度 | 结果 | 依据 |
|---|---|---|
| 工程实现 | 通过（本包范围） | SL-01–08 检查点、最终源码与完整隔离 Python/Node/静态/构建 |
| A 确定性工程 | 通过 | 临时 home/合成材料/本地协议/受控响应；完整 Python **6324 passed / 22 skipped** |
| B 固定检索 | 通过 | 72 查询实际 query_service；Recall .9798 / nDCG .8994 / MRR .9381；逐项见下 |
| C 真实解析与模型 | **not_run** | 未授权真实供应商/真实 key/真实私有教材；不得宣称真实质量 |
| 部署 | **未完成生产部署** | 仅本机 WSL/隔离构建；无原生 Windows、集群、SLA、商用/法律/多租户审计 |

## 2. 六学科公共基准

数据：24 份原创合成材料（每学科 4）、72 查询（每学科 12；8 开发 + 4 冻结）；gold/标签/基线只读。`vector_mode=fixture`，64 维 SHA256 token-hash cosine，不含标签/真实 provider；重排关闭。

| 学科 | 查询 | 答案查询 | Recall@10 | nDCG@5 | MRR@5 | 无答案 |
|---|---:|---:|---:|---:|---:|---:|
| 理工 science | 12 | 11 | 1.0000 | .8858 | .8939 | 1/1 |
| 计算机 computer | 12 | 11 | .9545 | .8500 | .8409 | 1/1 |
| 经管 business | 12 | 11 | .9697 | .9308 | 1.0000 | 1/1 |
| 人文 humanities | 12 | 11 | 1.0000 | .9112 | 1.0000 | 1/1 |
| 法律 law | 12 | 11 | .9545 | .9088 | 1.0000 | 1/1 |
| 语言 language | 12 | 11 | 1.0000 | .9098 | .8939 | 1/1 |
| **总** | **72** | **66** | **.9798** | **.8994** | **.9381** | **6/6** |

- exact 单目标 Top-1 **5/5**；scope leak **0**；无答案 false positive **0**；排除兄弟命中 5（基线 6，单列；不是 scope leak）。
- 保留部分命中：`q_cs_04`、`q_bus_04`、`q_law_10`（1/2 gold，Recall .5）；未改标签/基线。`q_law_06` 为 no_answer 且正确 abstain。
- 开发/冻结：开发 Recall .9802/nDCG .9186；冻结 Recall .9792/nDCG .8658。
- 冷快照 148–162 ms；warm query p50 393.6 / p95 452.6 ms。只作本机记录，不作 SLA/跨硬件承诺。

## 3. 端到端与旧能力

- 全链路通过 `tests/subject_workbench/test_r3_integration.py` 及完整套件：上传/解析候选/质量复核/采纳/有效文本/学习/概念/完整题/审核/检索/来源/错题/聊天均有真实模块接线；物理格式小样例见 `tests/subject_learning/fixtures/generate.py` 和 `tests/subject_workbench/fixtures/`。
- 旧 DOC/SUB/UI/模型设置/聊天/权限回归在完整 Python/Node/浏览器中通过；真实配置/资料树未改写。
- Browser 守卫覆盖五页签、旧深链接、dirty、390/1440、中英/主题、迟到响应；SL-07 重排设置与 SL-06 检索/来源/聊天守卫保留。
- 解析/质量/学习/检索的 A/B 工程通过不等于真实 OCR/LLM/embedding/rerank 效果；C 层未运行。

## 4. 迁移工具

`scripts/migrate_subject_learning.py` 提供显式 `dry-run/backup/execute/status/rollback/recover`，目标/源显式，默认只读；只在临时合成历史副本演练。`sl05_knowledge.json` 由实际 `concepts.read_state`/review 消费者读取；旧 ID、源证据、未映射项保留，不按同名确认，不重抽取，不调用模型。

已演练：两种合成历史 schema、重复执行幂等、os._exit after backup、磁盘不足预检、坏 journal、后写 rollback CAS 冲突。真实用户库未执行迁移；真实迁移需单独 review。

## 5. 规模/隔离/可移植

- 1000 source units：冷快照 207.5 ms；warm BM25 p50 .759 / p95 .799 ms；候选 60、结果 20。
- 70 注册库→64 授权/64 查询/6 明确省略；并发 4、候选 60；超限显式 degraded。
- 本机：WSL2 Linux x86_64、Python 3.12.14、Intel Core Ultra 5 245KF、14 CPU、约 16 GB RAM。仅本机记录。
- 最小无 rerank catalog 可加载；旧 catalog 不改写、损坏不空写；无必选云供应商。
- `fcntl` 锁仅在 Linux/WSL 验证；Windows 路径字符串测试不等于原生 Windows 服务支持。

## 6. 已知限制（不得视为完成）

- **C 层未测**：真实 Jina/Cohere/LLM/embedding/OCR/VLM/MinerU 的质量、费用、额度、延迟和真实资料；无真实供应商调用/真实 key/真实教材。
- B 的 vector 是 fixture；不能宣称真实语义检索或重排提升。
- 浏览器测试按钮/部分协议用本地 mock；真实 HTTP 端点有 Python ASGI 覆盖，但无真实供应商 browser smoke。
- 真实用户迁移、发布、商业部署、多租户审计、法律/许可完整审计、原生 Windows 完整支持：未完成。
- 物理断电/真实磁盘故障、2000+ 概念浏览器压力、真实库恢复：未完成。
- 三条部分召回和排除兄弟命中保留，不隐藏。

## 7. 是否可开始用户试用

**不能直接用于真实教材/真实 key 的无监督生产试用。** 可在协调者验收后，以隔离临时 home、合成材料、无真实迁移、明确 C 层未验证为前提进行受控工程试用；真实用户数据/迁移/供应商效果必须在单独授权和备份/回滚演练后另批。用户必须知道模型/解析质量、费用和数据发送边界未验证。

## 8. 复现入口

```bash
REPO=/path/to/selflearn
cd "$REPO"
.venv/bin/python scripts/run_tests_isolated.py
cd web
npm run test:node
npx tsc --noEmit --incremental false
npm run i18n:check
```

固定 B：`tests/subject_learning/test_sl06_benchmark.py`（`SL01_EVIDENCE_DIR` 指向证据目录）。浏览器：`playwright.phase1.config.ts` + fresh `S15_EVIDENCE_DIR`。迁移只在临时合成副本：见 `MIGRATION.md`。

**结论：工程/A/B 通过，worker_verified；C 与真实部署未通过/未运行；accepted=false，等待协调者最终验收。**
