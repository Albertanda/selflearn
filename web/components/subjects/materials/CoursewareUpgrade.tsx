"use client";
import {useEffect,useState} from "react";
import {useTranslation} from "react-i18next";
import type {SubjectWorkbenchClient} from "@/lib/subject-workbench";

type Box = [number, number, number, number];
type Target = [number, Box | null];
type Estimate = {targets:number; sample_count:number; input_tokens:number|null; output_tokens:number|null};
type FocusQuestion = {id:string; text:string; zh:string; participants?:string[]; participant_options?:string[]; common_reference?:string};
type FocusTarget = {questions?:FocusQuestion[];page:number; bbox:Box; image_sha256:string; question:"cell_grid"|"map_labels"|"series_order"|"image_comparison"};
type Material={focus_targets?:FocusTarget[];subject_id:string;material_id:string;name:string;document_id?:string;pages:number;figures:number;reused:number;unknown_delivery:number;targets:Target[];text_region_calls?:number;text_region_targets?:{page:number;bbox:Box}[];error?:string};
type Plan={digest:string; historical_estimate?:{page:Estimate;figure:Estimate;text_region?:Estimate};model?:{recipient:string;model:string};materials:Material[];max_calls:number;max_input_tokens:number;max_output_tokens:number};
export type UpgradeInfo={plan:Partial<Plan>;run:{status?:string;digest?:string;done?:string[];errors?:Record<string,string>};usage?:{wire_calls?:number;actual_input_tokens?:number|null;actual_output_tokens?:number|null;reported_calls?:number}};
type ScopeControls = {
  disabled: boolean;
  changeScope: (material: Material, target: FocusTarget, question: FocusQuestion, participants: string[], commonReference?: string | null) => Promise<void>;
};
function SharedReference({current, zh, disabled, save}: {
  current: string; zh: boolean; disabled: boolean; save: (value: string | null) => Promise<void>;
}) {
  const [draft,setDraft] = useState(current);
  const value = draft.trim();
  return <div className="my-2 flex flex-wrap items-end gap-2">
    <label className="flex min-w-0 flex-col">
      <span>{zh ? "共同参照物" : "Shared reference"}</span>
      <input value={draft} maxLength={60} disabled={disabled}
        placeholder={zh ? "例如：图中的半岛大陆轮廓" : "e.g. the outline of the mainland peninsula"}
        onChange={e => setDraft(e.currentTarget.value)} className="w-full rounded border px-2 py-1"/>
    </label>
    <button type="button" className="underline" disabled={disabled || current === value}
      onClick={() => void save(value || null)}>{zh ? "更新参照物" : "Update reference"}</button>
  </div>;
}

function FocusCrop({client,material:m,target:t,digest,zh,disabled,changeScope}:{
  client:SubjectWorkbenchClient; material:Material; target:FocusTarget; digest:string; zh:boolean;
} & ScopeControls){
  const [open,setOpen]=useState(false),[src,setSrc]=useState(""),[error,setError]=useState("");
  const [pendingScope, setPendingScope] = useState<{id:string; names:string[]} | null>(null);
  async function selectObjects(question:FocusQuestion, names:string[]) {
    setPendingScope({id:question.id,names});
    try {
      await changeScope(m,t,question,names);
    } finally {
      setPendingScope(null);
    }
  }
  useEffect(()=>{
    if(!open)return;
    const ac=new AbortController();let url="";
    setSrc("");setError("");
    client.coursewarePlannedCrop(m.subject_id,m.material_id,digest,t.page,t.image_sha256,ac.signal)
      .then(blob=>{if(!ac.signal.aborted){url=URL.createObjectURL(blob);setSrc(url);}})
      .catch(e=>{if(!ac.signal.aborted)setError(String(e));});
    return ()=>{ac.abort();if(url)URL.revokeObjectURL(url);};
  },[client,m.subject_id,m.material_id,digest,t.page,t.image_sha256,open]);
  const questions={
    cell_grid:zh?"色块和时间轴的行名、图例与起止刻度缺少对应":"Match missing row labels, legend and interval endpoints",
    map_labels:zh?"核对地图中的地名、地物相对位置和方向标记":"Locate map labels, relative positions and orientation markers",
    series_order:zh?"核对重叠或箭头指向不清的曲线及峰值顺序":"Check overlapping curves, arrow targets and peak order",
    image_comparison:zh?"核对对照影像的图注、日期和可见变化":"Check captions, dates and changes between the images",
  };
  return <details onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer">{zh?'第 '+t.page+' 页':'Page '+t.page} · {questions[t.question]} · {zh?"查看待发送裁图":"View proposed crop"}</summary>
    {Boolean(t.questions?.length) && <ol className="list-decimal space-y-2 pl-5">{t.questions!.map(q => {
      const selected = pendingScope?.id === q.id ? pendingScope.names : q.participants ?? [];
      const options = q.participant_options ?? q.participants ?? [];
      const minimum = q.id === "peak_order" ? 2 : 1;
      return <li key={q.id}><p>{zh ? q.zh : q.text}</p>
        {q.id === "land_water" && selected.length > 0 && <SharedReference key={q.common_reference || ""} current={q.common_reference || ""} zh={zh} disabled={disabled}
          save={value => changeScope(m,t,q,selected,value)}/>}
        {options.length > minimum && <fieldset className="my-1" disabled={disabled} aria-busy={pendingScope?.id === q.id}>
          <legend>{zh ? "本次比较对象" : "Subjects to compare"}{minimum === 2 && (zh ? "（至少两条曲线）" : " (at least two series)")}</legend>
          <div className="flex flex-wrap gap-x-4 gap-y-1">{options.map(name => {
            const checked = selected.includes(name);
            return <label key={name} className="inline-flex min-w-0 items-center gap-1 break-words">
              <input type="checkbox" checked={checked} disabled={checked && selected.length <= minimum}
                onChange={() => void selectObjects(q, options.filter(option => option === name ? !checked : selected.includes(option)))}/>
              {name}
            </label>;
          })}</div>
        </fieldset>}
      </li>;
    })}</ol>}
    {open && (error?<p role="alert">{error}</p>:src?<img className="max-h-72 max-w-full object-contain" src={src} alt={questions[t.question]}/>:<span>{zh?"正在读取原图…":"Loading source image…"}</span>)}
  </details>;
}
function MaterialTargets({material:m,zh,client,digest,disabled,changeScope}:{
  material:Material; zh:boolean; client:SubjectWorkbenchClient; digest:string;
} & ScopeControls) {
  const [expanded, setExpanded] = useState(false);
  const pages = m.targets.filter(([,box])=>!box).length;
  const f = (n:number) => Intl.NumberFormat(zh?"zh-CN":"en",{style:"percent",maximumFractionDigits:2}).format(n);
  return <details className="rounded border px-3 py-2" onToggle={e=>setExpanded(e.currentTarget.open)}>
    <summary className="cursor-pointer break-words">{m.subject_id} · {m.name} · {zh?`待发送 ${pages} 页、${m.targets.length-pages} 个图区`:`${pages} page and ${m.targets.length-pages} figure requests`}{Boolean(m.focus_targets?.length) && <> · {zh?"定向图解":"Focused readings"} {m.focus_targets?.length}</>}{Boolean(m.text_region_calls) && <> · {zh?"局部正文补读":"Text region readings"} {m.text_region_calls}</>}</summary>
    {expanded && <div className="mt-1 space-y-1 text-xs">
      <p>{zh?`全件 ${m.pages} 页、${m.figures} 个图区。已复用 ${m.reused} 项，另有 ${m.unknown_delivery} 项送达待确认。`:
        `${m.pages} pages and ${m.figures} figures in the file. ${m.reused} readings reused; ${m.unknown_delivery} deliveries unconfirmed.`}</p>
      <ul className="max-h-64 list-disc overflow-y-auto pl-5">
        {m.targets.map(([page,box],i)=><li key={i}>{zh?`第 ${page} 页`:`Page ${page}`} · {box ?
          (zh?`图区，左上 (${f(box[0])}, ${f(box[1])})，右下 (${f(box[2])}, ${f(box[3])})`:
              `Figure, top left (${f(box[0])}, ${f(box[1])}), bottom right (${f(box[2])}, ${f(box[3])})`):
          zh?"整页":"Whole page"}</li>)}
        {m.text_region_targets?.map((r,i)=><li key={"r"+i}>{zh?"第":"Page"} {r.page} {zh?"页 · 局部正文":" · Text region"} · {r.bbox.map(f).join(", ")}</li>)}
        {m.focus_targets?.map(t=><li key={t.page+t.image_sha256+t.question}><FocusCrop material={m} target={t} client={client} digest={digest} zh={zh} disabled={disabled} changeScope={changeScope}/></li>)}
      </ul>
    </div>}
    {m.error && <p role="alert">{m.error==="figure_reference_unavailable"?(zh?"无法核对当前原件与裁区。请重新打开原页并刷新清单。":"The original page or its crop changed. Open the source page and refresh this list."):m.error}</p>}
  </details>;
}

export default function CoursewareUpgrade({client}:{client:SubjectWorkbenchClient}){
  const {i18n}=useTranslation();const l=(a:string,b:string)=>i18n.language.startsWith("zh")?a:b;
  const [open,setOpen]=useState(false),[data,setData]=useState<UpgradeInfo>(),[error,setError]=useState("");
  const [readError,setReadError]=useState("");
  const [busy,setBusy]=useState(false),[epoch,refresh]=useState(0);
  useEffect(()=>{if(!open||busy)return;const ac=new AbortController();let timer:ReturnType<typeof setTimeout>;
    async function read(){try{const next=await client.coursewareUpgrade(ac.signal);if(!ac.signal.aborted){setData(next);setReadError("");}}
      catch(e){if(!ac.signal.aborted)setReadError(String(e));}finally{if(!ac.signal.aborted)timer=setTimeout(read,5000);}}
    void read();return()=>{ac.abort();clearTimeout(timer);};},[open,busy,client,epoch]);
  const plan=data?.plan,run=data?.run;
  const zh = i18n.language.startsWith("zh");
  const fmt = (n:number|null|undefined) => n == null ? "—" : n.toLocaleString(zh?"zh-CN":"en");

  const states:Record<string,string>={authorized:l("已授权","Authorized"),running:l("识别中","Processing"),paused:l("已暂停","Paused"),cancelled:l("已取消","Cancelled"),complete:l("已完成","Complete"),partial:l("部分完成","Partially complete")};
  const problems:Record<string,string>={
    source_changed:l("原件已更新，请重新检查待处理页。","The source changed. Scan the outstanding pages again."),
    pair_changed:l("双格式配对已变化，请重新检查这份课件。","The document pair changed. Scan this material again."),
    layout_reference_changed:l("用于核对版式的 PDF 已更换，请重新检查待处理页。","The reference PDF changed. Scan the outstanding pages again."),
    material_busy:l("这份课件正在处理，请稍后继续。","This material is being processed. Resume when it finishes."),
    unanswered:l("请求已送达，指定的问题仍未得到回答。","Delivered; the requested questions remain unanswered."),
    partial:l("请求已送达，只回答了部分问题。","Delivered; some requested evidence is missing."),
    focus_questions_partial:l("已复用回执，部分问题仍未回答。","Cached reading answers only part of the questions."),
    focus_questions_unanswered:l("已复用回执，指定的问题仍未得到回答。","Cached reading did not answer the requested questions."),
    plan_changed:l("问题清单已更新，请重新检查本轮发送范围。","Question list changed; review the new plan."),
    model_changed:l("模型配置已变化，请恢复原配置以继续本轮识别。","The model configuration changed. Restore it to resume this run.")
  };
  const active=["authorized","running","paused"].includes(run?.status||"");
  async function changeScope(material:Material, target:FocusTarget, question:FocusQuestion, participants:string[], commonReference?:string|null) {
    if (busy || active || !plan?.digest) return;
    setBusy(true);
    setError("");
    try {
      const next = await client.updateCoursewareFocusScope({
        digest:plan.digest, material_subject_id:material.subject_id, material_id:material.material_id,
        page:target.page, image_sha256:target.image_sha256, question:target.question,
        question_id:question.id, participants, ...(commonReference !== undefined && {common_reference:commonReference}),
      });
      setData(next);
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }
  async function act(action:string){
    if(busy)return;setBusy(true);setError("");
    try{if(action==="scan")await client.scanCourseware();else await client.orderCourseware({action,
      digest:action==="approve"?plan?.digest:run?.digest,...(action==="approve"?{
      max_calls:plan?.max_calls,max_input_tokens:plan?.max_input_tokens,max_output_tokens:plan?.max_output_tokens}:{})});refresh(n=>n+1);}
    catch(e){setError(String(e));}finally{setBusy(false);}
  }
  return <details className="rounded-lg border p-3 text-sm" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer">{l("课件升级与继续识别","Courseware upgrade and remaining readings")}</summary>
    {open&&<div className="mt-2 space-y-2">
      {(error||readError)&&<p role="alert">{error||readError}</p>}
      <p>{l("这里汇总各科目尚待识别的课件。先检查缓存，再确认本轮发送范围和预算。","Review outstanding pages and figures across your subjects, then authorize one shared budget.")}</p>
      <button className="underline" disabled={busy||active} onClick={()=>void act("scan")}>{l("检查已有结果与待处理页","Scan for readings and outstanding pages")}</button>
      {plan?.digest&&<>
        <p>{plan.model?.recipient || l("尚未配置视觉模型","No vision model configured")} {plan.model?.model && <>· {plan.model.model}</>}</p>
        <p className="font-medium">{l("本轮硬上限","Hard limits")} · {fmt(plan.max_calls)} {l("次调用","calls")} · {l("输入","input")} {fmt(plan.max_input_tokens)} / {l("输出","output")} {fmt(plan.max_output_tokens)} token</p>
        <div className="space-y-1 rounded border p-2 text-xs">
          <p>{l("按同配置的供应商用量回执估算","Estimated from provider receipts for this configuration")}</p>
          {(["page","text_region","figure"] as const).map(kind=>{
            const e=plan.historical_estimate?.[kind];
            if(kind==="text_region"&&!e)return null;
            const label=kind==="page"?l("整页","Whole page"):kind==="text_region"?l("局部正文","Text regions"):l("图解补读","Figure reading");
            return <p key={kind}>{label} · {e ? <>{zh?`${e.targets} 项、${e.sample_count} 个历史样本`:`${e.targets} targets, ${e.sample_count} historical samples`} · </> : null}
              {e?.sample_count ? <>{l("预计输入","estimated input")} {fmt(e.input_tokens)} / {l("输出","output")} {fmt(e.output_tokens)} token</> :
                l("暂无可核实的同配置用量历史","No verified usage history for this configuration")}</p>;
          })}
        </div>
        {plan.materials?.map(m=><MaterialTargets key={m.subject_id+"/"+m.material_id} material={m} zh={zh} client={client} digest={plan.digest!} disabled={busy||active} changeScope={changeScope}/>)}
        {!active&&Boolean(plan.max_calls)&&plan.model?.recipient&&<button className="rounded border px-3 py-1" disabled={busy||run?.digest===plan.digest&&["complete","partial"].includes(run?.status||"")} onClick={()=>void act("approve")}>{l("按上述范围和上限开始识别","Authorize these targets and limits")}</button>}</>}
      {run?.status&&<p role="status">{states[run.status]||run.status} · {run.done?.length||0} {l("份已处理","materials processed")}</p>}
      {data?.usage&&<p>{l("已发送","Calls sent")} {data.usage.wire_calls??0} · {l("已回报的输入 / 输出 token","Reported input / output tokens")} {data.usage.actual_input_tokens??"—"} / {data.usage.actual_output_tokens??"—"}{data.usage.reported_calls!=null && <> · {l("完整用量回执","complete receipts")} {data.usage.reported_calls}/{data.usage.wire_calls??0}</>}</p>}
      {run?.errors&&Object.entries(run.errors).map(([key,val])=><p key={key}>{plan?.materials?.find(m=>key===m.subject_id+"/"+m.material_id)?.name || key} · {problems[val] || val}</p>)}
      {active&&<div className="flex gap-4">{(run?.status==="paused"?["resume","cancel"]:["pause","cancel"]).map(a=><button disabled={busy} className="underline" key={a} onClick={()=>void act(a)}>{a==="resume"?l("继续","Resume"):a==="pause"?l("暂停","Pause"):l("取消本轮","Cancel this round")}</button>)}</div>}
    </div>}
  </details>;
}
