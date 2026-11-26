"use client";

import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

import { useSubjectUi } from "@/components/subjects/SubjectUiContext";
import { DraftOwner, draftKey, memoryKey } from "@/lib/subject-ui-state";

/** Register one editor/draft owner while it is dirty; cleanup never leaks scope. */
export function useSubjectDraft(owner: DraftOwner, dirty: boolean, label: string): void {
  const { setDraft } = useSubjectUi();
  const key = draftKey(owner);
  useLayoutEffect(() => {
    setDraft(owner, dirty, label);
    return () => setDraft(owner, false, label);
    // The key contains every identity field; the object itself is recreated
    // on each render and must not retrigger registration.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, dirty, label, setDraft]);
}

/** Page-local memory scoped by subject; unmounting a tab does not clear it. */
export function useSubjectMemory<T>(
  key: string,
  initial: T,
): [T, (next: T | ((previous: T) => T)) => void] {
  const { subjectId, memoryRef } = useSubjectUi();
  const storageKey = memoryKey(subjectId, key);
  const [value, setValue] = useState<T>(initial);
  const hydrated = useRef(false);
  useEffect(() => {
    if (hydrated.current) return;
    hydrated.current = true;
    if (memoryRef.current.has(storageKey)) {
      setValue(memoryRef.current.get(storageKey) as T);
    }
  }, [memoryRef, storageKey]);
  const update = useCallback((next: T | ((previous: T) => T)) => {
    setValue(previous => {
      const resolved = typeof next === "function"
        ? (next as (previous: T) => T)(previous)
        : next;
      memoryRef.current.set(storageKey, resolved);
      return resolved;
    });
  }, [memoryRef, storageKey]);
  return [value, update];
}
