# SelfLearn · 分科学习助手

> **English Overview** · [Full English Guide (`README_EN.md`)](README_EN.md) · [中文文档](#中文说明)
>
> **SelfLearn** is a source-grounded multimodal AI study workspace for university STEM courses, forked and extensively re-architected from [HKUDS/DeepTutor](https://github.com/HKUDS/DeepTutor) (`v1.5.13`). It brings textbooks, lecture slides (PPT/PPTX/PDF), homework, past exams, and multi-segment lecture audio into isolated per-subject workspaces with explicit provenance and human-verifiable drafts.
>
> - **Hybrid Symbolic–Neural Document Parsing:** Multi-engine parsing (MinerU, Docling, PyMuPDF4LLM, VLM) paired with macro-free OOXML/OLE MTEF binary formula extraction and conservative PDF–PPTX page/segment fusion.
> - **Abstention-First Figure Agent:** A server-controlled, tool-routing multimodal figure reader that preserves uncertainty and abstains when visual evidence is insufficient rather than fabricating formulas or plot readings.
> - **Dual-Index Knowledge Architecture & RRF Retrieval:** Decoupled retrieval index (passages) and structured learning index (concepts, exercises, wrong-question mastery, timestamped lecture exam signals) fused via scale-invariant **Reciprocal Rank Fusion (RRF)** across exact, BM25, vector, and relation paths.
> - **Lecture Audio ASR & Sandboxed Reporting:** Asynchronous chunked lecture transcription (`ffmpeg` + OpenAI-compatible / Aliyun Qwen audio protocols) and per-task **`bubblewrap` (`bwrap`)** namespace-isolated scientific chart execution with 5-point numerical ODE consistency checks (fail-closed) and Typst PDF export.
> - **Real-World Evaluation Snapshot:** On a 10-document cross-disciplinary benchmark (767 pages, 30 fixed checkpoints), **757/767** pages yielded extractable study content and **24/24** non-scanned checkpoints entered strict verified text; a **294-page PDE** regression recovered **17 corrupted radicals** across 9 embedded formula objects; on **48 cross-disciplinary figures**, coverage improved from **24/48** (default OCR text) → **43/48** (+visible figure readings) → **47/48** (+verifiable candidates); **14/14** dual-index provenance checks and **44/44** isolation regressions passed. *(Scanned handwritten exams remain explicitly marked for source-page verification.)*
> - **Upstream Contributions:** Contributed merged fixes to [HKUDS/DeepTutor](https://github.com/HKUDS/DeepTutor) ([PR #1362](https://github.com/HKUDS/DeepTutor/pull/1362), [PR #3417](https://github.com/HKUDS/DeepTutor/pull/3417)).

---

## 中文说明

SelfLearn 是面向大学自学与期末复习的科目工作台。把课件、教材、作业和课堂录音放进同一门课，再围绕自己的材料提问、订正错题、整理考点。课件可以先按页阅读，对照原页修正公式、图解或题目条件，再把确认过的版本用于检索和复习。

*An AI study workspace for university courses. Review slides against their sources, transcribe lectures, and build searchable course notes with links back to the material.*

[English Guide](README_EN.md) · [首次安装](#环境准备) · [快速启动](#快速启动固定数据根) · [课件使用流程](#从一份课件开始) · [模型配置](#模型与供应商管理) · [更新记录](CHANGELOG.md)

## 从一份课件开始

1. **建科目，上传材料。** 在科目资料页上传 PPT、PPTX，或把 PDF 的资料类型选为「课件」。仅有一种格式也能使用。开启自动识别后，默认逐页进行图像识别，也可以选「仅补读问题页」。转换后的 PDF 用于逐页对照，资料列表中仍保留一份课件。
2. **打开预览，核对草稿。** 通读草稿，或勾选「只看待核对页」。点击「放大原页」检查指数、希腊字母、题目条件或图中关系。可修改本页正文、核对图解；有些图片页仍可能缺文，模型也可能把形近符号读错。若 PPT 转换后版式有变化，可以补充原软件导出的同版 PDF。
3. **确认正文。** 整份确认后生成正式版本。暂时无法判定的内容可选择「部分确认并保留以上疑点」，保留不同读法和原页依据，方便复习时回查。
4. **手动建索引。** 在资料页选择材料、预算和索引类型。检索索引用于找原文，学习索引用于关联知识点、原题和来源。上传、识别和确认课件都不会自动建立索引。

## 还可以做什么

| 场景 | 操作 |
|---|---|
| 整理课堂录音 | 将一堂课的多段录音归到同一课时，按顺序转写。查看教师强调、考试提醒及对应录音和时间，再把课堂重点纳入学习材料。 |
| 对照两个格式 | 手中已有同版 PDF 和 PPTX 时，可以按页码配对或按内容查找对应页，在来源栏比较候选、批量保存选择并发布融合正文。 |
| 建设科目资料库 | 按教材、课件、作业和往年试题归类，可备注和分组；预览解析文本、修改正文，并查看覆盖情况。 |
| 练习与复习 | 记录错题与作答证据，查看知识点掌握情况，生成 PDF 或 Word 复习资料。 |
| 使用自选模型 | 分别配置对话、嵌入、语音与视觉模型，查询服务端模型目录，也可接入兼容的学校网关。 |

项目使用 Python / FastAPI 和 Next.js / React，主要运行环境为 Ubuntu 或 WSL。资料和学习记录存放在本地 `data/`。启用云端解析、视觉识别或语音识别时，相关文件、页图或音频会发送到配置的服务，费用取决于供应商及用量。

基于 [HKUDS/DeepTutor](https://github.com/HKUDS/DeepTutor) 开发，采用 [Apache-2.0](LICENSE) 许可。上游原版介绍见 [UPSTREAM.md](UPSTREAM.md)。

## 快速启动（固定数据根）

首次先按下方「环境准备」建好虚拟环境。**推荐使用本 fork 的 wrapper**；它会从脚本真实位置解析
checkout、覆盖继承的 `DEEPTUTOR_HOME`，切到仓库根并用该根自己的 `.venv/bin/deeptutor` 启动：

```bash
# 在仓库根目录使用相对路径；不需要先激活虚拟环境
./scripts/start_selflearn.sh

# 开发模式：--dev 原样转发给 deeptutor start
./scripts/start_selflearn.sh --dev
```

从任意 cwd 调用时，使用脚本的完整路径，例如 `/path/to/selflearn/scripts/start_selflearn.sh`。

wrapper 会拒绝调用者传入 `--home` 或 `--home=...`，因为显式 Typer 参数会覆盖固定数据根；
缺 `.venv`、缺本地 CLI 或 CLI 不可执行时它具名失败，不回退系统 PATH、不自动安装。CLI 退出码原样透传。

等价的直接启动方式（**必须在仓库根执行**，并显式固定 home）：

```bash
# 先进入你克隆的仓库根目录
DEEPTUTOR_HOME="$PWD" ./.venv/bin/deeptutor start --home "$PWD"
```

分开启动时同样要固定 root：

```bash
# 在仓库根目录
DEEPTUTOR_HOME="$PWD" PYTHONPATH="$PWD" ./.venv/bin/python -m uvicorn deeptutor.api.main:app --host 0.0.0.0 --port 8001

# 另一个终端，从仓库根进入前端目录
cd web
node ./scripts/dev.mjs
# 生产构建：node ./scripts/build.mjs && npx next start -p 3782
```

默认浏览器地址为 `http://localhost:3782`，后端为 `http://localhost:8001`；端口占用时以启动日志为准。
在启动器所在终端按 **Ctrl+C**，启动器会通知并清理它启动的前后端进程；分开启动时在各终端分别停止。
关闭项目不会删除科目、配置或学习记录。

> **数据根规则**：`deeptutor/runtime/home.py` 本身仍按「显式 `--home` → `DEEPTUTOR_HOME` →
> 当前工作目录」解析；S12 没有改变这个全局回退行为。安全性来自上面的固定 wrapper/显式命令。
> 从别的目录直接运行 `deeptutor start` 仍可能静默创建空数据树，看不到已有科目。

环境版本、Typst/字体哈希和未验收项见 [`plans/phase1/ENVIRONMENT.md`](plans/phase1/ENVIRONMENT.md)。

## 当前能力与边界

### 模型与供应商管理

- 在设置中配置大语言模型（LLM）、嵌入、语音识别、视觉等服务；“默认模型”页面集中设置默认引用。
  浏览、编辑某个模型与更改默认模型分开，原“应用”按钮继续保留。
- 配好连接后，可首次自动获取模型并缓存，也可手动刷新和输入模型 ID。
  支持的目录接口包括 OpenAI 兼容接口及部分厂商原生接口；不提供目录的服务仍需手动配置。
- 新增模型时，优先填入接口提供的上下文、最大输出、嵌入维数等参数；有限官方文档补充带来源说明。
  **缺失参数保持未知**，不按模型名猜测；刷新不会静默覆盖人工设置或已有索引维数。
- 聊天按供应商/连接再选模型，显示用户设置的模型名称；思考强度按模型真实能力提供，
  包括厂商原生档位、开关或有说明的预算预设，不把所有模型强制映射为相同档位。
- 供应商下拉框末尾有“自定义供应商配置…”入口，可设置名称与图标。
  学校/组织网关须兼容对应服务已支持的协议；仅填写地址不代表支持任意厂商协议。
- 阿里云百炼已提供 LLM、嵌入和千问 ASR 等相关入口。ASR 的已验证型号与配置方法见
  [阿里云 ASR 说明](plans/aliyun-asr/README.md)。

密钥只在本机设置中保存，本仓库不附带可用凭据或任何个人模型连接。

### 知识库与上传

- **文档上传（prepare）**：服务端先做批量预检和存档，再进行识别、按设置自动修复并提供预览，
  上传不自动建立索引。需要检索或提取学习内容时，在资料页选择范围、索引类型和预算后手动建立。
  `documents` 表示当前资料源文件数；识别完成、待复核和实际索引覆盖分别显示。
- **课堂录音**可按课时组织多段音频。长录音按序切片、合并转写，失败片段可续跑。提取结果区分课堂强调、明确考试提醒、往年考试回顾等类型，可回查所属课时、录音和可用时间范围。课堂重点作为独立材料供手动建索引。长音频处理依赖 ffmpeg 和 ffprobe。
- **图解与覆盖**按页记录。函数图可保留图例、公式及曲线对应；几何断言或数值读法缺少依据时，草稿会保留疑点。可打开原图对照，按需采用、编辑或排除图解。
- **PageIndex**：本 fork 通过既有 rag 工具提供文档树 **outline**（`retrieval_kind=outline`），
  不是 query-grounded passage，也没有 PageIndex MCP 深度检索传输。MCP SDK 仅保留为兼容依赖。
- **知识点掌握度**：没有有效作答证据的聚合知识点显示为**未评估**（`mastery=null`、
  `evidence_count=0`）；0/untracked 只属于单条错题掌握度语义。没有证据不等于已掌握。
- **事实提取**：只有科目作用域的 chat 历史在触发摘要压缩时，才从摘要中提取 learner facts
  写入该科 `profile.json`；科目页画像编辑维护已有 goals/style，教材上传和科目接口不会自动抽取新事实。
  非科目聊天不会写科目画像。

### 导出、报告与删除

- `GET /api/v1/subjects/{id}/export` 导出**科目资料与学习记录**（C12 ZIP：manifest、科目记录、
  学习材料/KB 原件/已完成索引、completed 报告与复习包）。它**不含聊天历史**，也**不提供导入恢复**；
  settings 密钥、别科产物、旧导出 ZIP 和未完成/失败的 report run 不进入包。ZIP 经 manifest/
  逐文件 hash/CRC 独立复核后才发布。
- 图表报告的模型代码与 ODE 数值检查只能走**报告专用受限执行器**：默认只接受真实 `bwrap`
  逐任务 namespace 证明并通过健康探测的 backend；不满足时固定 503，不回退宿主进程。
  普通共享 sandbox runner 不构成报告隔离证明。ODE 检查是固定五点一致性，不等同于进程树 cgroup。
- 删除科目会清理学习树与公开产物树；两棵树先验证、再删除，registry 最后移除，失败不会报告成功。
  HTTP/WS与浏览器入口已在隔离环境验收，范围见第一阶段验收记录。

### 部署与验收范围

- S13/P50 已完成本机真实 bwrap 隔离、PNG/ODE、资源/清理及失败发布验收；S14 HTTP/WS和S15浏览器门也已通过。
- 上述验收使用确定性 fake 模型与隔离数据，运行真实本地应用入口；不代表真实供应商质量、真实凭据有效性或生产部署通过。
- 第一阶段已关闭，见 [验收与限制](plans/phase1/PHASE1_ACCEPTANCE.md)。
  S14 配置完整性事故保留[用户批准的单项例外](plans/phase1/data_baseline_exception.json)，不声称原配置已恢复。
- 认证默认关闭时是单用户模式；启用 `auth.json` 后 `/api/*`、`/ws/*` 由 `dt_token` cookie 控制。
  不要把服务暴露到公网后再依赖默认关闭的认证。

## 环境准备

需要 Python 3.11–3.13（本机验收使用 3.12）以及 Node.js / npm（本机验收使用 Node.js 22）。
这是源码安装路径；PyPI 上的 `deeptutor` 不等同于本仓库的定制版本。

```bash
git clone https://github.com/Albertanda/selflearn.git
cd selflearn

# 项目不支持 Python 3.14
python3.12 -m venv .venv
./.venv/bin/pip install -e ".[dev]"

# 安装前端依赖
cd web
npm ci
cd ..

# 启动；生产模式首次会构建前端，源码变化后自动重新构建
./scripts/start_selflearn.sh
```

支持的源码 extras：

```bash
pip install -e ".[server]"          # API/Web 服务依赖
pip install -e ".[cli]"             # CLI-only 依赖
pip install -e ".[parse]"           # 可选文档解析引擎
pip install -e ".[formula]"         # 可选，读取 PPTX 内嵌的 MathType 公式对象
pip install -e ".[math-animator]"   # Manim 动画（另需系统 LaTeX/ffmpeg）
pip install -e ".[dev]"             # server + 开发/测试工具
pip install -e ".[all]"             # server + math-animator + dev
```

图表、图注与化学结构的可选本地工具可在「设置 → 文档解析」查看并测试。部署方式见[本地图解工具安装说明](packaging/figure-tools.md)。

`.[partners]`、`.[tutorbot]`、`.[matrix]`、`.[matrix-e2e]` 已移除；不再有伙伴/Matrix 安装面。

## 工具链

按需准备功能依赖。生成 PDF 复习资料需要 Typst 与字体，以下为 Ubuntu / WSL 的配置示例。

```bash
mkdir -p tools/bin tools/fonts
# Typst v0.15.1（静态 musl 版）
curl -L -o /tmp/typst.tar.xz https://github.com/typst/typst/releases/download/v0.15.1/typst-x86_64-unknown-linux-musl.tar.xz
tar -xJf /tmp/typst.tar.xz -C /tmp/ && cp /tmp/typst-x86_64-unknown-linux-musl/typst tools/bin/
# 中文字体（Windows 源码或任意 CJK 字体均可；代码默认读取 tools/fonts/SimsunExtG.ttf 与 msyh.ttc）
cp /mnt/c/Windows/Fonts/SimsunExtG.ttf /mnt/c/Windows/Fonts/msyh.ttc tools/fonts/ 2>/dev/null || true
```

- **LibreOffice Impress**（`soffice`）、`bwrap`、`prlimit` 和 `timeout` 用于在隔离环境中将 PPT/PPTX 转成 PDF。建议安装课件所用字体，以减少替换引起的版式变化。
- **Typst** v0.15.1（`tools/bin/typst`）：PDF 渲染（`--font-path tools/fonts` 提供 Microsoft YaHei / SimSun-ExtG）
- **ffmpeg / ffprobe**：长录音探测、格式归一化与切片；路径配置见下方
- **bubblewrap (`bwrap`)**：图表报告专用隔离执行；需要系统允许相应 namespace 能力，缺失或探测不通过会拒绝执行
- **matplotlib**：图表渲染（报告专用沙箱内执行，带固定五点 ODE 一致性检查）
- **python-docx** / **tiktoken** / **scipy** / **numpy**

## 配置（`data/user/settings/`）

| 文件 | 内容 |
|---|---|
| `model_catalog.json` | 各服务连接、模型、默认引用和自定义供应商定义 |
| `asr_media.json` | 可选的 ffmpeg / ffprobe 绝对路径 |
| `document_parsing.json` | 可选文档解析引擎配置 |
| `token_budget.json` | 节省 Token 开关 + context_ratio（0.1–0.95） |
| `vision_strategy.json` | 视觉策略：auto / prefer_dedicated / dedicated_only |
| `auth.json` | 认证开关与账号存储（启用后由 cookie 保护 API/WS） |

`data/`、密钥、虚拟环境、工具二进制、字体、构建产物及 `.phase1-evidence/` 原始验收目录均不提交。
从 GitHub 克隆仅获取代码、测试和文档，须自行配置模型和工具；科目导出不是完整机器备份。

## 关键接口

```
POST /api/v1/subjects                                 新建科目
POST /api/v1/subjects/{id}/knowledge/upload           上传材料（文档 prepare / 音频 transcribe；索引需手动建立）
POST /api/v1/subjects/{id}/knowledge/{kb}/query       RAG 检索
POST /api/v1/subjects/{id}/wrong-book/check           AI 批改（错题自动入库）
POST /api/v1/subjects/{id}/wrong-book/{eid}/attempt   记录作答 → 掌握度更新
POST /api/v1/subjects/{id}/exam-points/detect         考点检测（粘贴转写）
POST /api/v1/subjects/{id}/review-pack                复习指南（format=pdf|docx）
POST /api/v1/subjects/{id}/report                     图表报告（ode_rhs 为图表数值校验基准）
GET  /api/v1/subjects/{id}/export                     科目资料与学习记录 ZIP 导出（不含聊天/无导入恢复）
```

## 数据布局

```
data/user/workspace/subjects/<id>/        # 科目树（M1 扩展）
  knowledge.json / materials/<type>/ / knowledge_bases/<kb>/
  wrong_book.json（含四档掌握度）/ exam_points.json（证据+学期）
  knowledge_points.json（知识点挂链）/ profile.json（偏好/目标/事实）
data/user/subjects/<id>/                  # 产物：复习指南/报告/备份（/api/outputs 下载）
```

`data/partners` 等历史目录可能仍出现在旧数据或迁移说明中；它们不再有运行时伙伴功能，
但不要为了“清理”删除仍含用户数据的目录。Compose 的数据挂载与迁移步骤见
[`CONTAINERIZATION.md`](CONTAINERIZATION.md)。

## 隔离测试入口

运行 Python 测试使用 `.venv/bin/python scripts/run_tests_isolated.py [pytest参数]`。省略参数运行完整测试；入口会在应用导入前创建临时 HOME/配置并阻断非测试网络。直接 `python -m pytest` 收集会被拒绝，以避免再次修改真实设置或调用真实模型。历史阶段日志中的旧命令只作历史记录。

长录音/浏览器验收需要显式媒体工具；Windows 二进制在 WSL 中可直接用引号包裹的绝对路径：

```bash
SELFLEARN_FFMPEG_BIN="/mnt/c/.../ffmpeg.exe" \
SELFLEARN_FFPROBE_BIN="/mnt/c/.../ffprobe.exe" \
./scripts/start_selflearn.sh
```

原生 ffmpeg/ffprobe 在 PATH 中时可省略两项；启动器不会安装或改写系统 PATH。
后端转写任务支持已适配的 OpenAI-compatible multipart STT 和阿里云千问 chat-audio 协议，
不等于支持所有云厂商的文件转写接口。

## 与上游的关系

本分支从 DeepTutor `feat/vision-model`、v1.5.13 基线发展，围绕科目工作区进行裁剪和修复。
Partner / Book CLI 及伙伴、Matrix 安装 extras 已移除；部分共享框架与依赖继续保留，
不把本分支描述为完全重写或已删除全部上游功能。上游 README 多语言归档保持原样。

本仓库的反馈与贡献请提交至 [Albertanda/selflearn](https://github.com/Albertanda/selflearn/issues)。
阶段任务包位于 `plans/`，记录当时的规划、契约与验收范围；其中“尚未实施”等文字可能是历史状态，
当前功能以本文、实际代码及最新独立验收结论为准。
