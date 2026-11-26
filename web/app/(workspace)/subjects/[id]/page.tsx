"use client";

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useParams, useRouter, useSearchParams } from "next/navigation";
import { useTranslation } from "react-i18next";

import SubjectHeader from "@/components/subjects/SubjectHeader";
import SubjectSummaryPanel, { type SubjectProfile } from "@/components/subjects/SubjectSummaryPanel";
import { SubjectUiProvider, useSubjectUi } from "@/components/subjects/SubjectUiContext";
import LessonWorkspace from "@/components/subjects/lectures/LessonWorkspace";
import ExamPointsPanel, { type ExamPoint } from "@/components/subjects/lectures/ExamPointsPanel";
import MaterialsWorkbench from "@/components/subjects/materials/MaterialsWorkbench";
import StudyIndexPanel from "@/components/subjects/study-index/StudyIndexPanel";
import CourseOutline, { type CourseFilter } from "@/components/subjects/learning/CourseOutline";
import WrongBookPanel, { type WrongEntry } from "@/components/subjects/wrongbook/WrongBookPanel";
import { useSubjectDraft, useSubjectMemory } from "@/hooks/useSubjectUiState";
import { apiFetch } from "@/lib/api";
import {
  SUBJECT_TAB_KEYS,
  SubjectLocation,
  decodeSubjectId,
  parseSubjectLocation,
  sameSubjectLocation,
  subjectHref,
  subjectSearchNeedsReplace,
  withSummarySection,
} from "@/lib/subject-ui-navigation";
import { draftKey } from "@/lib/subject-ui-state";
import type { CourseNode } from "@/lib/subject-learning";
import {
  archiveEntryAction,
  confirmExamPointAction,
  detectExamPointsAction,
  exportSubjectAction,
  fetchSubjectArtifact,
  generateReviewPackAction,
  loadSubjectDetail,
  recordAttemptAction,
  saveProfileAction,
} from "@/lib/subject-results";

const EMPTY_PROFILE: SubjectProfile = { explanation_style: "balanced", goals: "" };

export default function SubjectDetailPage() {
  return (
    <Suspense fallback={<div className="h-full overflow-y-auto p-6 text-sm text-[var(--muted-foreground)]" data-testid="subject-loading">…</div>}>
      <SubjectDetailRoute />
    </Suspense>
  );
}

function SubjectDetailRoute() {
  const { id: rawSubjectId } = useParams<{ id: string }>();
  const subjectId = decodeSubjectId(rawSubjectId);
  return (
    <SubjectUiProvider key={subjectId} subjectId={subjectId}>
      <SubjectDetailContent subjectId={subjectId} />
    </SubjectUiProvider>
  );
}

function SubjectDetailContent({ subjectId }: { subjectId: string }) {
  const { t } = useTranslation();
  const router = useRouter();
  const searchParams = useSearchParams();
  const rawSearch = searchParams.toString();
  const parsed = useMemo(() => parseSubjectLocation(rawSearch), [rawSearch]);
  const [active, setActive] = useState<SubjectLocation>(parsed);
  const [courseFilter, setCourseFilter] = useState<CourseFilter | null>(null);
  const [courseNodes, setCourseNodes] = useState<CourseNode[]>([]);
  const [subjectName, setSubjectName] = useState("");
  const [term, setTerm] = useState("");
  const [wrongs, setWrongs] = useState<WrongEntry[]>([]);
  const [wrongStatus, setWrongStatus] = useSubjectMemory<string>("wrong-status", "");
  const [points, setPoints] = useState<ExamPoint[]>([]);
  const [profile, setProfile] = useState<SubjectProfile>(EMPTY_PROFILE);
  const [savedProfile, setSavedProfile] = useState<SubjectProfile>(EMPTY_PROFILE);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const profileDirtyRef = useRef(false);
  const promptingRef = useRef(false);
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const activeSubject = useRef({ id: subjectId, active: true });
  const loadGeneration = useRef(0);
  const { requestLeave, memoryRef, hasDirty, clearDraft } = useSubjectUi();

  if (activeSubject.current.id !== subjectId) {
    activeSubject.current = { id: subjectId, active: true };
  }
  const scope = activeSubject.current;
  const isCurrent = useCallback(
    () => scope.active && activeSubject.current === scope,
    [scope],
  );

  const profileDirty = useMemo(() => (
    profile.explanation_style !== savedProfile.explanation_style
    || profile.goals !== savedProfile.goals
  ), [profile, savedProfile]);
  useEffect(() => { profileDirtyRef.current = profileDirty; }, [profileDirty]);
  const profileRef = useRef(profile);
  useEffect(() => { profileRef.current = profile; }, [profile]);
  const profileOwner = { subjectId, kind: "profile" as const, resourceId: "profile", baseVersion: null };
  const profileDraftKey = draftKey(profileOwner);
  useSubjectDraft(
    profileOwner,
    profileDirty,
    t("subjectUi.profileTitle"),
  );

  const discardLocalDrafts = useCallback(() => {
    if (profileDirty) setProfile(savedProfile);
    setMsg("");
  }, [profileDirty, savedProfile]);

  useEffect(() => {
    scope.active = true;
    return () => { scope.active = false; };
  }, [scope]);

  const refresh = useCallback(
    async (notify = false) => {
      if (!isCurrent()) return;
      const generation = ++loadGeneration.current;
      await loadSubjectDetail({
        request: apiFetch,
        isCurrent: () => isCurrent() && generation === loadGeneration.current,
        subjectId,
        notify,
        onLoaded: (view) => {
          if (!isCurrent()) return;
          if (view.loaded.wrongs) setWrongs(view.wrongs as unknown as WrongEntry[]);
          if (view.loaded.points) setPoints(view.points as unknown as ExamPoint[]);
          if (view.loaded.profile && view.profile) {
            const next: SubjectProfile = {
              explanation_style:
                typeof view.profile.explanation_style === "string"
                  ? view.profile.explanation_style
                  : "balanced",
              goals:
                typeof view.profile.goals === "string" ? view.profile.goals : "",
            };
            setSavedProfile(next);
            if (!profileDirtyRef.current) setProfile(next);
          }
        },
        onError: (message) => {
          if (isCurrent()) setMsg(message);
        },
      });
    },
    [subjectId, isCurrent],
  );

  useEffect(() => {
    let current = true;
    const controller = new AbortController();
    setSubjectName("");
    setTerm("");
    void (async () => {
      try {
        const response = await apiFetch(
          `/api/v1/subjects/${encodeURIComponent(subjectId)}`,
          { signal: controller.signal },
        );
        if (!response.ok) return;
        const payload = (await response.json()) as {
          subject?: { name?: unknown; term?: unknown };
        };
        if (!current) return;
        const name = payload?.subject?.name;
        const nextTerm = payload?.subject?.term;
        if (typeof name === "string" && name.trim()) setSubjectName(name.trim());
        if (typeof nextTerm === "string") setTerm(nextTerm.trim());
      } catch {
        // The title falls back to the route id only when the read failed.
      }
    })();
    return () => {
      current = false;
      controller.abort();
    };
  }, [subjectId]);

  useEffect(() => {
    setWrongs([]);
    setPoints([]);
    setProfile(EMPTY_PROFILE);
    setSavedProfile(EMPTY_PROFILE);
    profileDirtyRef.current = false;
    setBusy(false);
    setMsg("");
    void refresh(true);
  }, [refresh]);

  // Canonicalise aliases with replace, but never overwrite the logical tab
  // while a dirty draft is still being confirmed.
  useEffect(() => {
    const canonical = subjectHref(subjectId, parsed, rawSearch);
    if (sameSubjectLocation(parsed, active)) {
      if (subjectSearchNeedsReplace(rawSearch)) {
        router.replace(canonical, { scroll: false });
      }
      return;
    }
    if (!hasDirty) {
      setActive(parsed);
      if (subjectSearchNeedsReplace(rawSearch)) {
        router.replace(canonical, { scroll: false });
      }
      return;
    }
    if (promptingRef.current) return;
    promptingRef.current = true;
    void requestLeave().then((allowed) => {
      promptingRef.current = false;
      if (allowed) {
        discardLocalDrafts();
        setActive(parsed);
        if (subjectSearchNeedsReplace(rawSearch)) {
          router.replace(canonical, { scroll: false });
        }
      } else {
        router.replace(subjectHref(subjectId, active, rawSearch), { scroll: false });
      }
    });
  }, [active, discardLocalDrafts, hasDirty, parsed, requestLeave, router, subjectId, rawSearch]);

  useEffect(() => {
    const node = scrollRef.current;
    if (node) node.scrollTop = Number(memoryRef.current.get(`scroll:${active.tab}`) ?? 0);
  }, [active.tab, memoryRef]);

  useEffect(() => {
    const tab = document.getElementById(`subject-tab-${active.tab}`);
    const row = tab?.parentElement;
    if (row && tab) row.scrollLeft = Math.max(0,
      tab.offsetLeft - row.offsetLeft - (row.clientWidth - tab.offsetWidth) / 2);
  }, [active.tab]);

  async function go(next: SubjectLocation, mode: "push" | "replace" = "push") {
    if (sameSubjectLocation(active, next)) return;
    if (!(await requestLeave())) return;
    discardLocalDrafts();
    const href = subjectHref(subjectId, next, rawSearch);
    if (mode === "replace") router.replace(href, { scroll: false });
    else router.push(href, { scroll: false });
  }

  function selectCourse(filter: CourseFilter | null) {
    const course = filter?.key;
    if ((active.course ?? null) !== (course ?? null)) {
      const next: SubjectLocation = {tab: active.tab, ...(active.section ? {section: active.section} : {}), ...(course ? {course} : {})};
      router.push(subjectHref(subjectId, next, rawSearch), {scroll: false});
    }
    setCourseFilter(filter);
  }

  async function goBack() {
    if (!(await requestLeave())) return;
    router.push("/subjects");
  }

  function rememberScroll() {
    const node = scrollRef.current;
    if (node) memoryRef.current.set(`scroll:${active.tab}`, node.scrollTop);
  }

  async function recordAttempt(entryId: string, correct: boolean) {
    await recordAttemptAction({
      request: apiFetch,
      isCurrent,
      subjectId,
      entryId,
      correct,
      setBusy,
      onError: setMsg,
      onSuccess: () => {
        setMsg(correct ? t("subjectUi.wrongRecordedCorrect") : t("subjectUi.wrongRecordedIncorrect"));
        void refresh(false);
      },
    });
  }

  async function archiveEntry(entryId: string) {
    await archiveEntryAction({
      request: apiFetch,
      isCurrent,
      subjectId,
      entryId,
      setBusy,
      onError: setMsg,
      onSuccess: () => {
        setMsg(t("subjectUi.wrongArchivedMessage"));
        void refresh(false);
      },
    });
  }

  async function confirmPoint(pointId: string) {
    await confirmExamPointAction({
      request: apiFetch,
      isCurrent,
      subjectId,
      pointId,
      setBusy,
      onError: setMsg,
      onSuccess: () => {
        setMsg(t("subjectUi.examConfirmedMessage"));
        void refresh(false);
      },
    });
  }

  async function saveProfile() {
    await saveProfileAction({
      request: apiFetch,
      isCurrent,
      subjectId,
      goals: profile.goals,
      explanationStyle: profile.explanation_style,
      setBusy,
      onError: setMsg,
      onSuccess: () => {
        const submitted = profile;
        setSavedProfile(submitted);
        const current = profileRef.current;
        profileDirtyRef.current = current.goals !== submitted.goals
          || current.explanation_style !== submitted.explanation_style;
        if (current.goals === submitted.goals
            && current.explanation_style === submitted.explanation_style) {
          clearDraft(profileDraftKey);
        }
        setMsg(t("subjectUi.profileSaved"));
      },
    });
  }

  async function generateReviewPack(format: "pdf" | "docx") {
    await generateReviewPackAction({
      request: apiFetch,
      isCurrent,
      subjectId,
      format,
      term: "",
      setBusy,
      onError: setMsg,
      onSuccess: () => setMsg(t("subjectUi.reviewGenerated")),
      openDownload: (url) => downloadArtifact(url, format),
    });
  }

  async function exportSubject() {
    await exportSubjectAction({
      request: apiFetch,
      isCurrent,
      subjectId,
      setBusy,
      onError: setMsg,
      onSuccess: () => setMsg(t("subjectUi.exportStarted")),
      openDownload: (url) => downloadArtifact(url, "zip"),
    });
  }

  async function downloadArtifact(url: string, format: "zip" | "pdf" | "docx") {
    const blob = await fetchSubjectArtifact(apiFetch, url, format);
    if (!isCurrent()) return;
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = objectUrl;
    link.download = url.split("/").pop()!.split("?")[0];
    document.body.appendChild(link);
    try { link.click(); }
    finally {
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    }
  }

  const tabLabels: Record<typeof active.tab, string> = {
    materials: t(SUBJECT_TAB_KEYS.materials),
    study: t(SUBJECT_TAB_KEYS.study),
    wrong: t(SUBJECT_TAB_KEYS.wrong),
    exam: t(SUBJECT_TAB_KEYS.exam),
    summary: t(SUBJECT_TAB_KEYS.summary),
  };
  const tabTestIds: Record<typeof active.tab, string> = {
    materials: "subject-tab-materials",
    study: "subject-tab-study",
    wrong: "subject-tab-wrong",
    exam: "subject-tab-exam",
    summary: "subject-tab-summary",
  };

  return (
    <div
      ref={scrollRef}
      onScroll={rememberScroll}
      className="h-full overflow-y-auto bg-[var(--background)] text-[var(--foreground)] [scrollbar-gutter:stable]"
      data-testid="subject-shell"
    >
      <div className="mx-auto max-w-5xl px-4 py-6 sm:px-6 sm:py-8">
        <SubjectHeader
          subjectId={subjectId}
          subjectName={subjectName}
          term={term}
          busy={busy}
          exportNote={t("subjectUi.exportScopeBody")}
          onBack={() => void goBack()}
          onExport={() => void exportSubject()}
        />

        <nav
          className="sticky top-0 z-20 -mx-4 mt-4 border-b border-[var(--border)] bg-[var(--background)]/95 px-4 backdrop-blur sm:mx-0 sm:rounded-lg sm:px-0"
          aria-label={t("subjectUi.navigation")}
          data-testid="subject-tabs"
          role="tablist"
        >
          <div className="flex gap-1 overflow-x-auto py-2">
            {(Object.keys(tabLabels) as Array<typeof active.tab>).map((key) => {
              const selected = active.tab === key;
              return (
                <button
                  key={key}
                  type="button"
                  role="tab"
                  id={`subject-tab-${key}`}
                  aria-selected={selected}
                  aria-controls={`subject-panel-${key}`}
                  tabIndex={selected ? 0 : -1}
                  onKeyDown={event => {
                    const keys = Object.keys(tabLabels) as Array<typeof active.tab>;
                    const position = keys.indexOf(key);
                    const next = event.key === "ArrowRight" ? keys[(position + 1) % keys.length]
                      : event.key === "ArrowLeft" ? keys[(position + keys.length - 1) % keys.length]
                      : event.key === "Home" ? keys[0]
                      : event.key === "End" ? keys[keys.length - 1] : null;
                    if (next) {
                      event.preventDefault();
                      document.getElementById(`subject-tab-${next}`)?.focus();
                    }
                  }}
                  onClick={() => {
                    const next: SubjectLocation = key === "summary"
                      ? withSummarySection(active.tab === "summary" ? active.section : "profile", active.course)
                      : { tab: key, ...(active.course ? {course: active.course} : {}) };
                    void go(next);
                  }}
                  className={
                    selected
                      ? "shrink-0 rounded-lg bg-[var(--primary)] px-3 py-1.5 text-sm font-medium text-[var(--primary-foreground)]"
                      : "shrink-0 rounded-lg px-3 py-1.5 text-sm text-[var(--muted-foreground)] hover:bg-[var(--muted)] hover:text-[var(--foreground)]"
                  }
                  data-testid={tabTestIds[key]}
                >
                  {tabLabels[key]}
                </button>
              );
            })}
          </div>
        </nav>

        {msg && <div className="mt-2 rounded-lg bg-[var(--secondary)] px-3 py-2 text-sm text-[var(--secondary-foreground)]" role="status" data-testid="subject-message">{msg}</div>}

        <div className={`mt-4 ${active.tab === "materials" || active.tab === "study" ? "grid gap-4 lg:grid-cols-[auto_minmax(0,1fr)]" : ""}`}>
          {(active.tab === "materials" || active.tab === "study") && (
            <CourseOutline
              subjectId={subjectId}
              selected={active.course ?? null}
              onChange={selectCourse}
              onNodes={setCourseNodes}
            />
          )}
          <div className="min-w-0">
        {active.tab === "materials" && (
          <div id="subject-panel-materials" role="tabpanel" aria-labelledby="subject-tab-materials" data-testid="subject-panel-materials">
            <MaterialsWorkbench key={subjectId} subjectId={subjectId} courseFilter={courseFilter} courseNodes={courseNodes} />
          </div>
        )}

        {active.tab === "study" && (
          <div id="subject-panel-study" role="tabpanel" aria-labelledby="subject-tab-study" data-testid="subject-panel-study">
            <StudyIndexPanel key={subjectId} subjectId={subjectId} courseFilter={courseFilter} onChanged={() => void refresh(false)} />
          </div>
        )}

        {active.tab === "wrong" && (
          <div className="mt-4" id="subject-panel-wrong" role="tabpanel" aria-labelledby="subject-tab-wrong" data-testid="subject-panel-wrong">
            <WrongBookPanel
              subjectId={subjectId}
              entries={wrongs}
              status={wrongStatus}
              busy={busy}
              onStatus={setWrongStatus}
              onRecord={(entryId, correct) => void recordAttempt(entryId, correct)}
              onArchive={entryId => void archiveEntry(entryId)}
              onLinkChanged={() => void refresh(false)}
            />
          </div>
        )}

        {active.tab === "exam" && (
          <div className="mt-4 space-y-4" id="subject-panel-exam" role="tabpanel" aria-labelledby="subject-tab-exam" data-testid="subject-panel-exam">
            <LessonWorkspace subjectId={subjectId} onPointsChanged={() => void refresh(false)} />
            <details className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid="legacy-exam-results">
              <summary className="cursor-pointer text-sm font-medium">{t("subjectLessonSignals.legacyAllResults")}</summary>
              <p className="my-2 text-xs text-[var(--muted-foreground)]">{t("subjectLessonSignals.legacyHint")}</p>
              <ExamPointsPanel points={points} busy={busy} onConfirm={pointId => void confirmPoint(pointId)} readOnly />
            </details>
          </div>
        )}

        {active.tab === "summary" && (
          <div id="subject-panel-summary" role="tabpanel" aria-labelledby="subject-tab-summary" data-testid="subject-panel-summary">
            <SubjectSummaryPanel
              profile={profile}
              term={term}
              section={active.section ?? "profile"}
              busy={busy}
              dirty={profileDirty}
              onChange={(next) => {
                setProfile(next);
                setMsg("");
              }}
              onSave={() => void saveProfile()}
              onReview={(format) => void generateReviewPack(format)}
            />
          </div>
        )}
          </div>
        </div>
      </div>
    </div>
  );
}

function ExamPointDetect({ subjectId, onDone }: { subjectId: string; onDone: () => void }) {
  const { t } = useTranslation();
  const [transcript, setTranscript] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState("");
  const mounted = useRef(true);
  useSubjectDraft(
    { subjectId, kind: "legacy-exam", resourceId: "legacy-paste", baseVersion: null },
    Boolean(transcript.trim()),
    t("subjectUi.legacyExamDraft"),
  );
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const isCurrent = () => mounted.current;

  async function run() {
    if (!transcript.trim()) return;
    await detectExamPointsAction({
      request: apiFetch,
      isCurrent,
      subjectId,
      transcript,
      term: "",
      setBusy,
      onError: setResult,
      onSuccess: (_message, detected) => {
        setResult(t("subjectUi.examDetected", {count: detected}));
        setTranscript("");
        onDone();
      },
    });
  }

  return (
    <details className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-3 sm:p-4" data-testid="legacy-exam-detect">
      <summary className="cursor-pointer text-sm font-medium">{t("subjectUi.legacyExamTitle")}</summary>
      <div className="mt-1 text-xs text-[var(--muted-foreground)]">{t("subjectUi.legacyExamHint")}</div>
      <textarea
        value={transcript}
        onChange={(event) => setTranscript(event.target.value)}
        rows={4}
        placeholder={t("subjectUi.legacyExamPlaceholder")}
        className="mt-2 w-full rounded-md border border-[var(--border)] bg-transparent px-3 py-1.5 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
        data-testid="legacy-exam-text"
      />
      <button type="button" onClick={() => void run()} disabled={busy} className="mt-2 rounded-md border border-amber-500/60 px-4 py-1.5 text-sm text-amber-800 hover:bg-amber-500/10 disabled:opacity-50 dark:text-amber-200" data-testid="legacy-exam-detect-action">
        {busy ? t("subjectUi.detecting") : t("subjectUi.detect")}
      </button>
      {result && <div className="mt-2 text-sm text-amber-700 dark:text-amber-300">{result}</div>}
    </details>
  );
}
