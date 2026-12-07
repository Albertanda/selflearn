"use client";

import {useTranslation} from "react-i18next";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import type {RecoveredPageReadings} from "@/lib/subject-workbench";

export default function RecoveredReadings({result,selected,disabled,onAdopt}: {
  result: RecoveredPageReadings; selected?: string|null; disabled: boolean; onAdopt:(id:string)=>void;
}) {
  const {i18n} = useTranslation();
  const zh = i18n.language.startsWith("zh");
  return <section className="my-2 min-w-0 space-y-2 text-sm" data-testid="recovered-readings">
    {result.additions.length > 0 && <div>
      <p className="text-xs opacity-70">{zh ? "草稿补全 · 两种来源一致，仍需核对上下文" : "Draft additions supported by two sources. Check surrounding context."}</p>
      <SubjectTextRenderer content={result.additions.join("\n\n")} variant="compact"/>
      {result.merge_id && <button type="button" disabled={disabled} className="mt-1 rounded border px-2 py-1 text-xs"
        onClick={()=>onAdopt(result.merge_id!)}>
        {zh ? "仅采用这些补全片段" : "Use these additions only"}
      </button>}
    </div>}
    {result.readings.map(row=><details key={row.candidate_id} className="rounded border p-2">
      <summary className="cursor-pointer">{zh ? "第 " + result.page + " 页" : "Page " + result.page}
        {" · "}{row.source.kind !== "page_image" ? (zh ? "版面解析" : "Layout recognition") : (zh ? "页图照录" : "Page transcription")}
        {" · "}{row.source.model}</summary>
      {row.blocked && <p className="my-1 text-xs text-amber-700">{({
        empty_receipt: zh ? "这份回执没有正文，可对照原页。" : "This receipt has no text. Check the original page.",
        page_marker: zh ? "仅识别到页码。" : "Only a page number was recovered.",
        heading_only: zh ? "仅识别到题号或步骤标题。" : "Only a question or step heading was recovered.",
        needs_edit: zh ? "此结果仍需编辑核对。" : "This reading still needs editing."
      } as Record<string,string>)[row.status ?? "needs_edit"]}</p>}
      <SubjectTextRenderer content={row.text} variant="compact"/>
      <button type="button" disabled={disabled || row.blocked || selected === row.candidate_id}
        onClick={()=>onAdopt(row.candidate_id)} className="mt-1 rounded border px-2 py-1 text-xs">
        {selected === row.candidate_id ? (zh ? "已采用" : "Adopted") : (zh ? "采用此页正文" : "Use this version for this page")}
      </button>
    </details>)}
  </section>;
}

