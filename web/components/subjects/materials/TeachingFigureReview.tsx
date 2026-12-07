"use client";

import {useEffect, useRef, useState} from "react";
import {useTranslation} from "react-i18next";
import type {SubjectWorkbenchClient} from "@/lib/subject-workbench";

type VisualEvidence = {tool?:string; basis?:string; receipt_id?:string; pixel_sha256?:string; source_sha256?:string; page?:number; object_id?:string; tool_observation?: {object_id?:string; reference?:string; support?:string; kind?:string; raw_sentence?:string; answer_scope?:string; bindings?:Record<string,string>}};
type Claim = {claim_id: string; question?:string; text: string; status?:string; uncertainty?: string[] | string; evidence: VisualEvidence[]};
type Figure = {figure_id:string; page:number|null; kind:string; captions?: string[]};
type Action = {action:"accept"|"edit"|"revoke"; figure_id:string; claim_id:string; source_reviewed:boolean; text?:string};
export type FigureWorkspace = {
  state:string; revision:string; manual_budget?:boolean; ledger_id?:string; stop_reason?:string; inventory_complete?:boolean; warnings?:unknown[];
  unknown_figures?:number; supplement_offer?:{model_stamp:string;reason:string;recipients:{role:string;host:string;model:string}[]};
  billing_history?:{ledger_id:string;wire_calls:number;actual_input_tokens:number|null;actual_output_tokens:number|null;unknown_usage_attempts:number}[];
  supplements?:{request_id:string;budget:{max_wire_calls:number}}[];
  figures:Figure[]; accepted:{figure_id:string;claim_id:string;text:string}[];
  budget?:{remaining?:{wire_calls:number|null;input_tokens:number|null;output_tokens:number|null};unknown_usage_attempts?:number};
  results:Record<string,{finished?:boolean;attempt_completed?:boolean;coverage?:string;question?:string;steps?:{tool?:string;status?:string}[];withheld?:{text:string;reason?:string}[];claims?:Claim[];history?:Claim[];stop_reason?:string;status?:string}>;
};

export default function TeachingFigureReview({client,mid,onChanged,onDirtyChange}:{client:SubjectWorkbenchClient;mid:string;onChanged:()=>void;onDirtyChange:(dirty:boolean)=>void}) {
  const {i18n} = useTranslation();
  const tr=(zh:string,en:string)=>i18n.language.startsWith("zh")?zh:en;
  const [open,setOpen]=useState(false), [data,setData]=useState<FigureWorkspace>(), [error,setError]=useState("");
  const [onlyPending,setOnlyPending]=useState(false);
  const [busy,setBusy]=useState(false), [figureId,setFigureId]=useState(""), [image,setImage]=useState("");
  const [view,setView]=useState<"detail"|"context">("detail"), [actions,setActions]=useState<Record<string,Action>>({});
  const [edits,setEdits]=useState<Record<string,string>>({});
  const [seen,setSeen]=useState<Record<string,boolean>>({});
  const [question,setQuestion]=useState("");
  const [extraCalls,setExtraCalls]=useState<4|8|16>(4);
  const extraId=useRef("");
  const alive=useRef(true);
  const base=useRef(""), request=useRef("");
  useEffect(()=>{onDirtyChange(Boolean(Object.keys(actions).length||Object.keys(edits).length)); return ()=>onDirtyChange(false);},[actions,edits,onDirtyChange]);
  const selected=data?.figures.find(f=>f.figure_id===figureId);
  const queued=Object.values(actions);
  const needsReview=(fid:string)=>{
    const review=data?.results[fid];
    return !review?.finished||!!review?.withheld?.length||review.claims?.some(c=>c.status==="needs_review"&&!data?.accepted.some(a=>a.figure_id===fid&&a.claim_id===c.claim_id));
  };
  const complete=Object.values(data?.results||{}).filter(r=>r.finished).length;
  useEffect(()=>{alive.current=true;return ()=>{alive.current=false;};},[]);
  useEffect(()=>{
    if (!open) return;
    const abort=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    async function refresh(){
      try {
        const next=await client.teachingFigures(mid,abort.signal);
        if(abort.signal.aborted)return;
        setData(next);
        if (["queued","running"].includes(next.state)) timer=setTimeout(refresh,2000);
      } catch(e){if(!abort.signal.aborted)setError(String(e));}
    }
    void refresh();return ()=>{abort.abort();clearTimeout(timer);};
  },[client,mid,open,busy]);
  useEffect(()=>{
    setImage("");
    if(!open||!selected)return;
    const abort=new AbortController();
    let url="";
    client.teachingFigureImage(mid,selected.figure_id,view,abort.signal).then(blob=>{
      if(abort.signal.aborted)return;
      url=URL.createObjectURL(blob);setImage(url);
    }).catch(e=>{if(!abort.signal.aborted)setError(String(e));});
    return ()=>{abort.abort();if(url)URL.revokeObjectURL(url);};
  },[client,mid,selected?.figure_id,view,open]);
  function stage(claim:Claim, action:Action["action"]) {
    if(!data||!selected)return;
    if(!queued.length)base.current=data.revision;
    request.current="";
    setActions(old=>({...old,[claim.claim_id]:{action,figure_id:selected.figure_id,claim_id:claim.claim_id,
      source_reviewed:Boolean(seen[selected.figure_id]),...(action==="edit"?{text:edits[claim.claim_id]}:{})}}));
  }
  async function run(op:"discover"|"recognize"|"pause"|"save"|"supplement"|"question"){
    if(!data||busy)return;
    setBusy(true);setError("");
    try{
      if(op==="save"){
        request.current ||= crypto.randomUUID();
        await client.teachingFigureAction(mid,"decisions",{expected_revision:base.current,request_id:request.current,actions:queued});
        setActions({});setEdits({});request.current="";onChanged();
      }else if(op==="supplement"&&data.supplement_offer){
        extraId.current ||= crypto.randomUUID();
        await client.teachingFigureAction(mid,"start",{expected_revision:data.revision,recognize:true,
          supplement:{request_id:extraId.current,model_stamp:data.supplement_offer.model_stamp,calls:extraCalls}});
        extraId.current="";
      }else if(op==="question"&&selected&&question.trim()){
        await client.teachingFigureAction(mid,"start",{expected_revision:data.revision,recognize:true,figure_id:selected.figure_id,question:question.trim()});
        setQuestion("");
      }else if(op==="pause")await client.teachingFigureAction(mid,"pause",{});
      else await client.teachingFigureAction(mid,"start",{expected_revision:data.revision,recognize:op==="recognize"});
      if(alive.current)setData(await client.teachingFigures(mid));
    }catch(e){if(alive.current)setError(String(e));}finally{if(alive.current)setBusy(false);}
  }
  const figureKinds: Record<string,string> = {
    chart:tr("图表","Chart"), table:tr("表格","Table"), diagram:tr("示意图","Diagram"),
    photo:tr("照片","Photo"), image:tr("图片","Image"), map:tr("地图","Map"),
    chemical:tr("化学结构","Chemical structure"), unknown:tr("图像待辨","Unclassified figure"),
  };
  const button="rounded border px-2 py-1 text-xs disabled:opacity-50";
  const stateLabels: Record<string,string>={not_started:tr("尚未查找","Not started"),queued:tr("已排队","Queued"),running:tr("正在解读","Running"),ready:tr("可查看结果","Ready"),paused:tr("已暂停","Paused"),interrupted:tr("已中断","Interrupted")};
  function reason(code?:string){
    if(!code) return "";
    if(/exhausted|budget_closed|deadline/.test(code))return tr("本轮预算或时限已用尽","Budget or time limit reached");
    if(/unconfirmed|unknown_delivery/.test(code))return tr("请求送达情况待确认，已停止重发","Delivery is unconfirmed. Resending is paused.");
    if(/changed/.test(code))return tr("原件或识别配置已变化","The source or recognition configuration changed");
    const why:Record<string,string>={worker_interrupted:tr("后台任务已中断，可以从已保存的位置继续","Worker stopped. Resume from the last saved reading."),insufficient_evidence:tr("证据不足","Insufficient evidence"),invalid_planner_action:tr("模型未给出有效工具选择","Invalid tool selection"),
      existing_figure_receipt:tr("已复用图解回执","Existing figure reading reused"),planner_unavailable:tr("主模型不可用，已保留本地工具结果","Planner unavailable; local results retained"),
      relation_exceeds_evidence:tr("证据只支持接近或位置不确定，尚不能确认相交或进入","Proximity does not establish crossing or entry"),requested_reference_mismatch:tr("回复使用了另一个参照物","The reading uses a different reference"),
      reference_missing:tr("缺少可辨认的参照物","Missing reference"),subject_or_support_missing:tr("缺少对象或原图依据","Missing object or image evidence"),
      cross_panel_unbound:tr("尚未核实子图之间的对应关系","Panel attribution unverified"),
      value_binding_mismatch:tr("读数与结论中的数值不符","Reading and conclusion disagree"),
      value_owner_missing:tr("无法将数值对应到行列、轴或图例","Unattributed reading"),
      estimated_as_exact:tr("估读值被回复写成了精确值","An estimate was reported as exact"),
      measurement_basis_missing:tr("读数精度待核实","Reading precision unverified"),question_not_answered:tr("具体问题仍未回答","Question unanswered"),
      offline_observations:tr("已读取本地证据","Local evidence checked"),step_limit:tr("已达到工具调用上限","Tool limit reached"),cancelled:tr("已暂停","Paused")};
    if(code==="orientation_or_explanation_not_bound")return tr("方位或解释缺少原图依据","The image does not establish this orientation or interpretation");
    return why[code] || code;
  }
  return <details className="my-2 rounded border p-2" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">{tr("教学图解","Teaching figures")}{queued.length>0&&" · "+queued.length}</summary>
    {open&&data&&<div className="mt-2 space-y-2 text-sm">
      <div>{stateLabels[data.state]||data.state} · {data.figures.length} {tr("幅图","figures")} · {tr("所问内容已有读法","covered by readings")} {complete} · {tr("待处理或待核对","outstanding")} {data.figures.filter(f=>needsReview(f.figure_id)).length} · {data.accepted.length} {tr("条已采用","accepted")}
        {data.stop_reason&&<span> · {reason(data.stop_reason)}</span>}</div>
      <div className="flex flex-wrap gap-2">
        {!data.inventory_complete&&<button className={button} disabled={busy} onClick={()=>void run("discover")}>{tr("在原件中查找图表","Find figures in source")}</button>}
        {["running","queued"].includes(data.state)?<button className={button} disabled={busy} onClick={()=>void run("pause")}>{tr("暂停","Pause")}</button>:
        data.figures.length>0&&!data.supplement_offer&&complete+(data.unknown_figures||0)<data.figures.length&&<button className={button} disabled={busy||!!queued.length} onClick={()=>void run("recognize")}>{tr("继续解读","Run figure tools")}</button>}
        {queued.length>0&&<><button className={button} disabled={busy} onClick={()=>void run("save")}>{tr("保存本次选择","Save decisions")} ({queued.length})</button>
        <button className={button} disabled={busy} onClick={()=>{setActions({});setEdits({});request.current="";}}>{tr("放弃本次选择","Discard decisions")}</button></>}
      </div>
      {data.supplement_offer&&<details className="rounded border p-2">
        <summary className="cursor-pointer">{tr("核对追加预算","Review an additional allowance")}</summary>
        <p>{tr("仅用于这份材料，原任务的消费记录继续保留。","This allowance applies to this material. Earlier charges remain on record.")}</p>
        <p>{data.supplement_offer.recipients.map(r=>r.model+" · "+r.host).join(" / ")}</p>
        <label>{tr("最多调用次数","Maximum calls")} <select value={extraCalls} disabled={busy} onChange={e=>{extraId.current="";setExtraCalls(Number(e.target.value) as 4|8|16);}}>
          {[4,8,16].map(n=><option key={n}>{n}</option>)}</select></label>
        <p>{tr("追加输入上限","Additional input limit")} {extraCalls*8192} token · {tr("追加输出上限","Additional output limit")} {extraCalls*1024} token</p>
        <button className={button} disabled={busy||!!queued.length} onClick={()=>void run("supplement")}>{tr("确认额度并继续","Authorize and resume")}</button>
      </details>}
      {!!data.billing_history?.length&&<details><summary>{tr("以往授权的调用记录","Previous allowances and usage")}</summary>{data.billing_history.map(r=><p key={r.ledger_id}>{r.wire_calls} {tr("次调用","calls")} · {tr("实报输入／输出","Reported input/output")} {r.actual_input_tokens??"?"} / {r.actual_output_tokens??"?"} · {tr("用量未知","Unknown usage")} {r.unknown_usage_attempts}</p>)}</details>}
      {Boolean(data.unknown_figures)&&<p>{tr("送达不明，保留原账单并暂停重发的图区数","Figures with unconfirmed delivery; original billing is retained and resends are paused")} · {data.unknown_figures}</p>}
      {data.figures.length>0&&<><p className="text-xs text-muted-foreground">{data.supplements?.length?tr("本材料已另行确认追加预算。","An additional material-specific allowance was authorized."):data.manual_budget?tr("本材料手动解读累计最多 16 次调用，输入 131072、输出 16384 token。","Manual review has a cumulative limit of 16 calls, 131072 input and 16384 output tokens."):tr("解读沿用上传任务的剩余预算。","Recognition uses the upload job’s remaining budget.")}</p>
      {data.budget?.remaining&&<p className="text-xs">{tr("共享预算剩余","Shared budget remaining")} · {data.budget.remaining.wire_calls??"∞"} {tr("次调用","calls")} · {tr("输入","input")} {data.budget.remaining.input_tokens??"∞"} · {tr("输出","output")} {data.budget.remaining.output_tokens??"∞"} token</p>}
      <label className="mr-2"><input type="checkbox" checked={onlyPending} onChange={e=>{setOnlyPending(e.target.checked);if(e.target.checked&&selected&&!needsReview(selected.figure_id))setFigureId("");}}/> {tr("只看待核对的图","Only show outstanding figures")}</label>
      <select className="max-w-full rounded border" aria-label={tr("选择图区","Select figure")} value={figureId} onChange={e=>{setFigureId(e.target.value);setQuestion("");}}>
        <option value="">{tr("选择要核对的图","Choose a figure")}</option>{data.figures.map((f,i)=>onlyPending&&!needsReview(f.figure_id)?null:<option key={f.figure_id} value={f.figure_id}>{f.page?tr("第 "+f.page+" 页","Page "+f.page):tr("文内图","Document figure")} · {i+1} · {figureKinds[f.kind]||f.kind}</option>)}</select></>}
      {selected&&<div className="space-y-2">
        {data.results[figureId]?.question&&<div>{tr("本次核对的问题","Review question")} · {data.results[figureId]?.question}</div>}
        {!["running","queued"].includes(data.state)&& !data.supplement_offer && <details>
          <summary>{tr("针对这幅图提问","Ask about this figure")}</summary>
          <label className="block">{tr("要根据原图核对什么？","What should be checked in the original?")}
            <textarea className="block w-full rounded border p-1" maxLength={1600} value={question} onChange={e=>setQuestion(e.target.value)} /></label>
          <button className={button} disabled={busy||!!queued.length||!question.trim()} onClick={()=>void run("question")}>{tr("使用剩余额度核对","Check with remaining allowance")}</button>
        </details>}
        {data.results[figureId]?.finished && needsReview(figureId) && <p className="text-amber-700">{tr("所问内容已有读法，请对照原图核实后采用。","The question has readings. Check them against the original before accepting.")}</p>}
        {data.results[figureId] && !data.results[figureId]?.finished && <p className="text-amber-700">{tr("本图仍有内容待核对，可单独采用已有依据的读法。","This figure needs further review. Supported readings can be accepted individually.")}</p>}
        {selected.captions?.length? <p>{selected.captions.join(" · ")}</p>:null}
        {data.results[figureId]?.question&&<p>{data.results[figureId].question}</p>}
        <label><input type="checkbox" checked={view==="context"} onChange={e=>setView(e.target.checked?"context":"detail")}/> {tr("查看图注和周边正文","Include caption and context")}</label>
        {image&&<img src={image} alt={tr("原件中的图区","Figure from original material")} className="max-h-96 max-w-full object-contain" onLoad={()=>setSeen(o=>({...o,[selected.figure_id]:true}))}/>}
        {!(data.results[figureId]?.claims?.length)&&<p>{tr("这幅图还没有可采用的结论。","No supported reading is available for this figure.")} {reason(data.results[figureId]?.stop_reason)}</p>}
        {Boolean(data.results[figureId]?.steps?.length)&&<details><summary>{tr("使用过的工具","Tools used")}</summary>
          {data.results[figureId]?.steps?.map((step,i)=><p key={i}>{step.tool} · {step.status}</p>)}</details>}
        {Boolean(data.results[figureId]?.withheld?.length)&&<details><summary>{tr("缺少依据的读法","Readings awaiting evidence")}</summary>
          {data.results[figureId]?.withheld?.map((row,i)=><div key={i}><p>{row.text}</p><p>{reason(row.reason)}</p></div>)}</details>}
        {Boolean(data.results[figureId]?.history?.length)&&<details><summary>{tr("此前的读法","Earlier readings")}</summary>
          {data.results[figureId]?.history?.map(c=><div key={c.claim_id}><p>{c.text}</p>
            {c.question&&<p className="text-xs">{c.question}</p>}
            <p className="text-xs">{Array.isArray(c.uncertainty)?c.uncertainty.join(" · "):c.uncertainty}</p>
            {data.accepted.some(a=>a.figure_id===figureId&&a.claim_id===c.claim_id)?
              <button className={button} disabled={busy} onClick={()=>stage(c,"revoke")}>{tr("撤销采用","Revoke")}</button>:
              <button className={button} disabled={busy||!seen[figureId]} onClick={()=>stage(c,"accept")}>{tr("采用这条此前读法","Accept this earlier reading")}</button>}
            {actions[c.claim_id]&&<span className="text-xs">{tr("待保存","Pending save")}</span>}</div>)}</details>}
        {data.results[figureId]?.claims?.map(c=>{
          const accepted=data.accepted.find(a=>a.claim_id===c.claim_id&&a.figure_id===figureId);
          return <div key={c.claim_id} className="space-y-1 rounded border p-2">
            <p>{accepted?.text||c.text}</p><p className="text-xs">{Array.isArray(c.uncertainty)?c.uncertainty.join(" · "):c.uncertainty}</p>
            <details><summary>{tr("查看读法依据","Reading evidence")}</summary>{c.evidence.map((e,i)=>{
              const detail=e.tool_observation, binding=detail?.bindings ?? {};
              const pairs=[ [tr("对象","Object"),detail?.object_id||e.object_id], [tr("参照物","Reference"),detail?.reference],
                [tr("子图","Panel"),binding.panel||binding.subject_panel], [tr("参照子图","Reference panel"),binding.reference_panel],
                [tr("坐标轴","Axis"),binding.axis], [tr("方向","Axis direction"),binding.axis_direction],
                [tr("图例或线型","Legend or line style"),binding.legend], [tr("行","Row"),binding.row], [tr("列","Column"),binding.column],
                [tr("读数","Reading"),binding.value], [tr("单位","Unit"),binding.unit], [tr("限定","Qualifier"),binding.qualifier]];
              const precision=({stored:tr("原生图表数据","Native chart data"),printed:tr("原图标注","Printed value"),estimated:tr("按刻度估读","Estimated from scale"),
                qualitative:tr("定性观察","Qualitative observation"),unknown:tr("精度未核实","Precision unverified")} as Record<string,string>)[binding.precision];
              return <div key={i} className="mt-1 space-y-1 break-words text-xs">
                {pairs.filter(([,v])=>v).map(([label,v])=><div key={label}><span className="opacity-65">{label}</span> · {v}</div>)}
                {precision&&<p>{precision}</p>}{detail?.support&&<p>{tr("原图依据","Visible evidence")} · {detail.support}</p>}
                {detail?.raw_sentence&&detail.raw_sentence!==c.text&&<blockquote>{detail.raw_sentence}</blockquote>}
                <p className="break-all opacity-65">{e.tool} · {e.basis} {e.receipt_id}</p>
              </div>;
            })}</details>
            <div className="flex flex-wrap gap-2">
              <button className={button} disabled={!seen[figureId]||busy||Boolean(accepted)} onClick={()=>stage(c,"accept")}>{accepted?tr("已采用","Accepted"):tr("核图后采用","Accept after checking")}</button>
              <button className={button} disabled={busy} onClick={()=>setEdits(s=>({...s,[c.claim_id]:accepted?.text||c.text}))}>{tr("更正","Edit")}</button>
              {accepted&&<button className={button} disabled={busy} onClick={()=>stage(c,"revoke")}>{tr("撤销采用","Revoke")}</button>}
            </div>
            {edits[c.claim_id]!==undefined&&<div><textarea aria-label={tr("更正图解","Edit reading")} className="w-full rounded border" value={edits[c.claim_id]} onChange={e=>setEdits(s=>({...s,[c.claim_id]:e.target.value}))}/>
              <button className={button} disabled={!seen[figureId]||!edits[c.claim_id].trim()||busy} onClick={()=>stage(c,"edit")}>{tr("采用更正","Use correction")}</button></div>}
            {actions[c.claim_id]&&<span className="text-xs">{tr("待保存","Pending save")}</span>}
          </div>;
        })}
      </div>}
    </div>}{open&&error&&<p role="alert" className="break-words text-sm text-red-700">{error}</p>}
  </details>;
}
