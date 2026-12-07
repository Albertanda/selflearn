"use client";

import type {ExamAttribution, ExamRowAction, VisualReviewSelection} from "@/lib/subject-workbench";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import ExamRowReview from "./ExamRowReview";
import TeachingFigureReview from "./TeachingFigureReview";
import TextbookConfirmation from "./TextbookConfirmation";
import RecoveredReadings from "./RecoveredReadings";
import CoursewareDraftReview from "./CoursewareDraftReview";
import MaterialTextEditor from "./MaterialTextEditor";
import {MaterialQualityReview} from "./DocumentQualityReview";
import {budgetPayload, type BudgetDraft} from "@/components/subjects/learning/BudgetEditor";
import DocumentBudgetEditor from "./DocumentBudgetEditor";
import { SubjectActionError } from "@/lib/subject-results";
import type {DocumentFusionProvenance} from "@/lib/subject-document-pairs";
import {
  DocumentPageUnit,
  DocumentPreview,
  ItemDocumentPreview,
  ItemPreviewSection,
  ItemTextPreview,
  JobView,
  MaterialItemView,
  MaterialTextPreview as MaterialTextPreviewData,
  MaterialView,
  PreviewBlock,
  type SourceRef,
  SUBJECT_MATERIAL_CHANGED_EVENT,
  SUBJECT_META_CHANGED_EVENT,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";

type Props = {
  client: SubjectWorkbenchClient;
  mode: "material" | "item" | "chunks";
  material?: MaterialView;
  initialPage?: number;
  citation?: Pick<SourceRef, "block_id" | "text_revision" | "material_revision"> & Partial<Pick<SourceRef, "locator">>;
  item?: MaterialItemView;
  onClose: () => void;
  onDirtyChange?: (dirty: boolean) => void;
  onOpenSource?: (materialId: string, page: number) => void;
  onOpenRecognition?: (material: MaterialView, selection?: VisualReviewSelection) => void;
};

type ChunkRow = {
  chunk_id: string;
  text: string;
  file_name: string | null;
  page: number | null;
  position: number | null;
};

const examPendingLabels: Record<string, readonly [string, string]> = {
  reading_conflict: ["读法冲突", "Conflicting readings"],
  term_conflict: ["术语冲突", "Conflicting terms"],
  printed_draft_incomplete: ["印刷内容待核对", "Printed text needs review"],
  handwriting_unadopted: ["手写行待核对", "Handwritten row needs review"],
  row_unadopted: ["此行尚未核对", "Row needs review"],
  layout_reading_unadopted: ["布局块读法待核对", "Layout reading needs review"],
};

function mergeSections(current: ItemPreviewSection[], incoming: ItemPreviewSection[]): ItemPreviewSection[] {
  const next = current.map(section => ({...section, blocks: [...section.blocks]}));
  for (const section of incoming) {
    const last = next[next.length - 1];
    if (last?.material_id === section.material_id) {
      last.blocks.push(...section.blocks);
    } else {
      next.push({...section, blocks: [...section.blocks]});
    }
  }
  return next;
}

function displayUnitText(unit: DocumentPageUnit): string {
  if (unit.review_blocks.length) return unit.text;
  const blocks = unit.current_blocks.length ? unit.current_blocks : unit.parse_blocks;
  if (!blocks.some(block => block.kind === "formula")) return unit.text;
  return blocks.map(block => block.kind === "formula" && !/^\s*(?:\$|\\\[|\\\()/.test(block.text)
    ? "$$\n" + block.text + "\n$$" : block.text).join("\n\n");
}

export default function MaterialTextPreview({client, mode, material, item, citation, initialPage, onClose, onDirtyChange, onOpenRecognition, onOpenSource}: Props) {
  const {t, i18n} = useTranslation();
  const { requestLeave } = useSubjectUi();
  const originLabel = (value: string) => t("subjectWorkbench.previewOrigin_" + value,
    {defaultValue: t("subjectWorkbench.previewOrigin_parser")});
  const qualityLabel = (value: string) => t("subjectWorkbench.previewQuality_" + value,
    {defaultValue: t("subjectWorkbench.previewQuality_needs_review")});
  const reasonLabel = (value: string) => t("subjectWorkbench.previewReason_" + value,
    {defaultValue: t("subjectWorkbench.previewQualityNeedsReview")});
  const [loading, setLoading] = useState(false);
  const requestGeneration = useRef(0);
  const [error, setError] = useState("");
  const [focus, setFocus] = useState(citation);
  const [conflict, setConflict] = useState(false);
  const [materialData, setMaterialData] = useState<MaterialTextPreviewData | null>(null);
  const [fusionProvenance, setFusionProvenance] = useState<DocumentFusionProvenance | null>(null);
  const [itemData, setItemData] = useState<ItemTextPreview | null>(null);
  const [chunks, setChunks] = useState<ChunkRow[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [reviewPages, setReviewPages] = useState<number[]>([]);
  const [manualPage, setManualPage] = useState("");
  const [manualPageError, setManualPageError] = useState("");
  const [documentPreview, setDocumentPreview] = useState<DocumentPreview | ItemDocumentPreview | null>(null);
  const documentGeneration = useRef(0);
  const [documentPageLoading, setDocumentPageLoading] = useState(false);
  const [pageEditUnit, setPageEditUnit] = useState<DocumentPageUnit | null>(null);
  const [pageEditText, setPageEditText] = useState("");
  const [pageEditCandidate, setPageEditCandidate] = useState<DocumentPageUnit["candidate"] | null>(null);
  const [pageConflict, setPageConflict] = useState(false);
  const [candidateUnit, setCandidateUnit] = useState<DocumentPageUnit | null>(null);
  const [candidateDetail, setCandidateDetail] = useState<DocumentPageUnit["candidate"] | null>(null);
  const [candidateLoading, setCandidateLoading] = useState(false);
  const [originalUnit, setOriginalUnit] = useState<string | null>(null);
  const [pageMessage, setPageMessage] = useState("");
  const [errorAction, setErrorAction] = useState<"visual" | "first" | null>(null);
  const [pageJob, setPageJob] = useState<JobView | null>(null);
  const [reprocessForce, setReprocessForce] = useState(false);
  const [budgetDraft, setBudgetDraft] = useState<BudgetDraft | null>(null);
  const [editorMaterial, setEditorMaterial] = useState<MaterialTextPreviewData | null>(null);
  const [editorItem, setEditorItem] = useState<ItemTextPreview | null>(null);
  const [editorOpen, setEditorOpen] = useState(false);
  const [editorDirty, setEditorDirty] = useState(false);
  const updateDirty = useCallback((dirty: boolean) => {
    setEditorDirty(dirty);
    onDirtyChange?.(dirty);
  }, [onDirtyChange]);
  const [rebuildNotice, setRebuildNotice] = useState("");

  const subjectId = client.subjectId;
  const materialId = material?.material_id ?? "";
  const itemId = item?.item_id ?? "";
  const isCourseware = Boolean(mode === "material" && material && !focus &&
    (/\.pptx?$/i.test(material.filename) || (material.kind === "ppt" && /\.pdf$/i.test(material.filename))));
  const [view, setView] = useState<"draft" | "original">(initialPage ? "original" : "draft");
  const showDraft = isCourseware && view === "draft";
  const fellBack = useRef(false);
  const unavailableDraft = useCallback(()=>{
    if(!fellBack.current){fellBack.current=true;setView("original");}
  },[]);
  const [figureEpoch, setFigureEpoch] = useState(0);
  const [figureDirty, setFigureDirty] = useState(false);
  const [draftDirty, setDraftDirty] = useState(false);
  const scrollArea = useRef<HTMLDivElement>(null);
  const scrollPositions = useRef({draft: 0, original: 0});
  const [draftLocation, setDraftLocation] = useState({offset:0,filtered:false});
  const restorePosition = useRef<number|null>(null);
  const restoreScroll = useCallback(()=>{
    if (scrollArea.current && restorePosition.current !== null) {
      scrollArea.current.scrollTop = restorePosition.current;
      restorePosition.current = null;
    }
  },[]);
  useEffect(()=>{
    if(!showDraft && documentPreview) restoreScroll();
  },[showDraft,documentPreview,restoreScroll]);
  async function switchView(next: typeof view) {
    if (view === next) return;
    if ((figureDirty || draftDirty || editorDirty || Boolean(pageEditUnit && pageEditText !== pageEditUnit.text))
        && !(await requestLeave({kinds:["material-text"], resourceId: materialId}))) return;
    if (scrollArea.current) scrollPositions.current[view] = scrollArea.current.scrollTop;
    restorePosition.current = scrollPositions.current[next];
    setDraftDirty(false);
    setEditorOpen(false);
    setEditorDirty(false);
    setPageEditUnit(null);
    setView(next);
  }

  const load = useCallback(async (reset: boolean, cursor?: string | null, pageJobOverride?: JobView | null, preservePageSelection = false) => {
    const ticket = ++requestGeneration.current;
    setLoading(true);
    if (reset) {
      setError("");
      setConflict(false);
      setMaterialData(null);
      setItemData(null);
      setChunks([]);
      if (!preservePageSelection) setReviewPages([]);
      setNextCursor(null);
      setPageJob(pageJobOverride ?? null);
    }
    try {
      if (mode === "material") {
        const page = await client.getMaterialTextPreview(materialId, cursor, 30, reset ? focus : undefined);
        if (ticket !== requestGeneration.current) return;
        setMaterialData(previous => {
          if (reset || !previous) return page;
          return {...page, blocks: [...previous.blocks, ...page.blocks]};
        });
        if (reset && !preservePageSelection) {
          setReviewPages(page.quality_pages
            .filter(row => ["needs_review", "unreadable", "warning"].includes(row.status))
            .map(row => row.page));
        }
        setNextCursor(page.next_cursor);
        if (reset && !pageJobOverride && page.filename.toLowerCase().endsWith(".pdf")) {
          let cursor: string | null | undefined;
          do {
            const jobs = await client.listJobs("page_reprocess", {cursor});
            if (ticket !== requestGeneration.current) return;
            const prior = jobs.items.find(job => job.source_set.some(source => source.material_id === materialId));
            if (prior) { setPageJob(prior); break; }
            cursor = jobs.next_cursor;
          } while (cursor);
        }
      } else if (mode === "item") {
        const page = await client.getItemTextPreview(itemId, cursor, 100);
        if (ticket !== requestGeneration.current) return;
        setItemData(previous => {
          if (reset || !previous) return page;
          return {...page, sections: mergeSections(previous.sections, page.sections)};
        });
        setNextCursor(page.next_cursor);
      } else {
        const page = await client.getChunks(materialId, cursor);
        if (ticket !== requestGeneration.current) return;
        setChunks(previous => reset ? page.items : [...previous, ...page.items]);
        setNextCursor(page.next_cursor);
      }
    } catch (failure) {
      if (ticket !== requestGeneration.current) return;
      if (failure instanceof SubjectActionError && failure.status === 409) {
        setConflict(true);
        setError(t("subjectWorkbench.previewRevisionConflict"));
      } else {
        setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
      }
    } finally {
      if (ticket === requestGeneration.current) setLoading(false);
    }
  }, [client, focus, itemId, materialId, mode, t, showDraft]);

  useEffect(() => {
    if (showDraft || mode !== "material" || !materialId) { setFusionProvenance(null); return; }
    const controller = new AbortController();
    void client.getMaterialFusionProvenance(materialId, controller.signal).then(value => {
      if (!controller.signal.aborted) setFusionProvenance(value);
    });
    return () => controller.abort();
  }, [client, materialId, mode, showDraft]);

  useEffect(() => {
    if (showDraft || (mode === "material" ? !materialId : mode === "item" ? !itemId : !materialId)) return;
    void load(true, null);
    return () => { requestGeneration.current += 1; };
  }, [itemId, load, materialId, mode, subjectId, showDraft]);

  useEffect(() => {
    const generation = ++documentGeneration.current;
    setDocumentPreview(null);
    setCandidateUnit(null); setCandidateDetail(null); setCandidateLoading(false);
    setPageEditCandidate(null); setPageConflict(false);
    setPageEditUnit(null);
    setPageEditText("");
    const lowerFilename = (material?.filename ?? "").toLowerCase();
    if (showDraft || focus || mode === "chunks" || /\.(?:md|markdown|txt|csv|json)$/.test(lowerFilename)) return;
    setDocumentPageLoading(true);
    const pending = mode === "item"
      ? client.getItemDocumentPreview(itemId, null, 30)
      : client.getDocumentPreview(materialId, null, 30, undefined, initialPage);
    void pending.then(result => {
      if (generation === documentGeneration.current && result.total_units > 0) setDocumentPreview(result);
    }).catch(failure => {
      if (generation === documentGeneration.current) setPageMessage(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    }).finally(() => {
      if (generation === documentGeneration.current) setDocumentPageLoading(false);
    });
    return () => { documentGeneration.current += 1; };
  }, [client, focus, initialPage, itemId, material?.filename, materialId, mode, t, showDraft]);

  useEffect(() => {
    onDirtyChange?.(figureDirty || draftDirty || editorDirty || Boolean(pageEditUnit && pageEditText !== pageEditUnit.text));
  }, [figureDirty, draftDirty, editorDirty, onDirtyChange, pageEditText, pageEditUnit]);

  const pageProblem = useMemo(
    () => (materialData?.quality_pages ?? []).filter(row => ["needs_review", "unreadable", "warning"].includes(row.status)),
    [materialData],
  );

  async function rebuildRetrieval() {
    const targetId = material?.material_id ?? itemData?.sections[0]?.material_id;
    if (!targetId) return;
    setLoading(true);
    setError("");
    setRebuildNotice("");
    try {
      const current = await client.getMaterial(targetId);
      if (!current.kb_name) return;
      const catalog = await client.listMaterials({limit: 1});
      const result = await client.createIndexJob(current.kb_name, catalog.revision, "rebuild");
      setRebuildNotice(result.noop
        ? t("subjectWorkbench.previewRebuildNoop")
        : t("subjectWorkbench.previewRebuildQueued"));
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      setLoading(false);
    }
  }

  async function openEditor() {
    if (editorOpen) return;
    setLoading(true);
    setError("");
    setErrorAction(null);
    try {
      if (mode === "material") {
        let cursor: string | null = null;
        let first: MaterialTextPreviewData | null = null;
        const blocks: PreviewBlock[] = [];
        for (let pageIndex = 0; pageIndex < 2000; pageIndex += 1) {
          const page = await client.getMaterialTextPreview(materialId, cursor, 100);
          if (first && page.effective_text_signature !== first.effective_text_signature) {
            throw new SubjectActionError(t("subjectWorkbench.previewRevisionConflict"), "protocol");
          }
          first = first ?? page;
          blocks.push(...page.blocks);
          cursor = page.next_cursor;
          if (!cursor) break;
        }
        if (!first || cursor) throw new Error(t("subjectWorkbench.textEditorTooLarge"));
        setEditorMaterial({...first, blocks, next_cursor: null});
        setEditorItem(null);
      } else if (mode === "item") {
        let cursor: string | null = null;
        let first: ItemTextPreview | null = null;
        const merged = new Map<string, ItemPreviewSection>();
        for (let pageIndex = 0; pageIndex < 2000; pageIndex += 1) {
          const page = await client.getItemTextPreview(itemId, cursor, 100);
          if (first && page.preview_revision !== first.preview_revision) {
            throw new SubjectActionError(t("subjectWorkbench.previewRevisionConflict"), "protocol");
          }
          first = first ?? page;
          for (const section of page.sections) {
            const existing = merged.get(section.material_id);
            merged.set(section.material_id, existing
              ? {...section, blocks: [...existing.blocks, ...section.blocks]}
              : {...section, blocks: [...section.blocks]});
          }
          cursor = page.next_cursor;
          if (!cursor) break;
        }
        if (!first || cursor) throw new Error(t("subjectWorkbench.textEditorTooLarge"));
        setEditorItem({...first, sections: first.members
          .map(member => merged.get(member.material_id))
          .filter((section): section is ItemPreviewSection => Boolean(section)), next_cursor: null});
        setEditorMaterial(null);
      }
      updateDirty(false);
      setEditorOpen(true);
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      setLoading(false);
    }
  }

  async function closeEditor() {
    const resourceId = mode === "item" ? itemId : materialId;
    if (editorDirty && !(await requestLeave({ kinds: ["material-text"], resourceId }))) return;
    setEditorOpen(false);
    updateDirty(false);
  }

  function finishEdit() {
    setEditorOpen(false);
    updateDirty(false);
    setEditorMaterial(null);
    setEditorItem(null);
    if (typeof window !== "undefined") {
      window.dispatchEvent(new Event(SUBJECT_META_CHANGED_EVENT));
      const changedMaterialId = material?.material_id ?? editorMaterial?.material_id;
      if (changedMaterialId) {
        window.dispatchEvent(new CustomEvent(SUBJECT_MATERIAL_CHANGED_EVENT, {
          detail: {materialId: changedMaterialId},
        }));
      }
    }
    if (focus) setFocus(undefined);
    else { void load(true, null); void loadDocumentPreview(true); }
  }

  async function loadDocumentPreview(reset = false, target?: DocumentPageUnit, retainCount = 0) {
    if (mode === "chunks") return false;
    const generation = ++documentGeneration.current;
    setDocumentPageLoading(true);
    try {
      const cursor = reset ? null : documentPreview?.next_cursor ?? null;
      const citedPage = reset && !conflict && materialData && focus?.locator?.kind === "page"
        && materialData.text_revision === focus.text_revision ? focus.locator.page : undefined;
      let result = mode === "item"
        ? await client.getItemDocumentPreview(itemId, cursor, 30)
        : await client.getDocumentPreview(materialId, cursor, 30, undefined, target?.page ?? citedPage);
      while (result.next_cursor && ((target && !result.units.some(u => u.unit_id === target.unit_id)) || result.units.length < retainCount)) {
        const more = mode === "item" ? await client.getItemDocumentPreview(itemId, result.next_cursor, 30)
          : await client.getDocumentPreview(materialId, result.next_cursor, 30);
        result = {...more, units: [...result.units, ...more.units]};
      }
      if (generation !== documentGeneration.current) return false;
      setDocumentPreview(previous => reset || !previous ? result : {
        ...result, units: [...previous.units, ...result.units],
      });
      return true;
    } catch (failure) {
      if (generation === documentGeneration.current) setPageMessage(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
      return false;
    } finally {
      if (generation === documentGeneration.current) setDocumentPageLoading(false);
    }
  }

  // Publication/candidate changes do not change the material's file revision.
  // Poll the server's content version, never re-run parsing from a GET. Preserve
  // the loaded page window and leave draft/candidate decisions in the user's hands.
  const livePreview = useRef({documentPreview, editorOpen, pageEditUnit, candidateUnit, candidateLoading, documentPageLoading, loading});
  livePreview.current = {documentPreview, editorOpen, pageEditUnit, candidateUnit, candidateLoading, documentPageLoading, loading};
  const refreshPreview = useRef(loadDocumentPreview);
  refreshPreview.current = loadDocumentPreview;
  const refreshText = useRef(load);
  refreshText.current = load;
  useEffect(() => {
    if (showDraft || focus || mode === "chunks") return; // Historical citations stay pinned.
    let disposed = false;
    let pending = false;
    async function check() {
      if (disposed || pending || document.hidden || livePreview.current.documentPageLoading || livePreview.current.loading || livePreview.current.candidateLoading) return;
      pending = true;
      const generation = documentGeneration.current;
      try {
        const current = livePreview.current.documentPreview;
        const next = mode === "item"
          ? await client.getItemDocumentPreview(itemId, null, 1)
          : await client.getDocumentPreview(materialId, null, 1);
        if (disposed || generation !== documentGeneration.current) return;
        if (current?.preview_version && current.preview_version === next.preview_version) return;
        const state = livePreview.current;
        if (state.editorOpen || state.pageEditUnit || state.candidateUnit || state.candidateLoading) {
          setPageMessage(t("subjectWorkbench.previewNewVersionPending"));
          return;
        }
        const first = current?.units[0];
        // Keep explicit page jumps when refreshing a material; group cursors
        // start at the beginning so members retain their authoritative order.
        await refreshPreview.current(true, mode === "material" ? first : undefined, current?.units.length ?? 0);
        if (!disposed) await refreshText.current(true, null, undefined, true);
      } catch (failure) {
        if (!disposed && generation === documentGeneration.current) {
          setPageMessage(t("subjectWorkbench.previewRefreshFailed"));
        }
      } finally { pending = false; }
    }
    const timer = window.setInterval(() => { void check(); }, 3000);
    const onChanged = () => { void check(); };
    window.addEventListener(SUBJECT_MATERIAL_CHANGED_EVENT, onChanged);
    window.addEventListener("focus", onChanged);
    return () => {
      disposed = true;
      window.clearInterval(timer);
      window.removeEventListener(SUBJECT_MATERIAL_CHANGED_EVENT, onChanged);
      window.removeEventListener("focus", onChanged);
    };
  }, [client, focus, itemId, materialId, mode, t, showDraft]);

  async function markForRepair(unit: DocumentPageUnit) {
    if (!documentPreview) return;
    const identity = "members" in documentPreview ? documentPreview.members.find(member => member.material_id === unit.member_material_id) : documentPreview;
    if (!identity) return;
    setDocumentPageLoading(true);
    try {
      await client.markDocumentPage({materialId: identity.material_id, expectedMaterialRevision: identity.material_revision,
        expectedSourceSha256: identity.source_sha256, expectedParseRevision: identity.parse_revision,
        expectedParseIdentity: identity.parse_identity, expectedEffectiveTextSignature: identity.effective_text_signature,
        locator: unit.page !== null ? {page: unit.page} : {slide: unit.slide ?? undefined}, action: unit.repair_marked ? "unmark" : "mark"});
      await loadDocumentPreview(true);
      setPageMessage(t("subjectWorkbench.batchMarkSaved"));
    } catch (failure) { setPageMessage(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed")); }
    finally { setDocumentPageLoading(false); }
  }

  async function reviewPage(unit: DocumentPageUnit, action: "confirm" | "edit_and_confirm" | "exclude" | "adopt_region" | ExamRowAction, region?: string, examText?: string, examAttribution?: ExamAttribution, acceptPartial = false, replaceRowId?: string) {
    if (!documentPreview) return;
    const identity = "members" in documentPreview
      ? documentPreview.members.find(member => member.material_id === unit.member_material_id)
      : documentPreview;
    if (!identity) return;
    setDocumentPageLoading(true);
    setPageMessage("");
    try {
      const pageBlocks = action === "edit_and_confirm"
        ? [{id: unit.review_blocks[0]?.id || unit.current_blocks[0]?.id || unit.parse_blocks[0]?.id || `page-${unit.page}`, text: pageEditText}]
        : undefined;
      const result = await client.reviewDocumentPage(identity.material_id, {
        expectedMaterialRevision: identity.material_revision,
        expectedSourceSha256: identity.source_sha256,
        expectedParseRevision: identity.parse_revision,
        expectedEffectiveTextSignature: identity.effective_text_signature,
        locator: unit.page !== null ? {page: unit.page} : {slide: unit.slide ?? undefined},
        action,
        ...(pageBlocks ? {blocks: pageBlocks} : {}),
        ...(examText !== undefined ? {examText} : {}),
        ...(examAttribution ? {examAttribution} : {}),
        ...(acceptPartial ? {acceptPartial: true} : {}),
        ...(replaceRowId ? {replaceRowId} : {}),
        ...(region ? {candidateId: region, expectedPageReviewRevision: unit.review_revision} : {}),
        ...(action === "edit_and_confirm" && pageEditCandidate ? {candidateId: pageEditCandidate.candidate_id,
          expectedPageReviewRevision: pageEditCandidate.expected_page_review_revision} : {}),
      });
      setPageMessage(t("subjectWorkbench.pageReviewSaved", {status: result.status}));
      setPageEditUnit(null);
      setPageEditText("");
      setPageEditCandidate(null);
      setCandidateDetail(null); setCandidateUnit(null); setPageConflict(false);
      await loadDocumentPreview(true, unit);
      await load(true, null);
    } catch (failure) {
      if (failure instanceof SubjectActionError && failure.status === 409 && pageEditCandidate) setPageConflict(true);
      setPageMessage(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      setDocumentPageLoading(false);
    }
  }

  function pageIdentity(unit: DocumentPageUnit) {
    if (!documentPreview) return null;
    return "members" in documentPreview
      ? documentPreview.members.find(member => member.material_id === unit.member_material_id) ?? null
      : documentPreview;
  }

  async function openCandidate(unit: DocumentPageUnit, refreshDraft = false) {
    let generation = documentGeneration.current;
    const identity = pageIdentity(unit);
    if (!identity || unit.page === null) return;
    if (!refreshDraft && candidateUnit?.unit_id === unit.unit_id) { setCandidateUnit(null); setCandidateDetail(null); return; }
    setCandidateLoading(true); setPageMessage("");
    try {
      const detail = await client.getDocumentPreview(identity.material_id, null, 1, undefined, unit.page, true);
      if (generation !== documentGeneration.current) return;
      const row = detail.units[0];
      if (!row?.candidate) throw new Error(t("subjectWorkbench.pageCandidateUnavailable"));
      if (refreshDraft) {
        const refresh = loadDocumentPreview(true, unit);
        // This refresh owns the increment. Only a subsequent request makes it
        // stale; a failed refresh must not clear the conflict protection.
        generation = documentGeneration.current;
        const refreshed = await refresh;
        if (!refreshed || generation !== documentGeneration.current) return;
        setPageEditCandidate(row.candidate); setPageConflict(false);
      }
      setCandidateUnit(row); setCandidateDetail(row.candidate);
    } catch (failure) {
      setPageMessage(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally { if (generation === documentGeneration.current) setCandidateLoading(false); }
  }

  async function adoptCandidate(unit: DocumentPageUnit, candidateId = candidateDetail?.candidate_id,
    expectedReview = candidateDetail?.expected_page_review_revision, revoke = false) {
    const identity = pageIdentity(unit);
    if (!identity || !candidateId || expectedReview == null) return;
    setDocumentPageLoading(true); setPageMessage("");
    try {
      const result = await client.reviewDocumentPage(identity.material_id, {
        expectedMaterialRevision: identity.material_revision,
        expectedSourceSha256: identity.source_sha256,
        expectedParseRevision: identity.parse_revision,
        expectedEffectiveTextSignature: identity.effective_text_signature,
        locator: unit.page !== null ? {page: unit.page} : {slide: unit.slide ?? undefined},
        action: revoke ? "revoke_candidate" : "adopt_candidate", candidateId,
        expectedPageReviewRevision: expectedReview,
      });
      setPageMessage(revoke ? (i18n.language.startsWith("zh") ? "已恢复采用前的页正文" : "Previous page text restored")
        : t("subjectWorkbench.pageCandidateAdopted", {id: result.selected_candidate_id || candidateId}));
      setCandidateUnit(null); setCandidateDetail(null);
      await loadDocumentPreview(true, unit);
      await load(true, null);
    } catch (failure) {
      setPageMessage(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally { setDocumentPageLoading(false); }
  }

  function formulaPreviewFor(unit: DocumentPageUnit, object: NonNullable<DocumentPageUnit["formula_objects"]>["objects"][number]) {
    const identity = pageIdentity(unit);
    if (!identity || !object.preview_ref) return null;
    return client.formulaPreviewUrl(identity.material_id, object.occurrence_id, identity.parse_revision);
  }

  function originalFor(unit: DocumentPageUnit) {
    if (!documentPreview) return null;
    const identity = "members" in documentPreview
      ? documentPreview.members.find(member => member.material_id === unit.member_material_id)
      : documentPreview;
    if (!identity) return null;
    const isPdf = identity.filename.toLowerCase().endsWith(".pdf");
    const isImage = /\.(png|jpe?g|gif|webp|bmp)$/i.test(identity.filename);
    if (!isPdf && !isImage) return null;
    return {isPdf, url: client.fileUrl(identity.material_id) + "?expected_source_sha256=" + encodeURIComponent(identity.source_sha256) + (isPdf ? "#page=" + unit.page : "")};
  }

  async function submitPageOcr(mode: "selected" | "all_problems" | "failed") {
    if (!material) return;
    if (mode === "selected" && reviewPages.length === 0) return;
    if (materialData?.current_parse_revision && onOpenRecognition) {
      onOpenRecognition(material, {mode, pages: reviewPages});
      return;
    }
    if (mode === "failed" && !pageJob?.job_id) return;
    setLoading(true);
    setError("");
    try {
      const result = await client.reprocessPages(material.material_id, reviewPages, material.revision, {
        selection: mode === "selected"
          ? {mode: "selected", targets: reviewPages.map(page => ({page}))}
          : mode === "failed" ? {mode, prior_job_id: pageJob!.job_id} : {mode},
        force: reprocessForce,
        ...(budgetDraft ? {budget: budgetPayload(budgetDraft)} : {}),
      });
      setPageJob(result.job);
    } catch (failure) {
      const message = failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed");
      setError(t("subjectWorkbench.documentBudgetErrorPrefix", {file: material.filename, message}));
      if (failure instanceof SubjectActionError && failure.code === "workbench_doc_migration_required") {
        if (onOpenRecognition) {
          onOpenRecognition(material, {mode, pages: reviewPages});
        } else {
          setErrorAction("visual");
        }
      } else if (failure instanceof SubjectActionError && failure.code === "workbench_source_missing") {
        setErrorAction("first");
      } else {
        setErrorAction(null);
      }
    } finally {
      setLoading(false);
    }
  }

  function addManualPage() {
    const value = Number(manualPage.trim());
    if (!Number.isInteger(value) || value < 1) {
      setManualPageError(t("subjectWorkbench.documentBudgetManualInvalid"));
      return;
    }
    setReviewPages(previous => previous.includes(value) ? previous : [...previous, value]);
    setManualPage("");
    setManualPageError("");
  }

  async function refreshPageJob() {
    if (!pageJob) return;
    setLoading(true);
    try {
      const result = await client.getJob(pageJob.job_id);
      setPageJob(result.job);
      if (!["queued", "running"].includes(result.job.status) && material) {
        await load(true, null, result.job, true);
        await loadDocumentPreview(true);
      }
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : t("subjectWorkbench.actionFailed"));
    } finally {
      setLoading(false);
    }
  }

  function renderBlock(block: PreviewBlock, key: string) {
    const where = block.page
      ? t("subjectWorkbench.page", {page: block.page})
      : block.slide
        ? t("subjectWorkbench.slide", {slide: block.slide})
        : "";
    return (
      <div key={key} className="rounded border border-[var(--border)] bg-[var(--card)] p-2 data-[cited=true]:border-[var(--primary)]" data-testid="preview-block" data-block-id={block.id} data-cited={focus?.block_id === block.id || undefined}>
        <div className="mb-1 flex flex-wrap items-center gap-1 text-[10px] opacity-50">
          {where && <span>{where}</span>}
          {block.mapping === "user_edited_unlocated" && (
            <span className="rounded bg-blue-100 px-1 py-0.5 text-blue-900 opacity-100" data-testid="preview-block-mapping">
              {t("subjectWorkbench.previewBlockUserEdited")}
            </span>
          )}
        </div>
        <div className="min-w-0 overflow-x-auto">
          <SubjectTextRenderer content={block.text} variant="compact" />
        </div>
        {block.quality_status && !["complete", "user_edited"].includes(block.quality_status) && (
          <div className="mt-1 text-[10px] text-amber-700" data-testid="preview-block-quality">
            {t("subjectWorkbench.previewQualityNeedsReview")}
            {block.quality_reason ? " · " + reasonLabel(block.quality_reason) : ""}
          </div>
        )}
      </div>
    );
  }

  const title = mode === "item"
    ? item?.title ?? t("subjectWorkbench.previewProject")
    : material?.presentation?.display_name || material?.filename || t("subjectWorkbench.preview");
  const totalBlocks = itemData?.total_blocks ?? materialData?.total_blocks ?? 0;
  const totalChars = itemData?.total_chars ?? materialData?.total_chars ?? 0;
  const isPdf = mode === "material" && Boolean(material?.filename.toLowerCase().endsWith(".pdf"));
  const pageTargetCount = reviewPages.length || null;
  const hasPageDraft = mode === "material" && documentPreview?.units.some(unit => unit.recovered_readings);
  const pendingFormulaConfirmation = mode === "material" && Boolean(materialData?.textbook_confirmation?.formula_reviews?.length);
  const zh = i18n.language.startsWith("zh");

  return (
    <section className="flex min-h-0 w-full flex-1 flex-col" data-testid="material-preview">
      <div className="flex min-h-0 flex-1 flex-col" data-testid="material-text-preview" data-preview-mode={mode}>
        <div className="shrink-0 border-b border-[var(--border)] p-3 sm:p-4">
          <div className="flex flex-wrap items-start gap-2">
            <div className="min-w-0 flex-1">
              <h2 id="material-preview-title" className="truncate text-base font-semibold">{title}</h2>
              {!showDraft && <div className="mt-0.5 text-xs text-[var(--muted-foreground)]">
                {mode==="material" && material && (/\.pptx?$/i.test(material.filename)||(material.kind==="ppt"&&/\.pdf$/i.test(material.filename))) && t("courseDraft.publishedCounts")+" · "}
                {hasPageDraft && totalBlocks === 0 ?
                  (i18n.language.startsWith("zh") ? "已有逐页识别草稿，采用后可保存为正文" : "Page readings are ready to review and adopt")
                  : <>{materialData?.draft_visible && materialData.formal_published === false
                  ? (zh ? "草稿 · " : "Draft · ")
                  : hasPageDraft && (zh ? "已保存正文 · " : "Saved text · ")}
                {t("subjectWorkbench.previewCounts", {blocks: totalBlocks, chars: totalChars})}
                {" · "}{mode === "material" && materialData?.edit_available && !pendingFormulaConfirmation
                  ? t("subjectWorkbench.previewEditable")
                  : mode === "item" && itemData?.edit_available
                    ? t("subjectWorkbench.previewEditable")
                    : t("subjectWorkbench.previewReadOnly")}</>}
              </div>}
            </div>
            {mode === "material" && material && (
              <a
                href={client.fileUrl(material.material_id, true)}
                className="shrink-0 rounded-md border border-[var(--border)] px-2.5 py-1 text-xs"
                data-testid="preview-download-material"
              >
                {t("subjectWorkbench.downloadOriginal")}
              </a>
            )}
            <button
              type="button"
              onClick={onClose}
              className="shrink-0 rounded-md border border-[var(--border)] px-2.5 py-1 text-xs"
              data-testid="material-preview-close"
            >
              {t("subjectWorkbench.close")}
            </button>
          </div>
          {isCourseware && <nav aria-label={i18n.language.startsWith("zh")?"预览内容":"Preview view"} className="mt-2 flex gap-2">
            {(["draft", "original"] as const).map(tab=><button type="button" key={tab} data-testid={tab==="original"?"open-document-preview":"open-courseware-draft"} aria-pressed={view===tab}
              className={`rounded-md border px-2.5 py-1 text-xs ${view===tab?"border-blue-500 text-blue-700":""}`}
              onClick={()=>void switchView(tab)}>{tab==="draft"?(i18n.language.startsWith("zh")?"课件草稿":"Courseware draft"):t("subjectWorkbench.documentPagePreview")}</button>)}
          </nav>}
          {!showDraft && documentPreview?.units.some(unit => unit.candidate_summary || unit.regional_candidates?.some(row => !row.adopted)) && (
            <p className="mt-2 text-xs text-amber-700 dark:text-amber-300" data-testid="preview-candidate-notice">
              {t("subjectWorkbench.previewCandidatePending")}
            </p>
          )}
          {!showDraft && pageMessage && <p className="mt-2 text-xs text-amber-700" data-testid="page-review-message">{pageMessage}</p>}
          {!editorOpen && !showDraft && (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {focus && materialData?.neighbor_blocks && (["previous", "next"] as const).map(direction => {
                const anchor = materialData.neighbor_blocks?.[direction];
                if (!anchor) return null;
                const zh = i18n.language.startsWith("zh");
                return <button type="button" key={direction} className="rounded-md border px-2.5 py-1 text-xs"
                  onClick={() => setFocus(anchor)}>{direction === "previous" ? (zh ? "上一段" : "Previous passage") :
                    (zh ? "下一段" : "Next passage")}{anchor.page ? ` · ${zh ? "第" : "p."} ${anchor.page}${zh ? " 页" : ""}` : ""}</button>;
              })}
              {!isCourseware && (mode === "material" || mode === "item") && (
                <button type="button" onClick={() => void loadDocumentPreview(true)}
                  disabled={loading || documentPageLoading}
                  className="rounded-md border border-[var(--border)] px-2.5 py-1 text-xs disabled:opacity-50"
                  data-testid="open-document-preview">
                  {t("subjectWorkbench.documentPagePreview")}
                </button>
              )}
              {((mode === "material" && materialData?.edit_available && !pendingFormulaConfirmation) || (mode === "item" && itemData?.edit_available)) && (
                <button
                  type="button"
                  onClick={() => void openEditor()}
                  disabled={loading}
                  className="rounded-md border border-blue-500 px-2.5 py-1 text-xs text-blue-700 disabled:opacity-50 dark:text-blue-300"
                  data-testid="edit-material-text"
                >
                  {t("subjectWorkbench.previewEdit")}
                </button>
              )}
              {((mode === "material" && material?.kb_name && !pendingFormulaConfirmation) || (mode === "item" && itemData?.sections.length)) && (
                <button
                  type="button"
                  onClick={() => void rebuildRetrieval()}
                  disabled={loading}
                  className="rounded-md border border-[var(--border)] px-2.5 py-1 text-xs disabled:opacity-50"
                  data-testid="rebuild-retrieval-index"
                >
                  {t("subjectWorkbench.previewRebuildRetrieval")}
                </button>
              )}
              {rebuildNotice && <span className="text-xs text-emerald-700" data-testid="preview-rebuild-notice">{rebuildNotice}</span>}
              {(materialData?.stale_user_revision || itemData?.members.some(member => member.stale_user_revision)) && (
                <span className="text-xs text-amber-700" data-testid="stale-user-revision">
                  {t("subjectWorkbench.previewStaleUserRevision")}
                </span>
              )}
            </div>
          )}
        </div>

        <div
          className="min-h-0 flex-1 overflow-y-auto overscroll-contain p-3 outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ring)] sm:p-4"
          ref={scrollArea}
          role="region"
          aria-label={t("subjectWorkbench.preview")}
          tabIndex={0}
        >
          {mode === "material" && material && !fusionProvenance &&
            /\.(?:pdf|pptx?|docx|png|jpe?g|webp|bmp|gif|tiff?)$/i.test(material.filename) &&
            <div hidden={editorOpen || draftDirty}>
              <TeachingFigureReview key={material.material_id} client={client} mid={material.material_id}
                onDirtyChange={setFigureDirty}
                onChanged={() => { void load(true); if (showDraft) setFigureEpoch(n => n + 1); }} />
            </div>}
          {showDraft ? <CoursewareDraftReview key={materialId+":"+figureEpoch} client={client} mid={materialId}
            onUnavailable={unavailableDraft} onDirtyChange={setDraftDirty} onReady={restoreScroll} location={draftLocation}
            onNavigate={next=>{restorePosition.current=0;setDraftLocation(next);}} onPublished={()=>setRebuildNotice("")}/> : editorOpen ? (
            <MaterialTextEditor
              client={client}
              materialData={editorMaterial ?? undefined}
              itemData={editorItem ?? undefined}
              onSaved={finishEdit}
              onCancel={() => void closeEditor()}
              onDirtyChange={updateDirty}
            />
          ) : (
            <>
              {mode === "material" && materialData?.textbook_confirmation && (
                <TextbookConfirmation key={materialData.effective_text_signature} client={client} preview={materialData}
                  sourceSha256={material?.sha256} onConfirmed={() => load(true, null)} />
              )}
              {mode === "material" && !focus && material && materialData?.material_id === material.material_id && !fusionProvenance && (
                <MaterialQualityReview key={material.material_id} client={client} materialId={material.material_id}
                  materialRevision={material.revision} textRevision={materialData.text_revision} userEdited={materialData.user_edited}
                  parseRevision={/\.(pdf|pptx|png|jpe?g|webp)$/i.test(material.filename)
                    ? materialData.current_parse_revision || (documentPreview && "parse_revision" in documentPreview && documentPreview.material_id === material.material_id ? documentPreview.parse_revision || "legacy:" + documentPreview.parse_identity : "") || "" : ""}
                  onChanged={async () => { await load(true); await loadDocumentPreview(true); }} />
              )}
              {mode === "material" && fusionProvenance && (
                <div className="mb-3 rounded border border-emerald-200 bg-emerald-50 p-2 text-xs text-emerald-950" data-testid="material-fusion-provenance">
                  <div className="flex flex-wrap items-center gap-2">
                    <strong>{t("subjectDocumentPairs.fusionMaterialTitle")}</strong>
                    <span>{fusionProvenance.publication.display_name}</span>
                    <span>{t("subjectDocumentPairs.fusionMaterialSegments", {count: fusionProvenance.segments.length})}</span>
                    <span>{t("subjectDocumentPairs.fusionMaterialPending", {count: fusionProvenance.pending.length})}</span>
                    <span>{t("subjectDocumentPairs.fusionMaterialVersion", {version: fusionProvenance.publication.text_revision})}</span>
                  </div>
                  <details className="mt-1">
                    <summary className="cursor-pointer">{t("subjectDocumentPairs.fusionMaterialDetails")}</summary>
                    <ol className="mt-1 space-y-1">
                      {fusionProvenance.segments.map(segment => <li key={segment.segment_id} data-testid="material-fusion-segment">
                        {t("subjectDocumentPairs.fusionSourceCount", {count: segment.source_regions.length})}
                        {segment.source_regions.map((source, index) => <span key={index} className="ml-2 inline-block">
                          {onOpenSource ? <button type="button" className="underline" onClick={() => onOpenSource(source.material_id, source.physical_number)}>
                            {source.unit_kind === "page" ? "PDF" : "PPTX"} · {source.physical_number}
                          </button> : <a className="underline" target="_blank" rel="noreferrer" href={`${client.fileUrl(source.material_id)}#page=${source.physical_number}`}>
                            {source.unit_kind === "page" ? "PDF" : "PPTX"} · {source.physical_number}</a>}
                          {source.bbox && <span> · {t("subjectDocumentPairs.fusionRegion")} {source.bbox.join(", ")}</span>}
                        </span>)}
                      </li>)}
                    </ol>
                  </details>
                </div>
              )}
              {mode === "material" && materialData && (
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="rounded bg-[var(--muted)] px-1.5 py-0.5">{t("subjectWorkbench.previewOrigin")} · {originLabel(materialData.origin)}</span>
                  <span className={`rounded px-1.5 py-0.5 ${materialData.quality === "needs_review" ? "bg-amber-100 text-amber-900" : "bg-[var(--muted)]"}`}>
                    {t("subjectWorkbench.previewQuality")} · {qualityLabel(materialData.quality)}
                  </span>
                  <span className="rounded bg-[var(--muted)] px-1.5 py-0.5" data-testid="preview-text-version">{t("subjectWorkbench.previewTextVersion")} · {materialData.text_revision}</span>
                  {materialData.user_edited && <span className="rounded bg-blue-100 px-1.5 py-0.5 text-blue-900" data-testid="preview-user-edited">{t("subjectWorkbench.previewUserEdited")}</span>}
                  {materialData.user_edited && <span className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-800">{t("subjectWorkbench.previewRebuildRequired")}</span>}
                  {materialData.quality_reasons.map(reason => <span key={reason} className="rounded bg-amber-50 px-1.5 py-0.5 text-amber-800">{reasonLabel(reason)}</span>)}
                </div>
              )}

              {mode === "item" && itemData && (
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <span className="rounded bg-[var(--muted)] px-1.5 py-0.5">{t("subjectWorkbench.previewItemRevision")} · {itemData.item_revision}</span>
                  <span className="rounded bg-[var(--muted)] px-1.5 py-0.5">{t("subjectWorkbench.previewMembers", {count: itemData.members.length})}</span>
                  {itemData.missing_member_ids.length > 0 && (
                    <span className="rounded bg-red-50 px-1.5 py-0.5 text-red-700" data-testid="preview-missing-members">
                      {t("subjectWorkbench.previewMissingMembers", {count: itemData.missing_member_ids.length})}
                    </span>
                  )}
                </div>
              )}

              {isPdf && materialData?.status === "available" && (
                <div className="mt-3 rounded border border-amber-300 bg-amber-50 p-2 text-xs text-amber-900" data-testid="pdf-page-ocr-panel">
                  {pageProblem.length > 0 && (
                    <div data-testid="pdf-quality-panel">
                      <div className="font-medium">{t("subjectWorkbench.pdfQualityTitle", {
                        pageCount: materialData?.quality_summary?.page_count ?? pageProblem.length,
                        reason: materialData?.quality_reasons[0] ? reasonLabel(materialData.quality_reasons[0]) : "",
                      })}</div>
                      <div className="mt-1 flex flex-wrap gap-2">
                        {pageProblem.map(row => (
                          <label key={row.page} className="flex items-center gap-1 rounded bg-white/70 px-1.5 py-0.5">
                            <input
                              type="checkbox"
                              checked={reviewPages.includes(row.page)}
                              onChange={() => setReviewPages(previous => previous.includes(row.page)
                                ? previous.filter(page => page !== row.page)
                                : [...previous, row.page])}
                              data-testid={`pdf-quality-page-${row.page}`}
                            />
                            <span>{t("subjectWorkbench.pdfPageLabel", {page: row.page})}</span>
                            <span className="font-mono text-[10px]">{qualityLabel(row.status)}</span>
                          </label>
                        ))}
                      </div>
                    </div>
                  )}
                  <div className="mt-2 rounded bg-white/60 p-2" data-testid="pdf-manual-page-panel">
                    <label className="block font-medium" htmlFor="pdf-manual-page">{t("subjectWorkbench.documentBudgetManualTitle")}</label>
                    <div className="mt-1 flex flex-wrap items-center gap-1">
                      <input id="pdf-manual-page" type="text" inputMode="numeric" value={manualPage}
                        onChange={event => { setManualPage(event.target.value); setManualPageError(""); }}
                        placeholder={t("subjectWorkbench.documentBudgetManualPlaceholder")}
                        className="w-20 rounded border bg-white px-1.5 py-0.5"
                        data-testid="pdf-manual-page-input" />
                      <button type="button" onClick={addManualPage} className="rounded border px-2 py-0.5"
                        data-testid="pdf-manual-page-add">{t("subjectWorkbench.documentBudgetManualAdd")}</button>
                      {reviewPages.filter(page => !pageProblem.some(row => row.page === page)).map(page => (
                        <span key={page} className="inline-flex items-center gap-1 rounded bg-amber-100 px-1.5 py-0.5" data-testid={`pdf-selected-page-${page}`}>
                          {t("subjectWorkbench.documentBudgetManualSelected", {page})}
                          <button type="button" className="font-mono" aria-label={`remove ${page}`}
                            onClick={() => setReviewPages(previous => previous.filter(value => value !== page))}
                            data-testid={`pdf-selected-page-remove-${page}`}>×</button>
                        </span>
                      ))}
                    </div>
                    {manualPageError && <div className="mt-1 text-[11px] text-red-700" role="alert">{manualPageError}</div>}
                    <p className="mt-1 text-[10px] opacity-75">{t("subjectWorkbench.documentBudgetManualHint")}</p>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      onClick={() => void submitPageOcr("selected")}
                      disabled={loading || reviewPages.length === 0 || Boolean(pageJob && ["queued", "running"].includes(pageJob.status))}
                      className="rounded bg-amber-700 px-2 py-1 text-white disabled:opacity-50"
                      data-testid="pdf-page-ocr-submit"
                    >
                      {t("subjectWorkbench.pdfPageOcrAction", {count: reviewPages.length})}
                    </button>
                    <button type="button" onClick={() => void submitPageOcr("all_problems")}
                      disabled={loading || Boolean(pageJob && ["queued", "running"].includes(pageJob.status))}
                      className="rounded border border-amber-700 px-2 py-1 text-amber-800 disabled:opacity-50"
                      data-testid="pdf-page-reprocess-all">
                      {t("subjectWorkbench.pdfReprocessAll")}
                    </button>
                    <button type="button" onClick={() => void submitPageOcr("failed")}
                      disabled={loading || (!pageJob?.job_id && !materialData.current_parse_revision) || Boolean(pageJob && ["queued", "running"].includes(pageJob.status))}
                      className="rounded border border-amber-700 px-2 py-1 text-amber-800 disabled:opacity-50"
                      data-testid="pdf-page-reprocess-failed">
                      {t("subjectWorkbench.pdfReprocessFailed")}
                    </button>
                    <label className="flex items-center gap-1 text-[11px]">
                      <input type="checkbox" checked={reprocessForce}
                        onChange={event => setReprocessForce(event.target.checked)}
                        data-testid="pdf-reprocess-force" />
                      {t("subjectWorkbench.documentForce")}
                    </label>
                    {pageJob && (
                      <>
                        <span data-testid="pdf-page-ocr-status" className="text-[11px]">{t("subjectWorkbench.pdfPageOcrStatus", {status: pageJob.status})}</span>
                        <button type="button" onClick={() => void refreshPageJob()} disabled={loading} className="rounded border px-2 py-1 text-[11px]" data-testid="pdf-page-ocr-refresh">
                          {t("subjectWorkbench.pdfPageOcrRefresh")}
                        </button>
                      </>
                    )}
                  </div>
                  <DocumentBudgetEditor
                    testId="pdf-reprocess-budget-editor"
                    targetCount={pageTargetCount}
                    maxSingleOutput={4096}
                    value={budgetDraft}
                    onChange={setBudgetDraft}
                    onReset={() => setBudgetDraft(null)}
                  />
                  <p className="mt-1 text-[10px] opacity-80">{t("subjectWorkbench.pdfQualityHint")}</p>
                </div>
              )}

              {error && (
                <div className="mt-2 rounded border border-red-200 bg-red-50 p-2 text-sm text-red-700" role="alert">
                  {error}
                  {errorAction && material && onOpenRecognition && (
                    <button type="button" onClick={() => onOpenRecognition(material, {mode: "selected", pages: reviewPages})}
                      className="ml-2 underline" data-testid="preview-open-recognition">
                      {t(errorAction === "visual" ? "subjectWorkbench.documentBudgetOpenVisual" : "subjectWorkbench.documentBudgetFirstRecognition")}
                    </button>
                  )}
                  {conflict && (
                    <button type="button" onClick={() => focus ? setFocus(undefined) : void load(true, null)} className="ml-2 underline">
                      {t("subjectWorkbench.previewReload")}
                    </button>
                  )}
                </div>
              )}
              {loading && <div className="mt-2 text-xs opacity-60">{t("subjectWorkbench.loading")}</div>}

              {documentPreview && (mode === "material" || mode === "item") && (
                <section className="mt-3 space-y-2 rounded border border-[var(--border)] p-2" data-testid="document-page-preview">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <div className="font-medium">
                      {t("subjectWorkbench.documentPagePreviewTitle", {
                        total: "total" in documentPreview ? documentPreview.total ?? "?" : documentPreview.total_units,
                        units: documentPreview.total_units,
                      })}
                    </div>
                    <span className="opacity-60">
                      {t("subjectWorkbench.documentPagePreviewSource", {
                        parse: "parse_revision" in documentPreview ? documentPreview.parse_revision || "—" : "—",
                        review: "review_revision" in documentPreview ? documentPreview.review_revision || "—" : "—",
                      })}
                    </span>
                  </div>

                  {"formula_objects" in documentPreview && documentPreview.formula_objects?.available === false && (
                    <p className="text-xs text-amber-700">{t("subjectWorkbench.formulaCatalogUnavailable")}</p>
                  )}
                  {documentPreview.units.map(unit => (
                    <article key={unit.unit_id} className="rounded border border-[var(--border)] p-2" data-testid={`document-page-${unit.page ?? `slide-${unit.slide}`}`}>
                      <div className="flex flex-wrap items-center gap-2 text-[11px]">
                        <span className="font-medium">{t("subjectWorkbench.pdfPageLabel", {page: unit.page ?? unit.slide ?? "?"})}</span>
                        {unit.member_filename && <span>{unit.member_filename}</span>}
                        <span className="rounded bg-[var(--muted)] px-1.5 py-0.5" data-testid="document-page-status">{t("subjectWorkbench.documentPageStatus_" + unit.status, {defaultValue: qualityLabel(unit.status)})}</span>
                        <span className="opacity-60">{unit.source_facts.content_kind}</span>
                        {unit.legacy_review && <span className="text-amber-700">{t("subjectWorkbench.pageLegacyReview")}</span>}
                        {unit.fact_eligible && <span className="text-emerald-700">{t("subjectWorkbench.pageReviewEligible")}</span>}
                        {unit.review_state !== "unreviewed" && <span className="opacity-60">{t("subjectWorkbench.documentReview_" + unit.review_state, {defaultValue: unit.review_state})} · {unit.review_revision}</span>}
                        {unit.review_scope && <span className="rounded bg-amber-100 px-1.5 py-0.5 text-amber-900" data-testid="page-review-scope">
                          {unit.review_scope.coverage === "partial" ? (zh ? "部分确认" : "Partial confirmation") : (zh ? "范围完整" : "Complete scope")} · {unit.review_scope.scope_id}
                        </span>}
                        {unit.scope_coverage === "partial" && <span className="text-amber-700" data-testid="page-review-pending-count">{unit.scope_pending?.length || 0} {zh ? "项待核" : "pending"}</span>}
                      </div>
                      {unit.review_scope?.coverage === "partial" && !!unit.scope_pending?.length && <div className="mt-1 rounded bg-amber-50 p-2 text-[11px]" data-testid="page-review-pending">
                        <p className="font-medium">{zh ? "已部分确认；以下未决项仍可回原页核对，不作为唯一答案：" : "Partially confirmed; the following remain pending and are not unique answers:"}</p>
                        {unit.scope_pending.filter((_, index) => index < 8).map((item, index) => <p key={`${item.row_id || item.layout_block_id || index}`}>
                          {item.page ? `${zh ? "原件第 " + item.page + " 页" : "Original page " + item.page} · ` : ""}
                          {examPendingLabels[item.reason]?.[zh ? 0 : 1] || (zh ? "内容待核对" : "Evidence needs review")}
                          {item.text ? ` · ${item.text.slice(0, 120)}` : ""}{item.precision === "page" ? (zh ? "（页级指引）" : " (page-level)") : ""}
                        </p>)}
                      </div>}
                      {originalFor(unit) ? <div className="mt-1">
                        <button type="button" className="text-xs underline" data-testid="page-original-toggle"
                          onClick={() => setOriginalUnit(previous => previous === unit.unit_id ? null : unit.unit_id)}>
                          {t("subjectWorkbench.pageOriginal")}
                        </button>
                        {originalUnit === unit.unit_id && (originalFor(unit)!.isPdf
                          ? <iframe title={t("subjectWorkbench.pageOriginal")} src={originalFor(unit)!.url} className="mt-2 h-96 w-full rounded border" data-testid="page-original-frame" />
                          : <img alt={t("subjectWorkbench.pageOriginal")} src={originalFor(unit)!.url} className="mt-2 max-h-96 max-w-full object-contain" data-testid="page-original-image" />)}
                      </div> : <p className="mt-1 text-xs opacity-60">{t("subjectWorkbench.pageOriginalUnavailable")}</p>}
                      {!pendingFormulaConfirmation && unit.candidate_reversible && unit.selected_candidate_id && <button type="button"
                        disabled={documentPageLoading} className="rounded border px-2 py-1 text-xs"
                        onClick={()=>void adoptCandidate(unit, unit.selected_candidate_id!, unit.review_revision, true)}>
                        {i18n.language.startsWith("zh") ? "撤销本页采用" : "Undo page adoption"}
                      </button>}
                      {unit.recovered_readings && <RecoveredReadings result={unit.recovered_readings}
                        selected={unit.selected_candidate_id} disabled={documentPageLoading || unit.review_state === "excluded" || pendingFormulaConfirmation}
                        onAdopt={id=>void adoptCandidate(unit, id, unit.review_revision)} />}
                      {unit.printed_draft && <div className="mt-2 rounded border border-[var(--border)] p-2 text-sm" data-testid="document-printed-draft">
                        <p className="text-[11px] font-medium">{zh ? "印刷题设草稿（待确认；手写行未加入）" : "Printed stems draft (pending; handwriting excluded)"}</p>
                        <p className="mt-1 text-[11px] opacity-70">{zh
                          ? "仅覆盖已定位的印刷题干；请对照原件核对选项和其余内容。"
                          : "Covers located printed stems. Check the original for choices and other content."}</p>
                        <SubjectTextRenderer content={unit.printed_draft.text} variant="compact" />
                        {!unit.printed_draft.complete && <p className="mt-1 text-[11px] text-amber-700">{zh ? "部分印刷行无法唯一定位，已保留待核。" : "Some printed rows could not be located uniquely and remain pending."}</p>}
                        <p className="mt-1 text-[11px] opacity-60">{unit.printed_draft.revision} · {unit.printed_draft.questions.map(question => question.question || "?").join(" · ")}</p>
                      </div>}
                      {candidateUnit?.unit_id === unit.unit_id && candidateDetail ? null : unit.text ? (
                        <div className="mt-1 text-sm" data-testid="document-page-text">
                          {unit.current_version && !unit.current_version.published && unit.page !== null &&
                            <p className="text-[11px] opacity-60">
                              {unit.draft_visible && unit.selection?.block_ids?.length
                                ? (zh ? "已选草稿，待确认" : "Selected draft, pending confirmation")
                                : t("subjectWorkbench.pageUnpublished")}
                            </p>}
                          <SubjectTextRenderer content={displayUnitText(unit)} variant="compact" />
                        </div>
                      ) : (
                        unit.recovered_readings?.additions.length || unit.printed_draft ? null :
                        <p className="mt-1 text-xs opacity-60">{t("subjectWorkbench.documentPageNoText")}</p>
                      )}
                      {!!unit.exam_rows?.length && <ExamRowReview unit={unit} busy={documentPageLoading}
                        zh={i18n.language.startsWith("zh")}
                        imageUrl={(row, context) => client.examRowImageUrl(pageIdentity(unit)!.material_id, row, context)}
                        save={(row, action, text, attribution, replaceRowId) => reviewPage(unit, action, row.id, text, attribution, false, replaceRowId)} />}
                      {unit.auto_quality.reason && <p className="mt-1 text-[11px] text-amber-700">{reasonLabel(unit.auto_quality.reason)}</p>}
                      {unit.candidate_unavailable && <p className="text-xs text-amber-700">{t("subjectWorkbench.pageCandidateUnavailable")}</p>}
                      {unit.formula_objects && (unit.formula_objects.expected > 0 || unit.formula_objects.inventory_complete === false) && (
                        <details className="mt-2 rounded border border-[var(--border)] p-2 text-xs" data-testid="page-formula-objects">
                          <summary className="cursor-pointer font-medium" data-testid="page-formula-summary">
                            {t("subjectWorkbench.formulaObjectsSummary", {
                              expected: unit.formula_objects.expected,
                              resolved: unit.formula_objects.resolved,
                              unlocated: unit.formula_objects.resolved - (unit.formula_objects.matched ?? 0),
                              matched: unit.formula_objects.matched ?? 0, unresolved: unit.formula_objects.unresolved,
                            })}
                          </summary>
                          {unit.formula_objects.inventory_complete === false && <p>{t("subjectWorkbench.formulaInventoryIncomplete")}</p>}
                          {unit.formula_objects.objects.filter(object => object.alignment !== "matched").map(object => (
                            <div key={object.occurrence_id} className="mt-1 rounded bg-[var(--muted)] p-1.5" data-testid={`formula-object-${object.occurrence_id}`}>
                              <div className="opacity-70">{object.kind === "omml" ? "OMML" : object.mtef_version ? `MTEF v${object.mtef_version}` : "OLE"} · {t("subjectWorkbench.formulaAlignment_" + (object.alignment || "unresolved"))}{object.reason ? ` · ${reasonLabel(object.reason)}` : ""}</div>
                              {object.status !== "verified" && material && onOpenRecognition && unit.slide && (
                                <button type="button" className="underline" disabled={Boolean(pageEditUnit)} data-testid="repair-formula-object"
                                  onClick={() => onOpenRecognition(material, {mode:"selected", pages:[unit.slide!], occurrenceId:object.occurrence_id})}>
                                  {t("subjectWorkbench.regionRead")}
                                </button>)}
                              {object.render_text && <div className="mt-1" data-testid="formula-object-text">
                                <SubjectTextRenderer content={"$$\n" + object.render_text + "\n$$"} variant="compact" />
                                <details><summary>{t("subjectWorkbench.formulaSourceText")}</summary><code>{object.render_text}</code></details>
                              </div>}
                              {object.preview_ref && (/\.(png|jpe?g|gif|bmp|webp|wmf|emf)$/i.test(object.preview_ref)
                                ? <a className="underline" target="_blank" rel="noreferrer" href={formulaPreviewFor(unit, object) ?? undefined}>{t("subjectWorkbench.formulaOriginalImage")}</a>
                                : <span>{t("subjectWorkbench.formulaVectorPreview", {format: object.preview_ref.split(".").pop()?.toUpperCase()})}</span>)}
                            </div>
                          ))}
                        </details>
                      )}
                      {unit.regional_candidates?.map((region, index) => (
                        <details key={region.target_id} className="mt-2 rounded border p-2 text-xs" data-testid="region-candidate">
                          <summary className="cursor-pointer">{t("subjectWorkbench.regionCompare", {number: index + 1})}</summary>
                          {region.input_sha256 && <img loading="lazy" alt={t("subjectWorkbench.formulaOriginalImage")}
                            className="my-2 max-h-72 max-w-full object-contain" data-testid="region-pixels"
                            src={client.regionImageUrl(pageIdentity(unit)!.material_id, region.job_id, region.target_id)} />}
                          {region.text && <SubjectTextRenderer content={region.text} variant="compact" />}
                          {region.status === "success" ? <button type="button" className="mt-2 underline" data-testid="region-adopt"
                            disabled={region.adopted || documentPageLoading || Boolean(pageEditUnit) || unit.review_state === "excluded"}
                            onClick={() => void reviewPage(unit, "adopt_region", region.candidate_id)}>
                            {t(region.adopted ? "subjectWorkbench.regionAdopted" : "subjectWorkbench.regionAdopt")}
                          </button> : <p>{t(region.diagnostic_code === "no_trusted_pixels" ? "subjectWorkbench.regionNoPixels"
                            : region.status === "unknown" ? "subjectWorkbench.regionUnknown" : "subjectWorkbench.regionIncomplete")}</p>}
                        </details>
                      ))}
                      {unit.candidate_summary && (
                        <div className="mt-2 rounded border border-dashed border-[var(--border)] p-2" data-testid="page-candidate-compare">
                          <button type="button" className="text-xs underline" onClick={() => void openCandidate(unit)} disabled={candidateLoading || documentPageLoading || Boolean(pageEditUnit)}
                            data-testid="page-candidate-toggle">
                            {t("subjectWorkbench.pageCandidateCompare")}
                            {unit.candidate_summary.ambiguous ? ` · ${t("subjectWorkbench.pageCandidateAmbiguous")}` : ""}
                          </button>
                          {candidateUnit?.unit_id === unit.unit_id && candidateDetail && (
                            <div className="mt-2 space-y-2" data-testid="page-candidate-detail">
                              {(unit.current_version?.published || unit.text !== candidateDetail.text) && <div>
                                <div className="text-[11px] opacity-60">{t(unit.current_version?.published ? "subjectWorkbench.pageCurrentVersion" : "subjectWorkbench.pageUnpublished")}</div>
                                <div className="mt-1 text-sm"><SubjectTextRenderer content={unit.current_version?.text || unit.text} variant="compact" /></div>
                              </div>}
                              <div>
                                <div className="text-[11px] opacity-60">{t("subjectWorkbench.pageCandidateVersion")} · {t(candidateDetail.source_kind === "document_visual" ? "subjectWorkbench.pageVisionSource" : candidateDetail.source_kind === "document_parse" ? "subjectWorkbench.pageParseSource" : "subjectWorkbench.pageOcrSource")}{candidateDetail.historical && (" · " + t("subjectWorkbench.pageHistorical"))}</div>
                                <div className="mt-1 text-sm" data-testid="page-candidate-text"><SubjectTextRenderer content={candidateDetail.text} variant="compact" /></div>
                                {candidateDetail.document_review && <p>{t("subjectWorkbench.pageDocumentReview")}</p>}
                                {candidateDetail.reason && <p className="text-[11px] text-amber-700">{reasonLabel(candidateDetail.reason)}</p>}
                              </div>
                              <div className="flex flex-wrap gap-1">
                                <button type="button" onClick={() => void adoptCandidate(unit)} disabled={documentPageLoading || Boolean(pageEditUnit) || candidateDetail.ambiguous || candidateDetail.risk === "error" || candidateDetail.document_review}
                                  className="rounded bg-[var(--primary)] px-2 py-1 text-[11px] text-[var(--primary-foreground)] disabled:opacity-50" data-testid="page-candidate-adopt">
                                  {t(unit.review_state === "confirmed" || unit.origin === "user_edit" ? "subjectWorkbench.pageCandidateReplace" : "subjectWorkbench.pageCandidateAdopt")}
                                </button>
                                <button type="button" onClick={() => { setPageEditUnit(unit); setPageEditText(candidateDetail.text); setPageEditCandidate(candidateDetail); setPageConflict(false); }}
                                  disabled={documentPageLoading || Boolean(pageEditUnit) || candidateDetail.ambiguous || candidateDetail.document_review || pendingFormulaConfirmation} className="rounded border px-2 py-1 text-[11px]" data-testid="page-candidate-edit">
                                  {t("subjectWorkbench.pageCandidateEditAdopt")}
                                </button>
                                <button type="button" disabled={Boolean(pageEditUnit)} onClick={() => { setCandidateUnit(null); setCandidateDetail(null); }} className="rounded border px-2 py-1 text-[11px]" data-testid="page-candidate-keep-current">
                                  {t("subjectWorkbench.pageCandidateKeepCurrent")}
                                </button>
                              </div>
                            </div>
                          )}
                        </div>
                      )}

                      {unit.source_facts.source_known && <button type="button" onClick={() => void markForRepair(unit)}
                        disabled={documentPageLoading || Boolean(pageEditUnit)}
                        className="mt-2 rounded border px-2 py-1 text-[11px]" data-testid="page-repair-mark">
                        {t(unit.repair_marked ? "subjectWorkbench.batchUnmark" : "subjectWorkbench.batchMark")}
                      </button>}
                      {!pendingFormulaConfirmation && unit.status !== "empty" && unit.status !== "excluded" && unit.status !== "unknown" && (
                        <div className="mt-2 flex flex-wrap items-center gap-1">
                          <button type="button" onClick={() => void reviewPage(unit, "confirm")} disabled={documentPageLoading || Boolean(pageEditUnit)}
                            className="rounded border px-2 py-1 text-[11px]" data-testid="page-review-confirm">
                            {t("subjectWorkbench.pageReviewConfirm")}
                          </button>
                          {(unit.exam_comparison || unit.scope_coverage === "partial") && (
                            <button type="button" onClick={() => void reviewPage(unit, "confirm", undefined, undefined, undefined, true)}
                              disabled={documentPageLoading || Boolean(pageEditUnit)}
                              className="rounded border border-amber-600 px-2 py-1 text-[11px] text-amber-800" data-testid="page-review-partial-confirm">
                              {zh ? "明确部分确认" : "Confirm partial scope"}
                            </button>
                          )}
                          <button type="button" onClick={() => { setPageEditUnit(unit); setPageEditText(unit.text); setPageEditCandidate(null); }} disabled={documentPageLoading || Boolean(pageEditUnit)}
                            className="rounded border px-2 py-1 text-[11px]" data-testid="page-review-edit">
                            {t("subjectWorkbench.pageReviewEdit")}
                          </button>
                          <button type="button" onClick={() => void reviewPage(unit, "exclude")} disabled={documentPageLoading || Boolean(pageEditUnit)}
                            className="rounded border border-rose-300 px-2 py-1 text-[11px] text-rose-700" data-testid="page-review-exclude">
                            {t("subjectWorkbench.pageReviewExclude")}
                          </button>
                        </div>
                      )}
                      {pageEditUnit?.unit_id === unit.unit_id && (
                        <div className="mt-2">
                          {pageConflict && <button type="button" disabled={candidateLoading} onClick={() => void openCandidate(unit, true)}
                            className="text-xs underline">{t("subjectWorkbench.pageRefreshDraft")}</button>}
                          <textarea value={pageEditText} onChange={event => setPageEditText(event.target.value)}
                            className="min-h-32 w-full rounded border bg-transparent p-2 font-mono text-xs"
                            data-testid="page-review-textarea" />
                          <div className="mt-1 flex gap-1">
                            <button type="button" onClick={() => void reviewPage(unit, "edit_and_confirm")} disabled={documentPageLoading || pageConflict || candidateLoading}
                              className="rounded bg-[var(--primary)] px-2 py-1 text-[11px] text-[var(--primary-foreground)]" data-testid="page-review-edit-save">
                              {t("subjectWorkbench.pageReviewSave")}
                            </button>
                            {unit.exam_comparison && <button type="button"
                              onClick={() => void reviewPage(unit, "edit_and_confirm", undefined, undefined, undefined, true)}
                              disabled={documentPageLoading || pageConflict || candidateLoading}
                              className="rounded border border-amber-600 px-2 py-1 text-[11px] text-amber-800"
                              data-testid="page-review-edit-save-partial">
                              {zh ? "保存并明确部分确认" : "Save with partial scope"}
                            </button>}
                            <button type="button" onClick={() => { setPageEditUnit(null); setPageEditCandidate(null); setPageConflict(false); setPageEditText(""); }}
                              className="rounded border px-2 py-1 text-[11px]">{t("subjectWorkbench.cancel")}</button>
                          </div>
                        </div>
                      )}
                    </article>
                  ))}
                  {documentPreview.next_cursor && (
                    <button type="button" onClick={() => void loadDocumentPreview(false)} disabled={documentPageLoading}
                      className="rounded-md border px-2 py-1 text-xs" data-testid="document-page-load-more">
                      {t("subjectWorkbench.loadMore")}
                    </button>
                  )}
                </section>
              )}

              {documentPreview && (materialData?.user_edited || itemData?.sections.some(section => section.user_edited)) && (
                <p className="mt-3 rounded border border-blue-200 bg-blue-50 p-2 text-xs text-blue-900" data-testid="current-edited-text-notice">
                  {t("subjectWorkbench.previewCurrentEditedText")}
                </p>
              )}

              {mode === "material" && materialData && (!documentPreview || materialData.user_edited
                || /\.(?:md|markdown|txt|csv|json)$/i.test(material?.filename ?? "")) && (
                <div className="mt-3 space-y-2">
                  {materialData.status !== "available" && (
                    <div className="rounded border border-dashed p-3 text-sm opacity-70" data-testid="preview-unavailable">
                      {t("subjectWorkbench.previewUnavailable")}
                      {isPdf && material && onOpenRecognition && (
                        <button type="button" className="ml-2 underline" onClick={() => onOpenRecognition(material)}
                          data-testid="preview-first-recognition">{t("subjectWorkbench.documentBudgetFirstRecognition")}</button>
                      )}
                    </div>
                  )}
                  {materialData.blocks.map(block => renderBlock(block, block.id))}
                  {materialData.status === "available" && materialData.blocks.length === 0 && (
                    <div className="rounded border border-dashed p-3 text-sm opacity-70">{t("subjectWorkbench.previewNoText")}</div>
                  )}
                </div>
              )}

              {mode === "item" && itemData && (!documentPreview || itemData.sections.some(section => section.user_edited)) && (
                <div className="mt-3 space-y-3">
                  {itemData.sections.map((section, sectionIndex) => (
                    <div key={`${section.material_id}-${sectionIndex}`} className="rounded-lg border border-[var(--border)] p-2" data-testid="preview-section" data-material-id={section.material_id}>
                      <div className="flex flex-wrap items-center gap-2 border-b border-[var(--border)] pb-2 text-xs">
                        <span className="min-w-0 flex-1 truncate font-medium">{section.display_name || section.filename || section.material_id}</span>
                        <span className="rounded bg-[var(--muted)] px-1.5 py-0.5">{originLabel(section.origin)}</span>
                        <span className={`rounded px-1.5 py-0.5 ${section.quality === "needs_review" ? "bg-amber-100 text-amber-900" : "bg-[var(--muted)]"}`}>{qualityLabel(section.quality)}</span>
                        <span className="rounded bg-[var(--muted)] px-1.5 py-0.5" data-testid="preview-section-text-version">{t("subjectWorkbench.previewTextVersion")} · {section.text_revision}</span>
                        {section.user_edited && <span className="rounded bg-blue-100 px-1.5 py-0.5 text-blue-900" data-testid="preview-section-user-edited">{t("subjectWorkbench.previewUserEdited")}</span>}
                        {section.status !== "missing" && (
                          <a href={client.fileUrl(section.material_id, true)} className="text-blue-600 underline">{t("subjectWorkbench.downloadOriginal")}</a>
                        )}
                      </div>
                      <div className="mt-2 space-y-2">
                        {section.blocks.map(block => renderBlock(block, `${section.material_id}:${block.id}`))}
                        {section.placeholder && (
                          <div className="rounded border border-dashed p-3 text-sm opacity-70" data-testid="preview-placeholder">
                            {section.placeholder_reason === "material_deleted"
                              ? t("subjectWorkbench.previewDeletedPlaceholder")
                              : section.placeholder_reason === "recording_transcript_not_ready"
                                ? t("subjectWorkbench.previewRecordingPlaceholder")
                                : t("subjectWorkbench.previewUnavailable")}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                  {itemData.sections.length === 0 && (
                    <div className="rounded border border-dashed p-3 text-sm opacity-70">{t("subjectWorkbench.previewNoText")}</div>
                  )}
                </div>
              )}

              {mode === "chunks" && (
                <div className="mt-3 space-y-2">
                  {chunks.map((chunk, index) => (
                    <div key={chunk.chunk_id} className="rounded border border-[var(--border)] p-2" data-testid="preview-chunk">
                      <div className="mb-1 text-[10px] opacity-50">
                        {index + 1}{chunk.page ? ` · ${t("subjectWorkbench.page", {page: chunk.page})}` : ""}{chunk.file_name ? ` · ${chunk.file_name}` : ""}
                      </div>
                      <div className="min-w-0 overflow-x-auto">
                        <SubjectTextRenderer content={chunk.text} variant="compact" />
                      </div>
                    </div>
                  ))}
                  {chunks.length === 0 && !loading && (
                    <div className="rounded border border-dashed p-3 text-sm opacity-70">{t("subjectWorkbench.noChunks")}</div>
                  )}
                </div>
              )}

              {nextCursor && (!documentPreview || materialData?.user_edited || itemData?.sections.some(section => section.user_edited)) && (
                <button
                  type="button"
                  onClick={() => void load(false, nextCursor)}
                  disabled={loading}
                  className="mt-3 rounded-md border border-[var(--border)] px-3 py-1.5 text-sm disabled:opacity-50"
                  data-testid="preview-load-more"
                >
                  {t("subjectWorkbench.loadMore")}
                </button>
              )}
            </>
          )}
        </div>
      </div>
    </section>
  );
}
