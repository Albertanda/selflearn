# SL-01 六学科原创合成基准

状态：`worker_verified`（SL-01-04）。全部内容是本阶段为测试手写的**原创合成材料**；不是教材、真题、课堂录音、网页或用户资料。人名、机构、法规、案例、公司和年份均为虚构。许可证：**CC0-1.0**。

## 文件

| 文件 | 作用 |
|---|---|
| `corpus.json` | 24 份材料、全部块文本、格式、角色、来源/作者/方式/许可、语义近似对与跨科同名术语 |
| `queries.json` | 72 条查询：48 development + 24 frozen；逐条 relevant/excluded 标签、意图、预期行为、标签 |
| `manifest.json` | 计数、格式、逐文档 hash、corpus/query 文件与 canonical hash、冻结标签 hash、生成器与限制 |
| `generate.py` | 只向显式临时目录生成 TXT/MD/原生 PDF/扫描 PDF/PPTX/DOCX/JPG/PNG；不把二进制提交入库 |
| `../evaluate.py` | 数据集/标签/冻结 hash 校验 + 确定性词法 BM25 参考基线；没有模型、向量、解析或网络调用 |

设计说明：本基准是 SL-01 的工程/标签基础，不是未来产品检索的答案表。后续阶段不得把这里的 gold 排名写死进产品代码，也不得用真实模型准确率宣传替代 A/B 测试。

## 科目与格式

每科 4 份（primary/reference/practice/assessment），共 24 份：

| 学科 | 主题示例 | 格式 |
|---|---|---|
| 理工 | 能量、速度/速度矢量、摩擦、单位 | TXT / MD / JPG / 扫描 PDF |
| 计算机 | 稳定排序、进程/线程、复杂度、接口/实现 | MD / TXT / DOCX / 原生 PDF |
| 经管 | 2025 表、万元/元、毛利率/营业利润率、市场均衡 | 原生 PDF / TXT / DOCX / 扫描 PDF |
| 人文社科 | 1919 解释、史料视角、条约/停战、偏见 | TXT / PPTX / MD / PNG |
| 法律/规范 | 2024 条款、版本、例外、C-42、void/voidable | TXT / MD / DOCX / 原生 PDF |
| 语言 | 法语副词、重音、savoir/connaître、多可接受翻译 | TXT / PPTX / DOCX / PNG |

物理格式计数：`txt=6, md=4, jpg=1, native_pdf=3, scanned_pdf=2, docx=4, pptx=2, png=2`。扫描 PDF 由图片页组成，不伪造文字层；原生 PDF 的文字层来自作者原文。

## 覆盖内容

- 公式、单位、条件、图示/表格占位、计算/证明题；速度与速度矢量不可混为同义。
- 代码缩进、`<`/`<=`、伪代码、复杂度、无完整答案题、接口 ≠ 实现。
- 表格、币种/年份、万元/元、百分比 vs 百分点、旧年度不能当本年度。
- 年代/引用、观点 vs 普遍事实、相似制度名不同年代、反例。
- 条款编号、2023/2024 版本、例外、案例适用条件、材料事实 ≠ 法律结论。
- 法语重音/音标、例句、阅读、翻译、多个可接受答案、déjà/encore/savoir/connaître。
- 跨页/跨文件题、同题号不同章节、同名不同科目、去年考过但今年不考、不完整题、语义近似但不合并。
- 每科至少一对语义近似概念（`semantic_pair`，7 对）和跨科同名术语（equilibrium / bias / exception，覆盖六科）。

## 查询分配

每科 12 条 = 8 development + 4 frozen。每科均含精确位置、概念/方法、完整原题、跨材料、考试证据、无答案/不应回答；development 另含“去年考过今年不考”和同题号不同章节。frozen 固定为跨科同名、跨页/文件、不完整题、语义近似不合并。

冻结 hash 只覆盖 24 条 frozen 查询正文（canonical JSON）：

`125b9cc00fd979572aac5aa62ed80e37e930b412bffe112c6c007da60ef9da36`

任何冻结标签改动必须显式重算并记录原因；SL-01 完成后不得为调参重写冻结集。

## 校验与基线

```bash
cd "$(git rev-parse --show-toplevel)"
.venv/bin/python tests/subject_learning/evaluate.py \
  --output plans/subject-learning-foundation/BASELINE.json
```

基线是**参考词法 BM25**（k1=1.2, b=0.75, top10, 固定 min_score）。不是产品检索，也不是 RAG/向量/重排结果。环境字段固定：

- `vector_mode=none`, `rerank_mode=disabled`, `parser_mode=not_used`
- `live_model_calls=0`, `product_retrieval=not_run`
- `real_parser_quality=not_run`, `ocr_quality=not_run`, `asr_quality=not_run`

当前基线全量 Recall@5 = 0.9444、MRR@10 = 0.9229、nDCG@10 = 0.9156；6 条无答案查询全部被词法检索误命中（abstention=0），6 条语义近似 frozen 查询出现 sibling hit。这些是**故意保留的基线失败模式**，不是通过标准；后续实际检索/重排需要单独评测，且不能以本基线作为目标答案。

`BASELINE.json` 的 `failures` 给出失败 query ID 和类别（`no_answer_false_positive`、`forbidden_similar_hit` 等）。指标只代表 24 份合成材料上的块级检索，不代表真实文档识别、OCR、ASR 或模型效果。

## 物理格式生成

```bash
tmp=$(mktemp -d)
.venv/bin/python tests/subject_learning/fixtures/generate.py --out "$tmp/physical"
```

只用测试/开发镜像已有库：`reportlab`、`pypdf`、`PyMuPDF`、`python-docx`、`python-pptx`、`Pillow`。它们是 fixture-only；不在产品依赖或启动路径中。生成器拒绝路径分隔符/越界文件名，只写 `--out`。二进制文件不入库，避免仓库膨胀和许可混淆。

扫描 PDF 使用图片页（预期文字层为空）；原生 PDF 保留文字层。解析器/OCR 对它们的实际识别质量不在 SL-01 的验证范围，报告记为 `not_run`。

## 哈希

| 对象 | SHA256 |
|---|---|
| corpus.json 文件 | `eb7def6b1142c0f34da7b347b9bce9abb5d882529b3f6a9c3b450b59506b2bbf` |
| corpus canonical | `0c91892f5ffec761765722421c1e91e2d306a90022223630e6f8171ded28497d` |
| queries.json 文件 | `0e9b313a4cfa1255bb8f21e5dd9c200817ba53936cbac85a94527cb12cfe4196` |
| queries canonical | `c1a6408eb1665c33e3765543dcb69087be50a21a65d4968ca987eb8e1fc94496` |
| frozen labels | `125b9cc00fd979572aac5aa62ed80e37e930b412bffe112c6c007da60ef9da36` |

逐文档 hash 见 `manifest.json.document_hashes`。修改任何材料/标签后必须同步 manifest 并保持 frozen hash 可审计；不允许为了提升指标事后改 gold。
