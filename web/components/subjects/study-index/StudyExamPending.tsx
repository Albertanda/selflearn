"use client";

import { useTranslation } from "react-i18next";

import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import type { StudyExamPendingHint, SubjectWorkbenchClient } from "@/lib/subject-workbench";

export default function StudyExamPending({ client, hints }: {
  client: SubjectWorkbenchClient;
  hints?: StudyExamPendingHint[];
}) {
  const { i18n } = useTranslation();
  if (!hints || hints.length === 0) return null;

  const zh = i18n.language.startsWith("zh");
  return (
    <details
      className="rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-900 dark:text-amber-100"
      data-testid="study-exam-pending"
    >
      <summary className="cursor-pointer font-medium">
        {zh ? "试卷有 " + hints.length + " 条内容待核对" : hints.length + " exam readings need review"}
      </summary>
      <p className="mt-2">
        {zh ? "以下读法供对照原件，暂不能作为标准答案。"
          : "Compare these readings with the original pages before relying on them as answers."}
      </p>
      <ul className="mt-2 space-y-2">
        {hints.map((hint, index) => {
          const original = client.fileUrl(hint.material_id) +
            "?expected_source_sha256=" + encodeURIComponent(hint.source_sha256) + "#page=" + hint.page;
          return (
            <li key={hint.scope_id + "/" + (hint.row_id ?? hint.layout_block_id ?? index)}
              className="border-t border-amber-500/25 pt-2">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <a href={original} target="_blank" rel="noreferrer" className="underline">
                  {hint.filename} · {zh ? "第 " + hint.page + " 页原件" : "original page " + hint.page}
                </a>
                {hint.precision !== "page" && (
                  <span>{zh ? "原件位置请以页面为准" : "Check the position on the original page"}</span>
                )}
              </div>
              {hint.text && (
                <div className="mt-1 overflow-x-auto">
                  <SubjectTextRenderer content={hint.text} variant="compact" />
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </details>
  );
}
