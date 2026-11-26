"use client";

import type {VisualReviewSelection} from "@/lib/subject-workbench";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, FileSearch, LoaderCircle, Search } from "lucide-react";
import { useTranslation } from "react-i18next";

import SubjectDialog from "@/components/subjects/SubjectDialog";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { useSubjectMemory } from "@/hooks/useSubjectUiState";
import type { CourseFilter } from "@/lib/subject-course";
import type { QueryFilters, QueryMode, QueryPage, QueryResultRow, SourceRef } from "@/lib/subject-learning";
import {
  MATERIAL_KINDS,
  MATERIAL_KIND_LABEL_KEYS,
  MaterialKind,
  MaterialView,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";

import DocumentRecognitionPanel from "@/components/subjects/materials/DocumentRecognitionPanel";
import MaterialTextPreview from "@/components/subjects/materials/MaterialTextPreview";

const ROLES = ["primary", "reference", "practice", "assessment", "lecture", "unspecified"] as const;
const ROLE_LABEL: Record<string, string> = {
  primary: "subjectSearch.rolePrimary",
  reference: "subjectSearch.roleReference",
  practice: "subjectSearch.rolePractice",
  assessment: "subjectSearch.roleAssessment",
  lecture: "subjectSearch.roleLecture",
  unspecified: "subjectSearch.roleUnspecified",
};

function materialLabel(material: MaterialView | undefined, id: string): string {
  return material?.presentation?.display_name || material?.filename || id;
}

function whereLabel(t: (key: string, values?: Record<string, unknown>) => string, ref: SourceRef): string {
  if (ref.locator.kind === "page") return t("subjectUi.anchorPage", {page: ref.locator.page});
  if (ref.locator.kind === "slide") return t("subjectUi.anchorSlide", {slide: ref.locator.slide});
  if (ref.locator.kind === "time_range") {
    return t("subjectUi.anchorSeconds", {seconds: Math.floor(ref.locator.start_ms / 1000)});
  }
  return ref.block_id;
}

function reasonKey(reason: string): {key: string; values?: Record<string, unknown>} {
  if (reason === "no_ready_kb") return {key: "subjectSearch.reasonNoReadyKb"};
  if (reason === "no_eligible_units" || reason === "no_matching_evidence" || reason === "no_results_after_revalidation") {
    return {key: "subjectSearch.reasonNoEvidence"};
  }
  if (reason === "filter_no_match") return {key: "subjectSearch.reasonFilterNoMatch"};
  if (reason === "vector_unavailable") return {key: "subjectSearch.reasonVectorUnavailable"};
  if (reason === "exact_ambiguous") return {key: "subjectSearch.reasonExactAmbiguous"};
  if (reason === "explicit_year_not_in_sources") return {key: "subjectSearch.reasonYear"};
  if (reason === "context_truncated") return {key: "subjectSearch.reasonExcerpt"};
  if (reason === "source_stale_filtered" || reason === "all_sources_stale") {
    return {key: "subjectSearch.reasonStale"};
  }
  if (reason === "personal_opinion_not_in_sources") return {key: "subjectSearch.reasonPersonal"};
  if (reason === "legal_outcome_requires_advice") return {key: "subjectSearch.reasonLegal"};
  if (reason === "unspecified_input") return {key: "subjectSearch.reasonUnspecified"};
  if (reason === "absolute_answer_not_supported") return {key: "subjectSearch.reasonAbsolute"};
  if (reason.startsWith("kb_unavailable:") || reason.startsWith("kb_degraded:") || reason.startsWith("kb_limit:")) {
    return {key: "subjectSearch.reasonKbDegraded"};
  }
  if (reason.startsWith("candidate_limit:")) return {key: "subjectSearch.reasonCandidateLimit"};
  return {key: "subjectSearch.reasonOther"};
}

export default function SubjectSearch({
  subjectId,
  client,
  materials,
  courseFilter = null,
}: {
  subjectId: string;
  client: SubjectWorkbenchClient;
  materials: MaterialView[];
  courseFilter?: CourseFilter | null;
}) {
  const {t} = useTranslation();
  const {requestLeave} = useSubjectUi();
  const [text, setText] = useSubjectMemory<string>("subject-search-query", "");
  const [kind, setKind] = useSubjectMemory<string>("subject-search-kind", "");
  const [role, setRole] = useSubjectMemory<string>("subject-search-role", "");
  const [mode, setMode] = useSubjectMemory<QueryMode>("subject-search-mode", "factual");
  const [riskMode, setRiskMode] = useSubjectMemory<boolean>("subject-search-risk", false);
  const [page, setPage] = useState<QueryPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [scopeNotice, setScopeNotice] = useState("");
  const [sourceMaterial, setSourceMaterial] = useState<MaterialView | null>(null);
  const [sourceCitation, setSourceCitation] = useState<SourceRef | undefined>();
  const [review, setReview] = useState<{material: MaterialView; selection?: VisualReviewSelection} | null>(null);
  const [sourceDirty, setSourceDirty] = useState(false);
  const ticket = useRef(0);
  const sourceTicket = useRef(0);
  const materialById = useMemo(
    () => new Map(materials.map(material => [material.material_id, material])),
    [materials],
  );

  useEffect(() => {
    ticket.current += 1;
    sourceTicket.current += 1;
    setPage(null);
    setLoading(false);
    setError("");
    setScopeNotice("");
    setReview(null);
    setSourceMaterial(null);
    setSourceDirty(false);
  }, [subjectId]);

  useEffect(() => () => { ticket.current += 1; sourceTicket.current += 1; }, []);

  const scopeIds = useMemo(() => courseFilter?.materialIds ?? [], [courseFilter]);
  const filters = useMemo<QueryFilters>(() => ({
    course_node_ids: courseFilter?.kind === "node" ? [courseFilter.key] : [],
    material_ids: scopeIds,
    kinds: kind ? [kind] : [],
    roles: role ? [role as QueryFilters["roles"][number]] : [],
    years: [],
    terms: [],
  }), [courseFilter, kind, role, scopeIds]);

  const runSearch = useCallback(async (cursor?: string | null) => {
    const query = text.trim();
    if (!query) {
      setError(t("subjectSearch.queryRequired"));
      return;
    }
    if (courseFilter && scopeIds.length === 0) {
      ++ticket.current;
      setLoading(false);
      setPage(null);
      setError(t("subjectSearch.reasonFilterNoMatch"));
      return;
    }
    const current = ++ticket.current;
    setLoading(true);
    setError("");
    setScopeNotice("");
    try {
      const response = await client.searchSubject({
        query,
        filters,
        mode,
        riskMode,
        limit: 10,
        cursor: cursor ?? null,
      });
      if (current !== ticket.current) return;
      setPage(previous => {
        if (!cursor || !previous) return response;
        return {
          ...response,
          query_result: {
            ...response.query_result,
            results: [...previous.query_result.results, ...response.query_result.results],
          },
        };
      });
    } catch (failure) {
      if (current !== ticket.current) return;
      setError(failure instanceof Error ? failure.message : t("subjectSearch.actionFailed"));
    } finally {
      if (current === ticket.current) setLoading(false);
    }
  }, [client, courseFilter, filters, mode, riskMode, scopeIds.length, t, text]);

  function changeScope() {
    ticket.current += 1;
    setLoading(false);
    setError("");
    setPage(null);
    setScopeNotice(t("subjectSearch.scopeChanged"));
  }

  // The course filter is owned by the parent and can change independently.
  const scopeKey = JSON.stringify(courseFilter ? [courseFilter.kind, courseFilter.key, scopeIds, courseFilter.bindings, courseFilter.bindingLocations] : null);
  const previousScope = useRef(scopeKey);
  useEffect(() => {
    if (previousScope.current !== scopeKey) {
      previousScope.current = scopeKey;
      ticket.current += 1;
      setLoading(false);
      setPage(null);
      setError("");
      setScopeNotice(t("subjectSearch.scopeChanged"));
    }
  }, [scopeKey, t]);

  async function openSource(citation: SourceRef) {
    const materialId = citation.material_id;
    const current = ++sourceTicket.current;
    setError("");
    try {
      const material = materialById.get(materialId) ?? await client.getMaterial(materialId);
      if (current !== sourceTicket.current) return;
      setSourceDirty(false);
      setSourceCitation(citation);
      setSourceMaterial(material);
    } catch (failure) {
      if (current !== sourceTicket.current) return;
      setError(failure instanceof Error ? failure.message : t("subjectSearch.sourceFailed"));
    }
  }

  async function closeSource() {
    if (sourceDirty && !(await requestLeave({kinds: ["material-text"], resourceId: sourceMaterial?.material_id ?? ""}))) return;
    sourceTicket.current += 1;
    setSourceDirty(false);
    setSourceMaterial(null);
  }

  const result = page?.query_result ?? null;
  const reasons = result?.degraded_reasons ?? [];
  const scopeCount = scopeIds.length;
  const filtersActive = Boolean(courseFilter || kind || role || riskMode);

  function resultKindLabel(row: QueryResultRow): string {
    if (row.entity_ref.kind === "question") return t("subjectSearch.wholeQuestion");
    if (row.completeness === "partial" || row.completeness === "incomplete" || row.completeness === "unknown") {
      return t("subjectSearch.excerpt");
    }
    return t("subjectSearch.passage");
  }

  return (
    <section className="rounded-xl border border-[var(--border)] bg-[var(--card)]" data-testid="subject-search">
      <div className="border-b border-[var(--border)] p-3 sm:p-4">
        <div className="flex items-start gap-2">
          <FileSearch size={18} className="mt-0.5 shrink-0 text-[var(--muted-foreground)]" aria-hidden />
          <div className="min-w-0 flex-1">
            <h2 className="text-sm font-semibold">{t("subjectSearch.title")}</h2>
            <p className="mt-0.5 text-xs text-[var(--muted-foreground)]">{t("subjectSearch.subtitle")}</p>
          </div>
          <button
            type="button"
            onClick={() => void runSearch(null)}
            disabled={loading || !text.trim()}
            className="inline-flex items-center gap-1.5 rounded-md bg-[var(--primary)] px-3 py-1.5 text-xs text-[var(--primary-foreground)] disabled:opacity-50"
            data-testid="subject-search-submit"
          >
            {loading ? <LoaderCircle size={14} className="animate-spin" aria-hidden /> : <Search size={14} aria-hidden />}
            {t("subjectSearch.search")}
          </button>
        </div>

        <div className="mt-2 flex flex-wrap items-center gap-2">
          <label className="relative min-w-0 flex-1 sm:max-w-xl">
            <span className="sr-only">{t("subjectSearch.placeholder")}</span>
            <Search size={14} className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--muted-foreground)]" aria-hidden />
            <input
              value={text}
              onChange={event => { setText(event.target.value); changeScope(); }}
              onKeyDown={event => { if (event.key === "Enter") void runSearch(null); }}
              placeholder={t("subjectSearch.placeholder")}
              className="w-full rounded-md border border-[var(--border)] bg-transparent py-1.5 pl-8 pr-2 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              data-testid="subject-search-input"
            />
          </label>
          <span className="rounded-full bg-[var(--muted)] px-2 py-1 text-[10px] text-[var(--muted-foreground)]" data-testid="subject-search-scope">
            {courseFilter ? t("subjectSearch.scopeCount", {count: scopeCount}) : t("subjectSearch.scopeAll")}
          </span>
        </div>

        <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px]" data-testid="subject-search-filters">
          <span>{t("subjectSearch.filters")}</span>
          <select
            value={kind}
            onChange={event => { setKind(event.target.value); changeScope(); }}
            aria-label={t("subjectSearch.kindFilter")}
            className="rounded-md border border-[var(--border)] bg-[var(--card)] px-2 py-1"
            data-testid="subject-search-kind"
          >
            <option value="">{t("subjectSearch.allKinds")}</option>
            {MATERIAL_KINDS.map(value => <option key={value} value={value}>{t(MATERIAL_KIND_LABEL_KEYS[value as MaterialKind])}</option>)}
          </select>
          <select
            value={role}
            onChange={event => { setRole(event.target.value); changeScope(); }}
            aria-label={t("subjectSearch.roleFilter")}
            className="rounded-md border border-[var(--border)] bg-[var(--card)] px-2 py-1"
            data-testid="subject-search-role"
          >
            <option value="">{t("subjectSearch.allRoles")}</option>
            {ROLES.map(value => <option key={value} value={value}>{t(ROLE_LABEL[value])}</option>)}
          </select>
          <select
            value={mode}
            onChange={event => { setMode(event.target.value as QueryMode); changeScope(); }}
            aria-label={t("subjectSearch.modeFilter")}
            className="rounded-md border border-[var(--border)] bg-[var(--card)] px-2 py-1"
            data-testid="subject-search-mode"
          >
            <option value="factual">{t("subjectSearch.modeFactual")}</option>
            <option value="exploratory">{t("subjectSearch.modeExploratory")}</option>
          </select>
          <label className="inline-flex items-center gap-1.5 rounded-md border border-[var(--border)] px-2 py-1">
            <input
              type="checkbox"
              checked={riskMode}
              onChange={event => { setRiskMode(event.target.checked); changeScope(); }}
              data-testid="subject-search-risk"
            />
            <span>{t("subjectSearch.riskMode")}</span>
          </label>
          {scopeNotice && <span className="text-amber-700 dark:text-amber-300">{scopeNotice}</span>}
        </div>
        {riskMode && (
          <div className="mt-2 rounded-md border border-amber-400/60 bg-amber-500/10 p-2 text-[11px] text-amber-900 dark:text-amber-200" data-testid="subject-search-risk-notice">
            {t("subjectSearch.riskNotice")}
          </div>
        )}
      </div>

      <div className="p-3 sm:p-4">
        {error && <div className="mb-2 rounded-md border border-red-300 bg-red-50 p-2 text-xs text-red-700 dark:bg-red-950/30 dark:text-red-200" role="alert" data-testid="subject-search-error">{error}</div>}
        {!page && !loading && (
          <div className="rounded-md border border-dashed border-[var(--border)] p-4 text-xs text-[var(--muted-foreground)]" data-testid="subject-search-idle">
            {t("subjectSearch.idle")}
          </div>
        )}
        {page && (
          <>
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-[var(--muted-foreground)]" data-testid="subject-search-summary">
              <span>{t("subjectSearch.total", {count: page.total})}</span>
              <span data-testid="subject-search-wire-calls">{result?.usage.wire_calls == null ? t("subjectSearch.wireCallsUnknown") : t("subjectSearch.wireCalls", {count: result.usage.wire_calls})}</span>
              {result?.coverage && result.coverage.numerator !== null && result.coverage.denominator !== null && (
                <span>{t("subjectSearch.coverage", {numerator: result.coverage.numerator, denominator: result.coverage.denominator})}</span>
              )}
              <span className="rounded-full bg-[var(--muted)] px-1.5 py-0.5">{t("subjectSearch.intent")}: {t("subjectSearch.intent_" + (result?.intent ?? "unknown"), {defaultValue: result?.intent ?? "unknown"})}</span>
              {filtersActive && <span>{t("subjectSearch.filteredScope")}</span>}
            </div>
            {reasons.length > 0 && (
              <ul className="mt-2 flex flex-wrap gap-1.5 text-[10px]" data-testid="subject-search-degraded">
                {reasons.map(reason => {
                  const mapped = reasonKey(reason);
                  return <li key={reason} className="rounded bg-[var(--muted)] px-1.5 py-0.5 text-[var(--muted-foreground)]" title={reason}>{t(mapped.key, mapped.values)}</li>;
                })}
              </ul>
            )}
            {result && result.results.length === 0 ? (
              <div className="mt-3 rounded-md border border-dashed border-[var(--border)] p-4 text-sm" data-testid="subject-search-empty">
                <div className="flex items-center gap-1.5 font-medium"><AlertTriangle size={15} aria-hidden />{t("subjectSearch.emptyTitle")}</div>
                <p className="mt-1 text-xs text-[var(--muted-foreground)]">{t("subjectSearch.emptyHint")}</p>
              </div>
            ) : (
              <div className="mt-3 space-y-2" data-testid="subject-search-results">
                {(result?.results ?? []).map((row, index) => {
                  const isExam = row.matched_by.includes("exam");
                  return (
                    <article key={`${row.result_id}-${index}`} className="rounded-lg border border-[var(--border)] bg-[var(--card)] p-2.5" data-testid="subject-search-result">
                      <div className="flex flex-wrap items-center gap-1.5 text-[10px] text-[var(--muted-foreground)]">
                        <span className="rounded bg-[var(--primary)]/10 px-1.5 py-0.5 font-medium text-[var(--foreground)]">{resultKindLabel(row)}</span>
                        <span>{t("subjectSearch.matchedBy")}: {row.matched_by.map(value => t("subjectSearch.matched_" + value, {defaultValue: value})).join(" · ")}</span>
                        <span className={`rounded px-1.5 py-0.5 ${row.quality.risk === "pass" ? "bg-emerald-500/10 text-emerald-700 dark:text-emerald-300" : "bg-amber-500/10 text-amber-800 dark:text-amber-200"}`}>
                          {t("subjectSearch.quality_" + row.quality.risk, {defaultValue: row.quality.risk})}
                        </span>
                        {isExam && <span className="rounded bg-blue-500/10 px-1.5 py-0.5 text-blue-700 dark:text-blue-200">{t("subjectSearch.examEvidence")}</span>}
                        {row.relation_basis && <span className="rounded bg-violet-500/10 px-1.5 py-0.5 text-violet-700 dark:text-violet-200">{t("subjectSearch.relationBasis", {predicate: row.relation_basis})}</span>}
                        <span>{t("subjectSearch.citationCount", {count: row.citations.length})}</span>
                      </div>
                      <div className="mt-1.5 space-y-1.5">
                        {row.content_parts.map((part, partIndex) => (
                          <div key={`${part.id}-${partIndex}`} className="min-w-0">
                            <SubjectTextRenderer content={part.text} variant="compact" />
                            {part.completeness !== "complete" && <span className="mt-1 inline-block rounded bg-amber-500/10 px-1.5 py-0.5 text-[10px] text-amber-800 dark:text-amber-200">{t("subjectSearch.partPartial")}</span>}
                          </div>
                        ))}
                      </div>
                      <div className="mt-2 flex flex-wrap items-center gap-1.5 border-t border-[var(--border)] pt-1.5 text-[10px]">
                        {row.citations.slice(0, 4).map((citation, citationIndex) => {
                          const material = materialById.get(citation.material_id);
                          return (
                            <button
                              key={`${citation.material_id}-${citation.block_id}-${citationIndex}`}
                              type="button"
                              onClick={() => void openSource(citation)}
                              className="inline-flex max-w-full items-center gap-1 rounded border border-[var(--border)] px-1.5 py-1 hover:bg-[var(--muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                              data-testid="subject-search-source"
                              title={`${citation.text_revision} · ${citation.block_id}`}
                            >
                              <span className="truncate">{materialLabel(material, citation.material_id)}</span>
                              <span className="opacity-60">· {whereLabel(t, citation)}</span>
                            </button>
                          );
                        })}
                        <span className="ml-auto max-w-full truncate font-mono opacity-50" title={row.source_revision}>{row.source_revision.slice(0, 36)}</span>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
            {page.next_cursor && (
              <button
                type="button"
                onClick={() => void runSearch(page.next_cursor)}
                disabled={loading}
                className="mt-3 rounded-md border border-[var(--border)] px-3 py-1.5 text-xs hover:bg-[var(--muted)] disabled:opacity-50"
                data-testid="subject-search-load-more"
              >
                {loading ? t("subjectSearch.loading") : t("subjectSearch.loadMore")}
              </button>
            )}
          </>
        )}
      </div>

      {review && (
        <SubjectDialog open width="wide" title={t("subjectWorkbench.documentTitle")}
          subtitle={review.material.presentation?.display_name || review.material.filename}
          onClose={async () => { if (await requestLeave({kinds: ["visual-edit"]})) setReview(null); }}
          testId="document-recognition-dialog" closeTestId="document-recognition-close">
          <DocumentRecognitionPanel client={client} material={review.material} initialVisualSelection={review.selection}
            onApplied={() => setPage(null)} />
        </SubjectDialog>
      )}
      {sourceMaterial && (
        <SubjectDialog
          open
          onClose={() => void closeSource()}
          bare
          width="wide"
          labelledBy="material-preview-title"
          testId="subject-search-source-dialog"
        >
          <MaterialTextPreview
            key={sourceMaterial.material_id + "/" + sourceCitation?.block_id}
            client={client}
            mode="material"
            material={sourceMaterial}
            citation={sourceCitation}
            onOpenRecognition={async (material, selection) => {
              if (sourceDirty && !(await requestLeave({kinds: ["material-text"], resourceId: material.material_id}))) return;
              sourceTicket.current += 1;
              setSourceDirty(false);
              setSourceMaterial(null);
              setReview({material, selection});
            }}
            onDirtyChange={setSourceDirty}
            onClose={() => void closeSource()}
          />
        </SubjectDialog>
      )}
    </section>
  );
}
