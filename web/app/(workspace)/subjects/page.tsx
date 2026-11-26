"use client";

import { subjectMaterialLabel, knowledgeStatusLabel } from "@/lib/localize-ui";
import { subjectHref } from "@/lib/subject-ui-navigation";

import { useEffect, useRef, useState } from "react";
import Link from "next/link";
import { useTranslation } from "react-i18next";

import { apiFetch } from "@/lib/api";
import {
  createSubjectAction,
  deleteSubjectAction,
  loadSubjectsView,
} from "@/lib/subject-results";

type Subject = {
  id: string;
  name: string;
  description: string;
  term: string;
  created_at: number;
};

type KbStatus = {
  status: string;
  progress?: { percent?: number; message?: string };
};

type KnowledgeRecord = {
  kb_name: string;
  type: string;
  documents: number;
  status: KbStatus;
};

export default function SubjectsPage() {
  const { t } = useTranslation();
  const [subjects, setSubjects] = useState<Subject[]>([]);
  const [knowledge, setKnowledge] = useState<Record<string, KnowledgeRecord[]>>({});
  const [name, setName] = useState("");
  const [term, setTerm] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState("");
  const mounted = useRef(true);
  const loadGeneration = useRef(0);
  const isCurrent = () => mounted.current;

  async function load(notify: boolean) {
    const generation = ++loadGeneration.current;
    const view = await loadSubjectsView({
      request: apiFetch,
      isCurrent: () => mounted.current && generation === loadGeneration.current,
      notify,
      onError: setMsg,
      onLoaded: (loaded) => {
        const rows = loaded.subjects as unknown as Subject[];
        setSubjects(rows);
        setKnowledge((previous) => {
          const next: Record<string, KnowledgeRecord[]> = {};
          for (const subject of rows) {
            next[subject.id] =
              (loaded.knowledge[subject.id] as unknown as
                | KnowledgeRecord[]
                | undefined) ?? previous[subject.id] ?? [];
          }
          return next;
        });
      },
    });
    return view?.knowledge ?? {};
  }
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });

  useEffect(() => {
    mounted.current = true;
    void loadRef.current(true);
    const timer = setInterval(() => void loadRef.current(false), 5000);
    return () => {
      mounted.current = false;
      loadGeneration.current += 1;
      clearInterval(timer);
    };
  }, []);

  async function createSubject(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    await createSubjectAction({
      request: apiFetch,
      isCurrent,
      name,
      term,
      setBusy,
      onError: setMsg,
      onSuccess: () => {
        setMsg(t("subjectUi.subjectCreated"));
        void loadRef.current(false);
      },
      clearInputs: () => {
        setName("");
        setTerm("");
      },
    });
  }

  async function deleteSubject(id: string) {
    if (!window.confirm(t("subjectUi.deleteSubjectConfirm", {name: subjects.find(row => row.id === id)?.name ?? id}))) return;
    await deleteSubjectAction({
      request: apiFetch,
      isCurrent,
      subjectId: id,
      setBusy,
      onError: setMsg,
      onSuccess: () => {
        setMsg(t("subjectUi.subjectDeleted"));
        void loadRef.current(false);
      },
    });
  }

  return (
    <div className="h-full overflow-y-auto [scrollbar-gutter:stable]" data-testid="subjects-list">
      <div className="mx-auto max-w-5xl px-6 py-10">
      <h1 className="text-2xl font-semibold">{t("subjectUi.subjectsTitle")}</h1>
      <p className="mt-1 text-sm text-[var(--muted-foreground)]">{t("subjectUi.subjectsIntro")}</p>

      <form onSubmit={createSubject} className="mt-6 flex flex-wrap gap-3 rounded-xl border border-[var(--border)] bg-[var(--card)] p-4">
        <input
          className="min-w-0 max-w-full rounded-md border border-[var(--border)] bg-transparent px-3 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          placeholder={t("subjectUi.subjectNamePlaceholder")}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <input
          className="min-w-0 max-w-full rounded-md border border-[var(--border)] bg-transparent px-3 py-1.5 text-sm outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          placeholder={t("subjectUi.subjectTermPlaceholder")}
          value={term}
          onChange={(e) => setTerm(e.target.value)}
        />
        <button
          className="rounded-md bg-[var(--primary)] px-4 py-1.5 text-sm text-[var(--primary-foreground)] disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          type="submit"
          disabled={busy}
        >
          {busy ? t("subjectUi.creatingSubject") : t("subjectUi.createSubject")}
        </button>
        {msg && <span className="self-center text-sm text-amber-700 dark:text-amber-300" role="status">{msg}</span>}
      </form>

      <div className="mt-6 space-y-4">
        {subjects.map((s) => (
          <div key={s.id} className="rounded-xl border border-[var(--border)] bg-[var(--card)] p-4">
            <div className="flex flex-col gap-3 sm:flex-row sm:flex-wrap sm:items-start sm:justify-between">
              <div className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                <Link href={subjectHref(s.id, { tab: "materials" })} className="font-semibold text-[var(--primary)] hover:underline">
                  {s.name}
                </Link>
                {s.term && <span className="ml-2 text-sm text-[var(--muted-foreground)]">{s.term}</span>}
                <span className="ml-2 text-xs text-[var(--muted-foreground)]">{t("Subject ID")}: {s.id}</span>
              </div>
              <div className="flex shrink-0 flex-wrap gap-2">
                <Link
                  href={subjectHref(s.id, { tab: "materials" })}
                  className="rounded-md bg-[var(--primary)] px-3 py-1 text-sm text-[var(--primary-foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  data-testid="subject-upload-link"
                >
                  {t("Upload material")}
                </Link>
                <Link
                  href={subjectHref(s.id, { tab: "materials" })}
                  className="rounded-md border border-[var(--border)] px-3 py-1 text-sm hover:bg-[var(--muted)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  data-testid="subject-detail-link"
                >
                  {t("Subject details")}
                </Link>
                <button
                  className="rounded-md bg-[var(--destructive)] px-3 py-1 text-sm text-[var(--destructive-foreground)] disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  onClick={() => deleteSubject(s.id)}
                  disabled={busy}
                >
                  {busy ? t("Processing…") : t("Delete")}
                </button>
              </div>
            </div>
            <div className="mt-3 space-y-1 text-sm">
              {(knowledge[s.id] ?? []).length === 0 && (
                <div className="text-[var(--muted-foreground)]">{t("subjectUi.noKnowledgeBases")}</div>
              )}
              {(knowledge[s.id] ?? []).map((kb) => (
                <div key={kb.kb_name} className="flex flex-wrap items-center gap-2 rounded-lg bg-[var(--muted)] px-3 py-1.5">
                  <span className="rounded-full bg-[var(--primary)]/15 px-1.5 py-0.5 text-xs text-[var(--primary)]">
                    {subjectMaterialLabel(kb.type, t)}
                  </span>
                  <span className="min-w-0 break-all font-mono text-xs">{kb.kb_name}</span>
                  <span className="text-xs text-[var(--muted-foreground)]">{t("Documents: {{count}}", { count: kb.documents })}</span>
                  <span
                    className={
                      kb.status?.status === "ready"
                        ? "text-xs text-emerald-700 dark:text-emerald-300"
                        : "text-xs text-amber-700 dark:text-amber-300"
                    }
                  >
                    {knowledgeStatusLabel(kb.status?.status, t)}
                    {kb.status?.progress?.percent != null
                      ? ` ${kb.status.progress.percent}%`
                      : ""}
                  </span>
                </div>
              ))}
            </div>
          </div>
        ))}
        {subjects.length === 0 && (
          <div className="rounded-xl border border-dashed border-[var(--border)] bg-[var(--card)] p-8 text-center text-sm text-[var(--muted-foreground)]">
            {t("subjectUi.noSubjects")}
          </div>
        )}
      </div>
    </div>
    </div>
  );
}
