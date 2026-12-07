"use client";

import {useEffect, useState} from "react";
import {useTranslation} from "react-i18next";
import {relationText, structureConflict, type CoursewareFigure} from "./CoursewareFigures";
import type {PageDetails} from "@/lib/courseware-preview";
import type {SubjectWorkbenchClient} from "@/lib/subject-workbench";

export default function FigureRelations({figure, decisions, locked, onView, onDecide}: {
  figure:CoursewareFigure; decisions?:PageDetails["figure_edits"][string]; locked:boolean;
  onView:()=>void; onDecide:(index:number, text?:string)=>void;
}) {
  const {i18n}=useTranslation();
  const zh=i18n.language.startsWith("zh");
  const [editing,setEditing]=useState<number|null>(null);
  const [text,setText]=useState("");
  const reviews=decisions?.revision===figure.revision ? decisions.relation_reviews : undefined;
  if (!figure.relations.length) return null;
  return <details className="rounded border p-2"><summary>{zh?"逐条核对图中关系":"Review individual relationships"} ({figure.relations.length})</summary>
    {figure.relations.map((relation,i)=>{
      const basis=figure.relation_evidence?.[i]?.basis;
      const reading=reviews?.[String(i)];
      const label=reading?(zh?"人工核对":"Reviewed"):
        basis==="printed"?(zh?"原件明确标注":"Printed in source"):
        basis==="native_structure"?(zh?"原生连接已验证":"Verified source connector"):(zh?"视觉推测，待核对":"Visual interpretation, unverified");
      return <div key={i} className="mt-2 space-y-1 border-t pt-2">
        <p><strong>{label}</strong> · {(structureConflict(figure,relation.from)||structureConflict(figure,relation.to)) &&
          (zh?"模型读法与原生结构有冲突，待核 · ":"Model conflicts with the native structure · ")}{relationText(figure,relation,reading?.text)}</p>
        <div className="flex flex-wrap gap-3">
          <button type="button" className="underline" onClick={onView}>{zh?"对照原图":"View source"}</button>
          <button type="button" disabled={locked} className="underline" onClick={()=>onDecide(i)}>{zh?"确认原读法":"Confirm original reading"}</button>
          <button type="button" disabled={locked} className="underline" onClick={()=>{setEditing(i);setText(reading?.text||relation.description);}}>{zh?"更正这条关系":"Correct relation"}</button>
        </div>
        {editing===i&&<div><textarea className="block w-full rounded border" aria-label={zh?"更正图中关系":"Correct relationship"} maxLength={16384} value={text} onChange={e=>setText(e.target.value)}/>
          <button type="button" disabled={locked || !text.trim()} onClick={()=>{onDecide(i,text.trim());}}>{zh?"保存更正":"Save correction"}</button>
          <button type="button" onClick={()=>setEditing(null)}>{zh?"收起":"Close"}</button></div>}
      </div>;
    })}
  </details>;
}

export function OriginalAnimation({client,mid,page,id,revision,index}: {
  client:SubjectWorkbenchClient;mid:string;page:number;id:string;revision:string;index:number;
}) {
  const {i18n}=useTranslation(), zh=i18n.language.startsWith("zh");
  const [open,setOpen]=useState(false),[url,setUrl]=useState(""),[error,setError]=useState(false);
  useEffect(()=>{
    if(!open)return;
    const ctl=new AbortController();let local="";
    setError(false);setUrl("");
    client.coursewareAnimation(mid,page,id,revision,ctl.signal).then(blob=>{
      if(!ctl.signal.aborted){local=URL.createObjectURL(blob);setUrl(local);}
    }).catch(()=>{if(!ctl.signal.aborted)setError(true);});
    return ()=>{ctl.abort();if(local)URL.revokeObjectURL(local);};
  },[open,client,mid,page,id,revision]);
  return <div><button type="button" aria-expanded={open} className="underline"
    onClick={()=>setOpen(v=>!v)}>{open?(zh?"收起原动画":"Close animation"):(zh?"查看原动画":"View original animation")} {index+1}</button>
    {open&&url&&<img src={url} className="max-w-full" alt={(zh?"课件原动画 ":"Original slide animation ")+(index+1)}/>}
    {open&&error&&<p role="alert">{zh?"无法载入这幅原动画，请重新打开。":"Unable to load the original animation. Reopen to retry."}</p>}
  </div>;
}
