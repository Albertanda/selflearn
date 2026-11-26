"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { useTranslation } from "react-i18next";
import { useSearchParams } from "next/navigation";

import { lockBodyScroll } from "@/lib/body-scroll-lock";

import {
  DraftMeta,
  DraftOwner,
  DraftScope,
  draftMatchesScope,
  draftKey,
  makeDraftMeta,
} from "@/lib/subject-ui-state";

type SubjectUiContextValue = {
  subjectId: string;
  dirty: DraftMeta[];
  hasDirty: boolean;
  setDraft: (owner: DraftOwner, dirty: boolean, label: string) => void;
  clearDraft: (key: string) => void;
  clearAllDrafts: () => void;
  requestLeave: (scope?: DraftScope) => Promise<boolean>;
  memoryRef: React.MutableRefObject<Map<string, unknown>>;
};

const SubjectUiContext = createContext<SubjectUiContextValue | null>(null);

export function useSubjectUi(): SubjectUiContextValue {
  const value = useContext(SubjectUiContext);
  if (!value) throw new Error("useSubjectUi must be used inside SubjectUiProvider");
  return value;
}

export function SubjectUiProvider({
  subjectId,
  children,
}: {
  subjectId: string;
  children: React.ReactNode;
}) {
  const { t } = useTranslation();
  const search = useSearchParams().toString();
  const [dirty, setDirty] = useState<Record<string, DraftMeta>>({});
  const dirtyRef = useRef<Record<string, DraftMeta>>({});
  const memoryRef = useRef<Map<string, unknown>>(new Map());
  const [leaveOpen, setLeaveOpen] = useState(false);
  const pendingResolve = useRef<{ resolve: (allowed: boolean) => void; keys: string[] } | null>(null);
  const [pendingKeys, setPendingKeys] = useState<string[]>([]);
  const dialogRef = useRef<HTMLDivElement | null>(null);

  const syncDirty = useCallback((next: Record<string, DraftMeta>) => {
    dirtyRef.current = next;
    setDirty(next);
  }, []);

  const setDraft = useCallback((owner: DraftOwner, isDirty: boolean, label: string) => {
    if (owner.subjectId !== subjectId) return;
    const key = draftKey(owner);
    const current = dirtyRef.current;
    if (!isDirty) {
      if (!(key in current)) return;
      const next = { ...current };
      delete next[key];
      syncDirty(next);
      return;
    }
    syncDirty({ ...current, [key]: makeDraftMeta(owner, label) });
  }, [subjectId, syncDirty]);

  const clearDraft = useCallback((key: string) => {
    const current = dirtyRef.current;
    if (!(key in current)) return;
    const next = { ...current };
    delete next[key];
    syncDirty(next);
  }, [syncDirty]);

  const clearAllDrafts = useCallback(() => {
    syncDirty({});
  }, [syncDirty]);

  const resolveLeave = useCallback((allowed: boolean) => {
    const pending = pendingResolve.current;
    pendingResolve.current = null;
    setLeaveOpen(false);
    if (allowed && pending) {
      const next = { ...dirtyRef.current };
      for (const key of pending.keys) delete next[key];
      syncDirty(next);
    }
    pending?.resolve(allowed);
  }, [syncDirty]);

  const requestLeave = useCallback((scope?: DraftScope): Promise<boolean> => {
    const keys = Object.values(dirtyRef.current).filter(row => draftMatchesScope(row, scope)).map(row => row.key);
    if (keys.length === 0) return Promise.resolve(true);
    if (pendingResolve.current) return Promise.resolve(false);
    return new Promise<boolean>((resolve) => {
      pendingResolve.current = { resolve, keys };
      setPendingKeys(keys);
      setLeaveOpen(true);
    });
  }, []);

  useLayoutEffect(() => {
    const hasDirty = Object.keys(dirty).length > 0;
    if (!hasDirty) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);

  useEffect(() => () => {
    pendingResolve.current?.resolve(false);
    pendingResolve.current = null;
  }, []);

  // Keep memory bounded; a page can never accumulate drafts for more than the
  // current subject because the provider is keyed by subjectId.
  const dirtyRows = useMemo(() => Object.values(dirty).sort((a, b) => a.key.localeCompare(b.key)), [dirty]);
  const value = useMemo<SubjectUiContextValue>(() => ({
    subjectId,
    dirty: dirtyRows,
    hasDirty: dirtyRows.length > 0,
    setDraft,
    clearDraft,
    clearAllDrafts,
    requestLeave,
    memoryRef,
  }), [clearAllDrafts, clearDraft, dirtyRows, requestLeave, setDraft, subjectId]);

  const labels = dirtyRows.filter(row => pendingKeys.includes(row.key)).map(row => row.label).filter(Boolean);

  // Guard links outside the subject shell as well as its own tab buttons.
  // Replay the same anchor after consent, leaving Next Link in control.
  useEffect(() => {
    const click = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      const anchor = event.target instanceof Element ? event.target.closest<HTMLAnchorElement>("a[href]") : null;
      if (!anchor || anchor.hasAttribute("download") || (anchor.target && anchor.target !== "_self")) return;
      const next = new URL(anchor.href, window.location.href);
      if (next.origin !== window.location.origin || !["http:", "https:"].includes(next.protocol)) return;
      // API file links use Content-Disposition rather than a download attr.
      // They are not SPA navigation and must not disarm an unrelated editor.
      if (next.pathname.startsWith("/api/")) return;
      if (next.pathname === window.location.pathname && next.search === window.location.search) return;
      if (!Object.keys(dirtyRef.current).length) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      void requestLeave().then(allowed => { if (allowed && anchor.isConnected) anchor.click(); });
    };
    document.addEventListener("click", click, true);
    return () => document.removeEventListener("click", click, true);
  }, [requestLeave]);

  // A tab-only traversal stays inside the page and uses its existing guard.
  // Cross-route popstate must be caught before Next unmounts this provider.
  // Read navigation's entry index when available; do not patch history/router.
  type Entry = { href: string; state: unknown; index: number | null };
  const committed = useRef<Entry | null>(null);
  const traversal = useRef<{ target: Entry; delta: number | null; restored: boolean } | null>(null);
  const permitTraversal = useRef<string | null>(null);
  const currentEntry = useCallback((): Entry => {
    const navigation = (window as Window & { navigation?: { currentEntry?: { index: number } } }).navigation;
    return { href: window.location.href, state: window.history.state, index: navigation?.currentEntry?.index ?? null };
  }, []);
  useLayoutEffect(() => {
    if (!traversal.current) committed.current = currentEntry();
  }, [search, subjectId, currentEntry]);
  useEffect(() => {
    const pop = (event: PopStateEvent) => {
      const now = currentEntry();
      if (permitTraversal.current === now.href) {
        permitTraversal.current = null;
        return;
      }
      const pending = traversal.current;
      if (pending && !pending.restored && committed.current?.href === now.href) {
        event.stopImmediatePropagation();
        pending.restored = true;
        void requestLeave().then(allowed => {
          traversal.current = null;
          if (!allowed) return;
          permitTraversal.current = pending.target.href;
          if (pending.delta !== null) window.history.go(-pending.delta);
          else window.history.back();
        });
        return;
      }
      const previous = committed.current;
      if (!previous || new URL(now.href).pathname === new URL(previous.href).pathname
          || !Object.keys(dirtyRef.current).length) return;
      event.stopImmediatePropagation();
      if (traversal.current) return;
      const distance = previous.index !== null && now.index !== null ? previous.index - now.index : null;
      const delta = distance === 0 ? null : distance;
      traversal.current = { target: now, delta, restored: false };
      if (delta !== null && delta !== 0) window.history.go(delta);
      else {
        // Older browsers cannot expose traversal direction. Keep the editor
        // and its draft by restoring this URL; the target remains behind it.
        window.history.pushState(previous.state, "", previous.href);
        window.dispatchEvent(new PopStateEvent("popstate", { state: previous.state }));
      }
    };
    const bridge = (window as Window & {
      __selflearnSubjectHistory?: { onPopState: ((event: PopStateEvent) => void) | null };
    }).__selflearnSubjectHistory;
    if (bridge) {
      bridge.onPopState = pop;
      return () => { if (bridge.onPopState === pop) bridge.onPopState = null; };
    }
    window.addEventListener("popstate", pop, true);
    return () => window.removeEventListener("popstate", pop, true);
  }, [currentEntry, requestLeave]);

  useEffect(() => {
    if (!leaveOpen) return;
    const releaseScroll = lockBodyScroll();
    const previousFocus = document.activeElement as HTMLElement | null;
    const timer = window.setTimeout(() => {
      document.querySelector<HTMLElement>("[data-subject-leave-continue]")?.focus();
    }, 0);
    const keydown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopImmediatePropagation();
        resolveLeave(false);
        return;
      }
      if (event.key !== "Tab") return;
      event.stopImmediatePropagation();
      const buttons = Array.from(dialogRef.current?.querySelectorAll<HTMLElement>("button:not([disabled])") ?? []);
      if (buttons.length === 0) return;
      const first = buttons[0];
      const last = buttons[buttons.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    window.addEventListener("keydown", keydown, true);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("keydown", keydown, true);
      releaseScroll();
      if (previousFocus && document.contains(previousFocus)) previousFocus.focus();
    };
  }, [leaveOpen, resolveLeave]);

  return (
    <SubjectUiContext.Provider value={value}>
      {children}
      {leaveOpen && (
        <div
          className="fixed inset-0 z-[70] flex items-center justify-center bg-[var(--overlay)] p-4 backdrop-blur-sm"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) resolveLeave(false);
          }}
        >
          <div
            ref={dialogRef}
            role="dialog"
            aria-modal="true"
            aria-labelledby="subject-leave-title"
            className="w-full max-w-lg rounded-2xl border border-[var(--border)] bg-[var(--card)] p-5 text-[var(--card-foreground)] shadow-2xl"
            data-testid="subject-draft-leave-dialog"
            onMouseDown={(event) => event.stopPropagation()}
          >
            <h2 id="subject-leave-title" className="text-base font-semibold">{t("subjectUi.leaveTitle")}</h2>
            <p className="mt-2 text-sm text-[var(--muted-foreground)]">{t("subjectUi.leaveBody")}</p>
            {labels.length > 0 && (
              <ul className="mt-2 list-inside list-disc text-xs text-[var(--muted-foreground)]">
                {labels.slice(0, 8).map((label, index) => <li key={`${label}:${index}`}>{label}</li>)}
              </ul>
            )}
            <div className="mt-4 flex flex-wrap justify-end gap-2">
              <button
                type="button"
                data-subject-leave-continue
                onClick={() => resolveLeave(false)}
                className="rounded-lg border border-[var(--border)] px-4 py-2 text-sm"
                data-testid="subject-draft-continue"
              >
                {t("subjectUi.leaveContinue")}
              </button>
              <button
                type="button"
                onClick={() => resolveLeave(true)}
                className="rounded-lg bg-[var(--destructive)] px-4 py-2 text-sm text-[var(--destructive-foreground)]"
                data-testid="subject-draft-discard"
              >
                {t("subjectUi.leaveDiscard")}
              </button>
            </div>
          </div>
        </div>
      )}
    </SubjectUiContext.Provider>
  );
}
