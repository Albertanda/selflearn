"use client";

import {useState} from "react";
import type { FocusReview } from "@/lib/courseware-preview";
import {useTranslation} from "react-i18next";

export type CoursewareFigure = {
  figure_id: string;
  review_question?: string;
  focus_review?: FocusReview;
  relevance?: "non_instructional" | "instructional_or_unknown";
  revision: string;
  source_sha256: string;
  image_sha256: string | null;
  slide_id?: string | null;
  page: number;
  bbox: number[];
  kind: string;
  status: "pending" | "partial" | "reviewable" | "decorative";
  objects: {id:string; label:string; bbox:number[]}[];
  relations: {from:string; to:string; description:string; bbox:number[]; panel?:string}[];
  unverified_relations?:{description:string;reason:string;from_label?:string;to_label?:string}[];
  captions?: {quote:string;bbox:number[]}[];
  structure_evidence?: {text:string;uncertain:boolean;conflict?:boolean;object_id?:string;bbox:number[];source_sha256:string}[];
  values: {basis?:"printed"|"estimated"|"unspecified";label:string; value:string; unit:string; bbox:number[]}[];
  reading_evidence?: {legends:string[]; values:string[]; layout?:{kind:"column"|"image_caption";group:string;label:string;basis:"visual_layout"|"native_layout"}[]};
  relation_evidence?: {basis:"printed"|"native_structure"|"visual_inference";native_connection:boolean}[];
  legends?: {label:string;style:string;formula:string;axes:string;unit:string;domain:string;conditions:string}[];
  exercise_gaps?: string[];
  receipt_issue?: string;
  uncertainties: string[];
};

export function structureConflict(item:CoursewareFigure, id:string) {
  return item.structure_evidence?.some(s=>s.object_id===id && (s.conflict??s.uncertain));
}

export function relationText(item:CoursewareFigure, relation:CoursewareFigure["relations"][number], replacement?:string) {
  const label = (id:string) => item.objects.find(o=>o.id===id)?.label;
  const endpoints = [label(relation.from),label(relation.to)].filter(Boolean).join(" / ");
  return [relation.panel, endpoints, replacement || relation.description].filter(Boolean).join(" · ");
}

function layoutText(row:NonNullable<NonNullable<CoursewareFigure["reading_evidence"]>["layout"]>[number],zh:boolean) {
  if(row.kind==="image_caption") {
    const side=row.group==="left" ? (zh?"左图":"Left image") : (zh?"右图":"Right image");
    return (zh?"原件排版":"Source layout")+" · "+side+" · "+row.label;
  }
  return (zh?"按图区位置对应，待核":"Column placement, unverified")+" · "+row.group+" · "+row.label;
}

export function figureText(item: CoursewareFigure,includeCaptions=true,zh=true) {
  const conflictNote=zh?"模型读法与原生结构有冲突，待核 · ":"Model conflicts with the native structure · ";
  return [
    ...item.objects.map(o=>(structureConflict(item,o.id)?conflictNote:"")+o.label),
    ...item.relations.map(r => (structureConflict(item,r.from)||structureConflict(item,r.to)?conflictNote:"")+relationText(item,r)),
    ...(item.legends??[]).map(v=>[v.label,v.style,v.formula,v.axes,v.unit,v.domain,v.conditions].filter(Boolean).join(" · ")),
    ...item.values.map(r => [r.label,"·",(r.basis==="estimated"?"≈ ":"")+r.value,r.unit].filter(Boolean).join(" ")),
    ...(includeCaptions ? (item.captions??[]).map(c=>"“"+c.quote+"”") : []),
    ...(includeCaptions ? (item.reading_evidence?.layout??[]).map(row=>layoutText(row,zh)) : []),
    ...(includeCaptions ? (item.structure_evidence??[]).map(row=>
      (row.uncertain ? (zh?"原生结构与其他读法待核 · ":"Native structure conflict, review · ") : "")+row.text) : []),
  ].join("\n");
}

export default function CoursewareFigures({items, onViewOriginal, reviews, readingReviews, onReview, locked}: {
  items: CoursewareFigure[];
  readingReviews?: Record<string,{action:string;text:string}>;
  onReview?: (group:"legends"|"values", index:number, corrected?:string)=>void;
  locked?:boolean;
  reviews?: Record<string,{action:string;text:string}>;
  onViewOriginal?: (item:CoursewareFigure) => void;
}) {
  const {t, i18n} = useTranslation();
  const [edit,setEdit] = useState<{key:string; text:string}|null>(null);
  const zh=i18n.language.startsWith("zh");
  const reasons: Record<string,string> = {
    figure_receipt_duplicate_key: zh?"同一个图解字段出现了两次，无法确定应采用哪个值。":"A field appears twice; its intended value is ambiguous.",
    figure_receipt_truncated: zh?"图解回复在结束前中断，无法完整还原。":"The figure response ended before the data was complete.",
    figure_receipt_extra_text: zh?"图解数据前后夹带了说明文字或额外数据，未自动采用。":"The reply contains extra text or data outside the figure object.",
    figure_receipt_nested_fence: zh?"图解数据被多层代码围栏包裹，无法按约定读取。":"The response uses multiple nested code fences.",
    figure_receipt_invalid_json: zh?"图解数据的 JSON 格式有误，无法读取。":"The figure JSON is malformed.",
    figure_receipt_not_object: zh?"图解回复没有提供约定的数据对象。":"The response contains no figure object.",
    figure_receipt_too_large: zh?"图解回复超过单个回执的长度限制。":"The figure response exceeds the receipt length limit.",
    invalid_figure_receipt: zh?"图解回执格式不完整，暂时无法还原。":"The figure receipt is incomplete and could not be recovered.",
    unsupported_legend: zh?"图例、公式或曲线样式的对应不完整。":"The legend, formula or curve style could not be matched."
  };
  if (!items.length) return null;
  return <section aria-label={t("courseFigure.title")} className="space-y-2" data-testid="courseware-figures">
    {items.map(item => <article key={item.figure_id} className="min-w-0 rounded border p-2 text-sm">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span>{t("courseFigure.page", {page:item.page})} · {t("courseFigure.kind."+item.kind)} · {t("courseFigure.status."+item.status)}</span>
        {onViewOriginal && <button type="button" className="underline" onClick={()=>onViewOriginal(item)}>{t("courseFigure.original")}</button>}
      </div>
      {item.image_sha256 && <details className="mt-1">
        <summary>{zh ? "核对原图来源" : "Inspect image source"}</summary>
        <dl className="mt-1 space-y-1 break-all">
          <dt>{zh ? "裁图指纹（相同表示使用了同一张裁图）" : "Crop fingerprint (matches identify the same crop)"}</dt>
          <dd><code>{item.image_sha256}</code></dd>
          <dt>{zh ? "原件指纹" : "Source file fingerprint"}</dt>
          <dd><code>{item.source_sha256}</code></dd>
          <dt>{zh ? "原页区域（左、上、右、下）" : "Page region (left, top, right, bottom)"}</dt>
          <dd>{item.bbox.map(v => v.toFixed(3)).join(", ")}</dd>
        </dl>
      </details>}
      {figureText({...item,relations:[],legends:[],values:[]},false) && <div className="mt-2">
        {item.kind === "diagram" && <p className="text-sm text-muted-foreground">
          {zh ? "以下名称来自图像识别。名称里提到的相切、重合等关系仍须对照原图。"
            : "These object names come from image recognition. Check claims such as tangency or overlap against the source."}
        </p>}
        {item.objects.map(o=><p key={o.id} className="whitespace-pre-wrap break-words">{structureConflict(item,o.id)
          ? (zh?"模型读法与原生结构有冲突，待核 · ":"Model conflicts with the native structure · ") : ""}{o.label}</p>)}
      </div>}
      {(["legends","values"] as const).map(group=>(item[group]??[]).map((_,i)=>{
        const fragment = {...item,objects:[],relations:[],values:group==="values"?[item.values[i]]:[],
          legends:group==="legends"?[item.legends![i]]:[]};
        const basis=item.reading_evidence?.[group]?.[i];
        const key=item.revision+group+i;
        const review=readingReviews?.[group+":"+i];
        const reading=review?.text || figureText(fragment,false);
        return <div key={key} className="mt-2"><strong>{review?(zh?"人工核对":"Reviewed"):
          basis==="native_structure"?(zh?"原生图表序列已核实":"Verified chart series"):basis==="printed"?(zh?"原件明确标注":"Verified against the original"):
          (zh?"图例或数值对应待核":"Unverified legend or value")}</strong> · {reading}
          {onReview && <div className="flex flex-wrap gap-3">
            {!review && <button type="button" disabled={locked} className="underline" onClick={()=>onReview(group,i)}>{zh?"确认此项":"Confirm reading"}</button>}
            <button type="button" disabled={locked} className="underline" onClick={()=>setEdit({key,text:reading})}>{zh?"更正此项":"Correct reading"}</button>
          </div>}
          {onReview && edit?.key===key && <div>
            <textarea aria-label={zh?"核对后的读法":"Corrected reading"} value={edit.text} maxLength={16384} className="w-full rounded border" onChange={e=>setEdit({key,text:e.target.value})}/>
            <button type="button" className="underline" disabled={locked || !edit.text.trim()} onClick={()=>onReview(group,i,edit.text.trim())}>{zh?"保存更正":"Save correction"}</button>
            <button type="button" className="ml-3 underline" onClick={()=>setEdit(null)}>{zh?"收起":"Close"}</button>
          </div>}
        </div>;
      }))}
      {item.relations.map((r,i)=><p key={i}>{reviews?.[i]?(zh?"人工核对":"Reviewed"):item.relation_evidence?.[i]?.basis==="printed"?(zh?"原件明确标注":"Printed"):
        item.relation_evidence?.[i]?.basis==="native_structure"?(zh?"原生连接已验证":"Verified connector"):(zh?"模型读法，待核对":"Model reading, unverified")} · {(structureConflict(item,r.from)||structureConflict(item,r.to)) &&
          (zh?"模型读法与原生结构有冲突，待核 · ":"Model conflicts with the native structure · ")}{relationText(item, r,reviews?.[i]?.text)}</p>)}
      {item.structure_evidence?.map((row,i)=><p key={i} className="mt-2">
        <strong>{row.uncertain ? (zh?"原生结构与其他读法待核":"Native structure conflict, review") : (zh?"原生结构":"Native structure")}</strong>
        {" · "}{row.text}
      </p>)}
      {item.reading_evidence?.layout?.map((row,i)=><p key={i}>{layoutText(row,zh)}</p>)}
      {item.exercise_gaps?.map(g=><p key={g} className="text-amber-800">{zh?"题目所问的特征尚未核实":"Exercise feature still unverified"} · {zh?({intersections:"交点",zeros:"零点",monotonic_intervals:"单调区间"} as Record<string,string>)[g]:g}</p>)}
      {Boolean(item.captions?.length)&&<div><strong>{t("courseFigure.caption")}</strong>{item.captions?.map((c,i)=><blockquote key={i}>{c.quote}</blockquote>)}</div>}
      {Boolean(item.unverified_relations?.length)&&<details><summary>{t("courseFigure.unverifiedRelations")}</summary>
        <ul className="list-disc ps-5">{item.unverified_relations?.map((r,i)=><li key={i}>{[r.from_label,r.to_label,r.description].filter(Boolean).join(" · ")}</li>)}</ul></details>}
      {item.uncertainties.length>0 && <ul className="mt-2 list-disc ps-5 text-amber-800 dark:text-amber-300">
        {item.uncertainties.map((line,index)=><li key={index}>{line==="invalid_figure_receipt"&&item.receipt_issue&&reasons[item.receipt_issue]
          ? reasons[item.receipt_issue] : t("courseFigure.issue."+line,{defaultValue:reasons[line]||line})}</li>)}
      </ul>}
    </article>)}
  </section>;
}
