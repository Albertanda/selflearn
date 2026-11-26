import assert from "node:assert/strict";
import test from "node:test";
import { initI18n, ensureLanguage } from "../i18n/init";
import { knowledgeStatusLabel, localizeUiText, retrievalModeLabel, subjectMaterialLabel } from "../lib/localize-ui";

test("Chinese UI copy, backend messages and literal keys follow language changes", async () => {
  const i18n = initI18n();
  await ensureLanguage("zh");
  await i18n.changeLanguage("zh");
  const t = i18n.t.bind(i18n);

  assert.equal(t("Subjects"), "科目");
  assert.equal(t("No subject"), "无科目");
  assert.equal(t("Text-only"), "纯文本解析（内置）");
  assert.equal(t("Query:"), "问题：");
  assert.equal(t("https://example.com"), "https://example.com");
  assert.equal(t("contextBudget.note.deferredTools", { count: 2 }), "2 个扩展工具按需加载，未被调用前不占用上下文。");
  assert.equal(subjectMaterialLabel("textbook", t), "教材");
  assert.equal(knowledgeStatusLabel("ready", t), "已就绪");
  assert.equal(knowledgeStatusLabel("future_status", t), "未知");
  assert.equal(retrievalModeLabel("hybrid", t), "混合检索");
  assert.equal(localizeUiText("Extracting plain text from Chapter 1.pdf...", t), "正在从 Chapter 1.pdf 提取纯文本…");
  assert.equal(localizeUiText("KB 'advanced-math' is not ready (status=stale)", t), "知识库“advanced-math”尚未就绪（待更新）");
  assert.equal(localizeUiText("HTTP 503", t), "请求失败（HTTP 503）");
  assert.equal(localizeUiText("Embedding batches: 2/10", t), "向量处理进度：2/10 批");
  assert.equal(localizeUiText("Processing failed: HTTP 503", t), "处理失败：请求失败（HTTP 503）");

  // Preserve protocol labels, user names, model IDs, commands and provider output.
  for (const text of ["API Key", "Base URL", "Client ID", "Emoji", "DeepTutor", "MinerU", "Docling", "qwen3-asr-flash", "pip install docling", "raw provider output"])
    assert.equal(localizeUiText(text, t), text);

  const description = "Built-in plain text extraction for PDF/Office/text files. No optional parser package, no model download, no layout structure.";
  assert.match(localizeUiText(description, t), /内置纯文本提取/);
  assert.match(localizeUiText("Docling models aren't downloaded. Enable “Allow automatic model download” in Settings → Document Parsing (or pre-fetch with `docling-tools models download`), or switch to text-only / markitdown.", t), /尚未下载 Docling 模型/);
  await i18n.changeLanguage("en");
  assert.equal(t("Subjects"), "Subjects");
  assert.equal(t("Text-only"), "Text-only");
  assert.equal(localizeUiText(description, t), description);
  assert.equal(knowledgeStatusLabel("ready", t), "Ready");
  assert.equal(t("https://example.com"), "https://example.com");
});
