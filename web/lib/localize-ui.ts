type UiTranslator = (key: string, options?: Record<string, unknown>) => string;

/** Translate application-owned messages; preserve IDs, filenames and raw output. */
export function localizeUiText(value: string | null | undefined, t: UiTranslator): string {
  if (!value) return "";
  const translated = t(value, { defaultValue: value });
  if (translated !== value) return translated;

  let match = /^HTTP (\d{3})$/.exec(value);
  if (match) return t("HTTP {{status}}", { status: match[1] });
  match = /^Extracting plain text from (.+)\.\.\.$/.exec(value);
  if (match) return t("Extracting plain text from {{name}}...", { name: match[1] });
  match = /^Knowledge base '(.+)' not found$/.exec(value);
  if (match) return t("Knowledge base {{name}} not found", { name: match[1] });
  match = /^KB '(.+)' is not ready \(status=(.+)\)$/.exec(value);
  if (match) return t("KB {{name}} is not ready ({{status}})", {
    name: match[1], status: knowledgeStatusLabel(match[2], t),
  });
  match = /^Docling server returned HTTP (\d{3})\.$/.exec(value);
  if (match) return t("Docling server returned HTTP {{status}}.", { status: match[1] });
  match = /^Docling server request failed: (.+)$/.exec(value);
  if (match) return t("Docling server request failed: {{detail}}", {
    detail: localizeUiText(match[1], t),
  });
  match = /^(Processing failed|Initialization failed|Re-index failed): (.+)$/.exec(value);
  if (match) return t(`${match[1]}: {{detail}}`, {
    detail: localizeUiText(match[2], t),
  });
  match = /^Processing (\d+) uploaded file\(s\)\.\.\.$/.exec(value);
  if (match) return t("Processing {{count}} uploaded file(s)...", { count: Number(match[1]) });
  match = /^Saved (\d+) files, preparing to process\.\.\.$/.exec(value);
  if (match) return t("Saved {{count}} files, preparing to process...", { count: Number(match[1]) });
  match = /^Re-indexing (\d+) document\(s\) with the active embedding model\.\.\.$/.exec(value);
  if (match) return t("Re-indexing {{count}} document(s) with the active embedding model...", { count: Number(match[1]) });
  match = /^Embedding batches: (\d+)\/(\d+)$/.exec(value);
  if (match) return t("Embedding batches: {{done}}/{{total}}", { done: match[1], total: match[2] });
  return value;
}

const SUBJECT_MATERIALS = new Set([
  "textbook", "ppt", "board", "lecture", "assignment", "past_exam", "other",
]);
const KNOWLEDGE_STATUSES = new Set([
  "ready", "rebuilding", "stale", "error", "initializing", "unknown", "queued",
  "indexing", "processing", "pending", "completed", "failed", "cancelled",
  "unavailable", "missing", "not_ready", "empty",
]);
const RETRIEVAL_MODES = new Set([
  "vector", "hybrid", "local", "global", "drift", "basic", "naive", "mix",
]);

export function subjectMaterialLabel(value: string, t: UiTranslator): string {
  return SUBJECT_MATERIALS.has(value) ? t(`subjectMaterial.${value}`) : value;
}

export function knowledgeStatusLabel(value: string | undefined, t: UiTranslator): string {
  return t(`knowledgeStatus.${value && KNOWLEDGE_STATUSES.has(value) ? value : "unknown"}`);
}

export function retrievalModeLabel(value: string, t: UiTranslator): string {
  return RETRIEVAL_MODES.has(value) ? t(`retrievalMode.${value}`) : value;
}

const RUNTIME_DESCRIPTIONS = new Set(["ask_user", "brainstorm", "chat", "code_execution", "cron", "deep_question", "deep_research", "deep_solve", "edit_file", "exec", "generate_report", "geogebra_analysis", "imagegen", "kb_files", "list_dir", "list_notebook", "load_tools", "mastery_assess", "mastery_build", "mastery_grade", "mastery_path", "mastery_quiz", "mastery_status", "math_animator", "paper_search", "rag", "read_file", "read_memory", "read_skill", "read_source", "reason", "videogen", "visualize", "web_fetch", "web_search", "write_file", "write_memory", "write_note"]);
const TOOL_PARAMETER_HINTS = new Set(["action", "code", "command", "content", "context", "kb_name", "language", "limit", "max_results", "mode", "new_text", "old_text", "path", "pattern", "query", "question", "requirements", "sort_by", "source_id", "stdin", "text", "timeout", "title", "topic", "url", "years_limit"]);

export function runtimeDescription(name: string, fallback: string, t: UiTranslator): string {
  return RUNTIME_DESCRIPTIONS.has(name) ? t(`runtimeDescription.${name}`) : localizeUiText(fallback, t);
}

export function toolParameterHint(name: string, fallback: string, t: UiTranslator): string {
  return TOOL_PARAMETER_HINTS.has(name) ? t(`toolParameter.${name}`) : localizeUiText(fallback, t);
}
