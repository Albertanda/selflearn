"use client";
import {useEffect,useState} from "react";
import {useTranslation} from "react-i18next";
import type {SubjectWorkbenchClient} from "@/lib/subject-workbench";

type Box = [number, number, number, number];
type Target = [number, Box | null];
type Estimate = {targets:number; sample_count:number; input_tokens:number|null; output_tokens:number|null};
type Material={subject_id:string;material_id:string;name:string;document_id?:string;pages:number;figures:number;reused:number;unknown_delivery:number;targets:Target[];error?:string};
type Plan={digest:string; historical_estimate?:{page:Estimate;figure:Estimate};model?:{recipient:string;model:string};materials:Material[];max_calls:number;max_input_tokens:number;max_output_tokens:number};
export type UpgradeInfo={plan:Partial<Plan>;run:{status?:string;digest?:string;done?:string[];errors?:Record<string,string>};usage?:{wire_calls?:number;actual_input_tokens?:number|null;actual_output_tokens?:number|null;reported_calls?:number}};
function MaterialTargets({material:m, zh}:{material:Material; zh:boolean}) {
  const [expanded, setExpanded] = useState(false);
  const pages = m.targets.filter(([,box])=>!box).length;
  const f = (n:number) => Intl.NumberFormat(zh?"zh-CN":"en",{style:"percent",maximumFractionDigits:2}).format(n);
  return <details className="rounded border px-3 py-2" onToggle={e=>setExpanded(e.currentTarget.open)}>
    <summary className="cursor-pointer break-words">{m.subject_id} · {m.name} · {zh?`待发送 ${pages} 页、${m.targets.length-pages} 个图区`:`${pages} page and ${m.targets.length-pages} figure requests`}</summary>
    {expanded && <div className="mt-1 space-y-1 text-xs">
      <p>{zh?`全件 ${m.pages} 页、${m.figures} 个图区。已复用 ${m.reused} 页，另有 ${m.unknown_delivery} 项送达待确认。`:
        `${m.pages} pages and ${m.figures} figures in the file. ${m.reused} pages reused; ${m.unknown_delivery} deliveries unconfirmed.`}</p>
      <ul className="max-h-64 list-disc overflow-y-auto pl-5">
        {m.targets.map(([page,box],i)=><li key={i}>{zh?`第 ${page} 页`:`Page ${page}`} · {box ?
          (zh?`图区，左上 (${f(box[0])}, ${f(box[1])})，右下 (${f(box[2])}, ${f(box[3])})`:
              `Figure, top left (${f(box[0])}, ${f(box[1])}), bottom right (${f(box[2])}, ${f(box[3])})`):
          zh?"整页":"Whole page"}</li>)}
      </ul>
    </div>}
    {m.error && <p role="alert">{m.error}</p>}
  </details>;
}

export default function CoursewareUpgrade({client}:{client:SubjectWorkbenchClient}){
  const {i18n}=useTranslation();const l=(a:string,b:string)=>i18n.language.startsWith("zh")?a:b;
  const [open,setOpen]=useState(false),[data,setData]=useState<UpgradeInfo>(),[error,setError]=useState("");
  const [busy,setBusy]=useState(false),[epoch,refresh]=useState(0);
  useEffect(()=>{if(!open)return;const ac=new AbortController();let timer:ReturnType<typeof setTimeout>;
    async function read(){try{const next=await client.coursewareUpgrade(ac.signal);if(!ac.signal.aborted){setData(next);setError("");}}
      catch(e){if(!ac.signal.aborted)setError(String(e));}finally{if(!ac.signal.aborted)timer=setTimeout(read,5000);}}
    void read();return()=>{ac.abort();clearTimeout(timer);};},[open,client,epoch]);
  const plan=data?.plan,run=data?.run;
  const zh = i18n.language.startsWith("zh");
  const fmt = (n:number|null|undefined) => n == null ? "—" : n.toLocaleString(zh?"zh-CN":"en");

  const states:Record<string,string>={authorized:l("已授权","Authorized"),running:l("识别中","Processing"),paused:l("已暂停","Paused"),cancelled:l("已取消","Cancelled"),complete:l("已完成","Complete"),partial:l("部分完成","Partially complete")};
  const active=["authorized","running","paused"].includes(run?.status||"");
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
      {error&&<p role="alert">{error}</p>}
      <p>{l("这里汇总各科目尚待识别的课件。先检查缓存，再确认本轮发送范围和预算。","Review outstanding pages and figures across your subjects, then authorize one shared budget.")}</p>
      <button className="underline" disabled={busy||active} onClick={()=>void act("scan")}>{l("检查已有结果与待处理页","Scan for readings and outstanding pages")}</button>
      {plan?.digest&&<>
        <p>{plan.model?.recipient || l("尚未配置视觉模型","No vision model configured")} {plan.model?.model && <>· {plan.model.model}</>}</p>
        <p className="font-medium">{l("本轮硬上限","Hard limits")} · {fmt(plan.max_calls)} {l("次调用","calls")} · {l("输入","input")} {fmt(plan.max_input_tokens)} / {l("输出","output")} {fmt(plan.max_output_tokens)} token</p>
        <div className="space-y-1 rounded border p-2 text-xs">
          <p>{l("按同配置的供应商用量回执估算","Estimated from provider receipts for this configuration")}</p>
          {(["page","figure"] as const).map(kind=>{
            const e=plan.historical_estimate?.[kind];
            const label=kind==="page"?l("整页","Whole page"):l("图解补读","Figure reading");
            return <p key={kind}>{label} · {e ? <>{zh?`${e.targets} 项、${e.sample_count} 个历史样本`:`${e.targets} targets, ${e.sample_count} historical samples`} · </> : null}
              {e?.sample_count ? <>{l("预计输入","estimated input")} {fmt(e.input_tokens)} / {l("输出","output")} {fmt(e.output_tokens)} token</> :
                l("暂无可核实的同配置用量历史","No verified usage history for this configuration")}</p>;
          })}
        </div>
        {plan.materials?.map(m=><MaterialTargets key={m.subject_id+"/"+m.material_id} material={m} zh={zh}/>)}
        {!active&&Boolean(plan.max_calls)&&plan.model?.recipient&&<button className="rounded border px-3 py-1" disabled={busy||run?.digest===plan.digest&&["complete","partial"].includes(run?.status||"")} onClick={()=>void act("approve")}>{l("按上述范围和上限开始识别","Authorize these targets and limits")}</button>}</>}
      {run?.status&&<p role="status">{states[run.status]||run.status} · {run.done?.length||0} {l("份已处理","materials processed")}</p>}
      {data?.usage&&<p>{l("已发送","Calls sent")} {data.usage.wire_calls??0} · {l("已回报的输入 / 输出 token","Reported input / output tokens")} {data.usage.actual_input_tokens??"—"} / {data.usage.actual_output_tokens??"—"}{data.usage.reported_calls!=null && <> · {l("完整用量回执","complete receipts")} {data.usage.reported_calls}/{data.usage.wire_calls??0}</>}</p>}
      {run?.errors&&Object.entries(run.errors).map(([key,val])=><p key={key}>{key} · {val}</p>)}
      {active&&<div className="flex gap-4">{(run?.status==="paused"?["resume","cancel"]:["pause","cancel"]).map(a=><button disabled={busy} className="underline" key={a} onClick={()=>void act(a)}>{a==="resume"?l("继续","Resume"):a==="pause"?l("暂停","Pause"):l("取消本轮","Cancel this round")}</button>)}</div>}
    </div>}
  </details>;
}
