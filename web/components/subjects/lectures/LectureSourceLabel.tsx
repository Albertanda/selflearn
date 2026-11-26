"use client";

import {useTranslation} from "react-i18next";

export type LectureSourceDisplay = {lecture_title: string; recording_name: string | null};

function clock(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export default function LectureSourceLabel({source, time}: {
  source?: LectureSourceDisplay | null;
  time?: {start_ms: number; end_ms: number} | null;
}) {
  const {t} = useTranslation();
  if (!source && !time) return null;
  return <span className="break-words" data-testid="lecture-source-label">
    {source && t("subjectWorkbench.evidenceLecture", {title: source.lecture_title})}
    {source?.recording_name && ` · ${t("subjectWorkbench.evidenceRecording", {name: source.recording_name})}`}
    {time && ` · ${t("subjectWorkbench.evidenceTimeRange", {start: clock(time.start_ms), end: clock(time.end_ms)})}`}
  </span>;
}
