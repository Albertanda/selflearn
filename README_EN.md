# SelfLearn — Source-Grounded Multimodal AI Study Workspace

[中文主文档 (`README.md`)](README.md) · [Changelog (`CHANGELOG.md`)](CHANGELOG.md) · [Upstream Reference (`UPSTREAM.md`)](UPSTREAM.md)

**SelfLearn** is a course-centric, source-grounded multimodal AI study workspace designed for university STEM self-study and exam review. Forked and extensively re-architected from [HKUDS/DeepTutor](https://github.com/HKUDS/DeepTutor) (`v1.5.13`), SelfLearn organizes textbooks, lecture slides (PPT/PPTX/PDF), problem sets, past exams, and multi-segment lecture audio inside isolated per-subject workspaces—prioritizing **verifiability, uncertainty preservation, and provenance back to the original page or timestamp**.

Built with **Python / FastAPI** and **Next.js / TypeScript** for Ubuntu / WSL, with all user data and credentials stored locally under `data/`.

---

## Core Architecture & Key Subsystems

### 1. Hybrid Symbolic–Neural Document Parsing & Courseware Review
- **Multi-Engine Parsing Abstraction:** Supports MinerU, Docling, DeepSeek OCR, PyMuPDF4LLM, MarkItDown, LiteParse, and text-only fallbacks alongside vision-model page rereading (`deeptutor/services/parsing/`).
- **Deterministic OOXML / OLE Binary Formula Recovery:** Inspects PPTX embedded MathType (MTEF v3/v5) and Office Math objects in memory without executing macros or OLE code (`pptx_formula_objects.py`, `office_math.py`), recovering symbols frequently dropped or corrupted by pure-VLM OCR.
- **Conservative Dual-Format Fusion:** When both PPTX and exported PDF copies of the same deck exist, supports page- and content-level alignment (`document_pairs.py`) and conservative per-segment candidate comparison and fusion (`document_fusion.py`).
- **Page-by-Page Drafts & Partial Confirmation:** Courseware is reviewed page by page against the rendered original before formal publication. Ambiguous equations, missing figure labels, or uncertain readings can be preserved via **partial confirmation** with alternative readings and page anchors rather than silently fabricated.

### 2. Abstention-First, Server-Bound Teaching Figure Agent
- **Bounded Tool Selection (`teaching_figure_agent.py`, `courseware_focus.py`):** A read-only planner chooses from a bounded tool catalogue (`read_context`, `visual_read`, `visual_context`, `native_shapes`, `native_chart`, `chemical_structure`, `chart_table`, `caption_ocr`, `calibrated_curve`, `geometry_relations`)—or **abstains** when evidence is insufficient.
- **Server-Side Control:** Only the server opens source files, renders crops, binds pixel/region evidence, and constructs claims, preventing hallucinated geometric relations or fabricated numeric axis readings.

### 3. Dual-Index Subject Knowledge Architecture & Multi-Path RRF Retrieval
- **Explicit Manual Indexing & Budget Control:** Uploading, parsing, or confirming materials never silently triggers indexing. Users explicitly select materials, token/cost budget, and index type:
  - **Retrieval Index:** Passage-level grounding back to source pages.
  - **Learning Index:** Structured subject graph linking concepts, exercises, wrong-question mastery states (four-level mastery; unassessed items remain `mastery=null`, `evidence_count=0`), and lecture exam signals.
- **Rank-Only Reciprocal Rank Fusion (`retrieval_fusion.py`):** Fuses `exact`, `keyword` (BM25), `vector`, and `relation` retrieval paths purely by rank (`RRF`, `k=60`) so incompatible retriever score scales are never naively summed.

### 4. Multi-Segment Lecture Audio ASR & Exam-Signal Alignment
- **Persistent Chunked Long-Audio Pipeline (`deeptutor/services/asr/`):** Probes, normalizes, and chunks long lectures via `ffmpeg`/`ffprobe`, supports resumable failed chunks, and dispatches across OpenAI-compatible multipart STT and Aliyun Qwen chat-audio protocols.
- **Lesson-Grouped Signals (`lesson_signals.py`):** Groups multiple recordings per class session and distinguishes classroom emphasis, explicit exam reminders, and past-exam reviews with back-references to lesson, recording, and timestamp range.

### 5. Sandboxed Scientific Chart Reporting & Verified Exports
- **Fail-Closed `bubblewrap` Execution:** LLM-authored plotting code and **5-point numerical ODE consistency checks** run strictly inside a dedicated per-task `bubblewrap` (`bwrap`) namespace executor—returning HTTP `503` if isolation health checks fail, never falling back to host execution.
- **Typst PDF / Word Generation & Audited Subject Export:** Renders CJK-ready review packs and chart-bearing reports via Typst (`v0.15.1`) and `python-docx`. Subject export (`GET /api/v1/subjects/{id}/export`) packages verified manifest + per-file SHA/CRC-checked archives (excluding secrets, chat logs, and failed runs).

---

## Empirical Evaluation Snapshot (Real Course Materials)

Rather than claiming blanket OCR accuracy, SelfLearn is evaluated on real cross-disciplinary academic materials with explicit failure boundaries:

| Evaluation Suite | Verified Result | Notes & Boundaries |
|---|---|---|
| **Cross-Disciplinary Non-Scanned Materials** | **24 / 24** fixed checkpoints in strict verified text; **757 / 767** pages extracted via MinerU | Covers 8 non-scanned textbooks, slides, DOCX, and engineering reports (10-document suite, 30 total checkpoints). |
| **Complex Formula & Long-Derivation Regression** | **294-page PDE** regression preserved; **17 corrupted radicals** recovered across 9 formula objects (Ch. 3 pp. 45, 52, 66) | Ch. 4 p. 49 recovered problem statement, two initial conditions, and main derivation; residual symbol/coefficient slips (e.g., dense piecewise formulas) still require source-page verification. |
| **Multimodal Figure Grounding Ablation** | **24/48** (default OCR text) → **43/48** (+visible figure readings) → **47/48** (+all verifiable candidates) | Significant multimodal gain on plot peaks and multi-panel rates; fine numeric readings and ambiguous geometry remain flagged for manual check. |
| **Scanned & Handwritten Exams** | **6 / 30** checkpoints (4 pending-verification completions, 2 expandable handwriting candidates) | Real VLMs still struggle with multi-column bleed, missed checkmarks, and strikethrough lines; verified stems support practice, while automated full-page answer keys remain intentionally restricted. |
| **Dual-Index Provenance & Cross-Material Recall** | **14 / 14** dual-index provenance checks passed; **44 / 44** isolation regressions passed | Offline textbook + slide comparison verified complementary recall with distinct source citations per file. |

---

## Quick Start (Fixed Data Root)

Requires **Python 3.11–3.13** (validated on 3.12) and **Node.js 22**.

```bash
git clone https://github.com/Albertanda/selflearn.git
cd selflearn

# Backend environment (Python 3.14 not supported)
python3.12 -m venv .venv
./.venv/bin/pip install -e ".[dev]"

# Frontend dependencies
cd web && npm ci && cd ..

# Launch with fixed data root (default UI: http://localhost:3782, API: http://localhost:8001)
./scripts/start_selflearn.sh
# Development mode:
./scripts/start_selflearn.sh --dev
```

Optional extras: `.[parse]` (document parsers), `.[formula]` (PPTX MathType binary formula objects), `.[math-animator]` (Manim).  
Optional system tools: `soffice` (LibreOffice Impress), `bwrap` (`bubblewrap`), `prlimit`, `timeout`, `ffmpeg`/`ffprobe`, and Typst `v0.15.1` (`tools/bin/typst`) with CJK fonts (`tools/fonts/`).

### Isolated Test Harness
Run backend tests through the isolated harness (creates a temporary `HOME`/config before app import and blocks non-test network calls):

```bash
./.venv/bin/python scripts/run_tests_isolated.py [pytest args]
```

---

## Key Subject API Endpoints

```text
POST /api/v1/subjects                                 Create subject workspace
POST /api/v1/subjects/{id}/knowledge/upload           Prepare documents or transcribe lecture audio (manual indexing)
POST /api/v1/subjects/{id}/knowledge/{kb}/query       Subject-scoped RAG query
POST /api/v1/subjects/{id}/wrong-book/check           AI grading (auto-logs verified mistakes)
POST /api/v1/subjects/{id}/wrong-book/{eid}/attempt   Record attempt & update four-level mastery
POST /api/v1/subjects/{id}/exam-points/detect         Detect exam signals from lecture transcripts
POST /api/v1/subjects/{id}/review-pack                Generate PDF / DOCX review guide
POST /api/v1/subjects/{id}/report                     Generate chart-bearing report (bwrap + ODE consistency check)
GET  /api/v1/subjects/{id}/export                     Export verified subject bundle ZIP
```

---

## Relationship to Upstream (`HKUDS/DeepTutor`)

SelfLearn originated from [HKUDS/DeepTutor](https://github.com/HKUDS/DeepTutor) (`v1.5.13`), removing unused Partner / Matrix / Book CLI surfaces while building a dedicated subject-learning, multimodal courseware-review, and dual-index architecture (`deeptutor/subjects/`). Shared base infrastructure remains under the [Apache-2.0](LICENSE) license (upstream archive preserved in [UPSTREAM.md](UPSTREAM.md)).

Related upstream contributions by the author merged into `HKUDS/DeepTutor`:
- [PR #1362](https://github.com/HKUDS/DeepTutor/pull/1362) — Fixed deterministic `TypeError` crash disabling `geogebra_analysis`, hardened JSON extraction for reasoning VLMs, added 240s async timeout guard and 11 unit tests.
- [PR #3417](https://github.com/HKUDS/DeepTutor/pull/3417) — Fixed OpenAI-compatible MiniMax vision capability auto-detection (`MiniMax-M3 / M3.1-Flash / M4`) with 72 targeted offline tests.
