# Third-Party Notices / 来源与许可

本文件是**归因与来源说明**，不是完整法律许可审计。以各依赖包内 `LICENSE`/发行元数据为准；本仓库未对全部传递依赖做逐文件审计。

## 上游

本项目基于 [HKUDS/DeepTutor](https://github.com/HKUDS/DeepTutor) 裁剪和扩展。上游代码归属和 Apache-2.0 许可保留；上游原版说明归档在仓库 `UPSTREAM.md`，不代表当前分支功能。本仓库 `LICENSE` 为 Apache-2.0。

## 直接依赖（代表性）

| 组件 | 版本/范围 | 许可 |
|---|---|---|
| Python/FastAPI | fastapi 0.141.1 | MIT |
| Pydantic | pydantic 2.13.5 | MIT |
| httpx | 0.28.1 | BSD-3-Clause |
| Uvicorn | 0.52.4 | BSD-3-Clause |
| LlamaIndex Core | 0.14.24 | MIT |
| pytest | 9.1.1 | MIT |
| Ruff | 0.16.7 | MIT |
| Pillow | 12.3.0 | MIT-CMU |
| Next.js | 16.2.3 | MIT |
| React / React DOM | 19.x | MIT |
| i18next / react-i18next | 25.x / 16.x | MIT |
| lucide-react | 0.562.0 | ISC |
| Mermaid | 11.14.0 | MIT |
| Chart.js | 4.5.1 | MIT |
| Cytoscape | 3.33.1 | MIT |
| ExcelJS | 4.4.0 | MIT |
| jsPDF | 4.2.1 | MIT |
| Playwright Test | 1.57.0 | Apache-2.0 |
| TypeScript | 5.9.3 | Apache-2.0 |
| Tailwind CSS | 3.4.19 | MIT |

未列出的传递依赖沿用其各自包内许可；部署/分发前应重新生成完整的 SBOM/许可清单。

## 合成测试材料

`tests/subject_learning/fixtures/`、`tests/subject_workbench/fixtures/` 和本阶段迁移测试数据是项目作者为本项目原创生成的短小合成文本/结构，不含真实用户教材、个人数据、真实 API key 或真实供应商响应。它们用于确定性工程验收，不代表真实 OCR/LLM/embedding/rerank 效果。

物理格式样例（TXT/MD/PDF/PPTX/DOCX/图片）在测试临时目录由现有标准库/测试依赖生成；生成器需要的可选依赖不是产品必装依赖。详见 `tests/subject_learning/fixtures/generate.py`。

## 协议来源

- Jina Rerank v1: https://api.jina.ai/openapi.json 及 https://jina.ai/reranker/ （SL-07 协调验收已核对公开协议；未调用真实模型服务）
- Cohere Rerank v2: https://docs.cohere.com/reference/rerank （核对日期 2026-11-07；未调用真实服务）

真实供应商的条款、数据处理、费用和许可需用户/部署方自行复核；本项目不宣称已完成法律审查或商用授权。
