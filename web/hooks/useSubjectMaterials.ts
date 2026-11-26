"use client";

import { useCallback, useEffect, useRef, useState } from "react";

import { apiFetch } from "@/lib/api";
import { SubjectActionError } from "@/lib/subject-results";
import {
  JobView,
  MaterialItemView,
  MaterialKind,
  MaterialPublication,
  MaterialView,
  SUBJECT_META_CHANGED_EVENT,
  SubjectWorkbenchClient,
} from "@/lib/subject-workbench";

export type SubjectWorkbenchState = {
  client: SubjectWorkbenchClient;
  subject: { id: string; name: string; term: string; description: string } | null;
  materials: MaterialView[];
  publications: Record<string, MaterialPublication | null>;
  items: MaterialItemView[];
  jobs: JobView[];
  revision: string;
  metaRevision: string;
  nextCursor: string | null;
  jobsNextCursor: string | null;
  loading: boolean;
  error: string;
  kind: MaterialKind | "";
  setKind: (kind: MaterialKind | "") => void;
  setError: (message: string) => void;
  reload: (notify?: boolean) => Promise<void>;
  loadMore: () => Promise<void>;
  loadMoreJobs: () => Promise<void>;
};

function messageOf(error: unknown): string {
  if (error instanceof SubjectActionError) return error.message;
  if (error instanceof Error && error.message) return error.message;
  return "加载材料时发生错误，请重试。";
}

export function useSubjectMaterials(subjectId: string): SubjectWorkbenchState {
  const clientRef = useRef(new SubjectWorkbenchClient(apiFetch, subjectId));
  if (clientRef.current.subjectId !== subjectId) {
    clientRef.current = new SubjectWorkbenchClient(apiFetch, subjectId);
  }
  const client = clientRef.current;
  const mounted = useRef(true);
  const generation = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);
  const [subject, setSubject] = useState<SubjectWorkbenchState["subject"]>(null);
  const [materials, setMaterials] = useState<MaterialView[]>([]);
  const [publications, setPublications] = useState<Record<string, MaterialPublication | null>>({});
  const [items, setItems] = useState<MaterialItemView[]>([]);
  const [jobs, setJobs] = useState<JobView[]>([]);
  const [revision, setRevision] = useState("");
  const [metaRevision, setMetaRevision] = useState("");
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [jobsNextCursor, setJobsNextCursor] = useState<string | null>(null);
  const materialWindow = useRef(100);
  const jobWindow = useRef(100);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [kind, setKindState] = useState<MaterialKind | "">("");

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      generation.current += 1;
      abortRef.current?.abort();
      if (timerRef.current) clearInterval(timerRef.current);
    };
  }, []);

  const loadPage = useCallback(
    async (cursor: string | null, replace: boolean, notify: boolean) => {
      const ticket = ++generation.current;
      abortRef.current?.abort();
      const controller = new AbortController();
      abortRef.current = controller;
      if (replace) setLoading(true);
      try {
        const [info, page, jobPage, itemPage] = await Promise.all([
          replace ? client.getSubject(controller.signal) : Promise.resolve(null),
          client.listMaterials({
            kind: kind || undefined,
            cursor,
            limit: 100,
            includePublications: true,
            signal: controller.signal,
          }),
          Promise.all([
            client.listJobs("retrieval_index", {signal: controller.signal}),
            client.listJobs("document_prepare", {signal: controller.signal}),
          ]).then(([retrieval, prepare]) => ({
            ...retrieval,
            items: [...prepare.items, ...retrieval.items].sort((a, b) => String(b.created_at).localeCompare(String(a.created_at))),
          })),
          client.listMaterialItems(controller.signal),
        ]);
        while (page.next_cursor && page.items.length < materialWindow.current) {
          const more = await client.listMaterials({kind: kind || undefined, cursor: page.next_cursor, limit: 100, includePublications: true, signal: controller.signal});
          page.items.push(...more.items);
          page.publications = {...page.publications, ...more.publications};
          page.next_cursor = more.next_cursor;
          page.revision = more.revision;
        }
        while (jobPage.next_cursor && jobPage.items.length < jobWindow.current) {
          const more = await client.listJobs("retrieval_index", {cursor: jobPage.next_cursor, signal: controller.signal});
          jobPage.items.push(...more.items);
          jobPage.next_cursor = more.next_cursor;
        }
        if (!mounted.current || ticket !== generation.current) return;
        if (info) setSubject(info.subject);
        setRevision(page.revision);
        setMetaRevision(page.meta_revision || info?.meta_revision || itemPage.revision);
        setNextCursor(page.next_cursor);
        setMaterials((previous) => (replace ? page.items : [...previous, ...page.items]));
        setPublications(previous => replace ? page.publications ?? {} : {...previous, ...page.publications});
        setItems(itemPage.items);
        setJobs(jobPage.items);
        setJobsNextCursor(jobPage.next_cursor);
        if (notify) setError("");
      } catch (failure) {
        if (!mounted.current || ticket !== generation.current) return;
        if (failure instanceof DOMException && failure.name === "AbortError") return;
        setError(messageOf(failure));
      } finally {
        if (mounted.current && ticket === generation.current) setLoading(false);
      }
    },
    [client, kind],
  );

  const reload = useCallback(
    async (notify = false) => {
      await loadPage(null, true, notify);
    },
    [loadPage],
  );

  const loadMore = useCallback(async () => {
    if (!nextCursor) return;
    materialWindow.current += 100;
    await loadPage(null, true, false);
  }, [loadPage, nextCursor]);

  const loadMoreJobs = useCallback(async () => {
    if (!jobsNextCursor) return;
    jobWindow.current += 100;
    await loadPage(null, true, false);
  }, [loadPage, jobsNextCursor]);

  const setKind = useCallback((next: MaterialKind | "") => {
    setKindState(next);
    materialWindow.current = 100;
  }, []);

  useEffect(() => {
    setMaterials([]);
    setPublications({});
    setItems([]);
    setJobs([]);
    setSubject(null);
    setRevision("");
    setMetaRevision("");
    setNextCursor(null);
    setError("");
    void loadPage(null, true, true);
  }, [loadPage, subjectId]);

  useEffect(() => {
    if (!metaRevision) return;
    window.dispatchEvent(new Event(SUBJECT_META_CHANGED_EVENT));
  }, [metaRevision]);

  useEffect(() => {
    if (timerRef.current) clearInterval(timerRef.current);
    timerRef.current = null;
    const active = jobs.some((job) => job.status === "queued" || job.status === "running");
    if (!active) return;
    timerRef.current = setInterval(() => {
      if (mounted.current) void loadPage(null, true, false);
    }, 3000);
    return () => {
      if (timerRef.current) clearInterval(timerRef.current);
      timerRef.current = null;
    };
  }, [jobs, loadPage]);

  return {
    client,
    subject,
    materials,
    publications,
    items,
    jobs,
    revision,
    metaRevision,
    nextCursor,
    jobsNextCursor,
    loading,
    error,
    kind,
    setKind,
    setError,
    reload,
    loadMore,
    loadMoreJobs,
  };
}
