"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import type { Difference, PageDetails, Reading, Region } from "@/lib/courseware-preview";
import type { SubjectWorkbenchClient } from "@/lib/subject-workbench";
import CoursewareFigures, { figureText, type CoursewareFigure } from "./CoursewareFigures";
type Props = {
  client: SubjectWorkbenchClient;
  mid: string;
  revision: string;
  page: Reading;
  busy: boolean;
  blocked: boolean;
  open: boolean;
  onToggleDetails: () => void;
  onEditing: (page: number | null) => void;
  save: (page: number, body: Record<string, unknown>) => Promise<boolean>;
};
import FigureRelations, { OriginalAnimation } from "./CoursewareFigureRelations";
function Crop({
  url,
  box,
  alt
}: {
  url: string;
  box?: number[] | null;
  alt: string;
}) {
  const [ratio, setRatio] = useState(1);
  const [x, y, right, bottom] = box?.length === 4 ? box : [0, 0, 1, 1];
  const width = right - x,
    height = bottom - y;
  if (width <= 0 || height <= 0) return null;
  return <div
    className="relative w-full overflow-hidden rounded border"
    style={{
      aspectRatio: ratio * width / height
    }}
  >
    <img
      alt={alt}
      src={url}
      className="absolute max-w-none"
      onLoad={e => setRatio(e.currentTarget.naturalWidth / e.currentTarget.naturalHeight)}
      style={{
        width: 100 / width + "%",
        left: -100 * x / width + "%",
        top: -100 * y / height + "%"
      }}
    />
  </div>;
}
function RegionImage({
  region,
  url,
  request,
  label
}: {
  region: Region;
  url: string;
  request: () => void;
  label: string;
}) {
  const el = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!el.current || url || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(e => e.isIntersecting)) {
        request();
        observer.disconnect();
      }
    });
    observer.observe(el.current);
    return () => observer.disconnect();
  }, [request, url]);
  return <div ref={el} className="my-2 min-h-12">
    {url ? <Crop url={url} box={region.bbox} alt={label} /> : <button type="button" className="underline" onClick={request}>{label}</button>}
  </div>;
}
function diffGroup(d: Difference) {
  if (["native_formula_conflict", "critical_symbol_difference", "negation_difference", "unit_difference", "date_difference"].includes(d.code)) return 0;
  if (["native_formula_unlocated", "native_formula_unverified"].includes(d.code)) return 1;
  return 2;
}
export default function CoursewareReadingPage({
  client,
  mid,
  revision,
  page: p,
  busy,
  blocked,
  onEditing,
  open,
  onToggleDetails,
  save
}: Props) {
  const {
    i18n,
    t
  } = useTranslation();
  const l = (zh: string, en: string) => i18n.language.startsWith("zh") ? zh : en;
  const [detail, setDetail] = useState<PageDetails>();
  const [image, setImage] = useState<{
    box?: number[];
  }>(),
    [needImage, setNeedImage] = useState(false),
    [imageUrl, setImageUrl] = useState("");
  const [edit, setEdit] = useState<{
    text: string;
    figure?: CoursewareFigure;
  }>();
  const [quote, setQuote] = useState<{
    id: string;
    text: string;
  }>();
  const [error, setError] = useState(""),
    [retry, setRetry] = useState(0);
  const [imageError, setImageError] = useState("");
  const [diagnose, setDiagnose] = useState(false),
    [receipt, setReceipt] = useState<{
      status: string;
      raw?: string;
    }>();
  useEffect(() => {
    if (!open || !diagnose) return;
    const ctl = new AbortController();
    setReceipt(undefined);
    client.coursewareReceipt(mid, p.page, revision, ctl.signal).then(d => {
      if (!ctl.signal.aborted) setReceipt(d);
    }).catch(e => {
      if (!ctl.signal.aborted) setError(String(e));
    });
    return () => ctl.abort();
  }, [open, diagnose, client, mid, p.page, revision, retry]);
  useEffect(() => {
    if (!open) return;
    const ctl = new AbortController();
    setError("");
    client.coursewarePageDetails(mid, p.page, revision, ctl.signal).then(d => {
      if (!ctl.signal.aborted && d.revision === revision) setDetail(d);
    }).catch(e => {
      if (!ctl.signal.aborted) setError(String(e));
    });
    return () => ctl.abort();
  }, [open, client, mid, p.page, revision, retry]);
  const loadImage = Boolean(needImage || image);
  useEffect(() => {
    setImageUrl("");
    if (!loadImage) return;
    const ctl = new AbortController();
    let local = "";
    setImageError("");
    client.coursewarePageImage(mid, p.page, ctl.signal, revision).then(blob => {
      if (!ctl.signal.aborted) {
        local = URL.createObjectURL(blob);
        setImageUrl(local);
      }
    }).catch(e => {
      if (!ctl.signal.aborted) setImageError(String(e));
    });
    return () => {
      ctl.abort();
      if (local) URL.revokeObjectURL(local);
    };
  }, [client, mid, p.page, loadImage, revision, retry]);
  const begin = (target: {
    text: string;
    figure?: CoursewareFigure;
  }) => {
    setEdit(target);
    onEditing(p.page);
  };
  const stop = () => {
    setEdit(undefined);
    setQuote(undefined);
    onEditing(null);
  };
  const act = async (body: Record<string, unknown>) => {
    if (await save(p.page, body)) stop();
  };
  const locked = busy || blocked;
  const labels: Record<string, string> = {
    native_formula_unlocated: l("原生公式在正文中的位置待核实", "Formula location needs review"),
    formula_region_gap: l("有公式仅保留原图，索引文字待补", "A formula is available as an image only"),
    symbol_conflict: l("关键字符有不同读法", "Conflicting symbols"),
    coverage_gap: l("有区域尚未在正文中定位", "Some regions need checking against the text"),
    layout_needs_review: l("版式可能受字体替换影响", "Fonts may differ from the source"),
    layout_reference_changed: l("版式参考已更新", "Layout reference has changed"),
    figure_review: l("图解待核对", "Figure needs review"),
    figure_partial: l("图中关系待补充", "Incomplete figure relationships"),
    human_uncertain: l("人工标记存疑", "Marked uncertain"),
    pending: l("等待识别", "Awaiting recognition"),
    budget_paused: l("预算已暂停", "Budget paused"),
    damaged_text_layer: l("部分字形无法还原，可查看原页或补录", "Some source glyphs are unreadable"),
    semantic_correction: l("本页有局部读法已按证据修正", "This page contains evidence-backed corrections"),
    missing_text: l("本页缺少正文", "Missing text"),
    unreadable_text: l("有无法辨认的字符", "Unreadable text"),
    source_coverage_unknown: l("原页内容范围待核实", "Page coverage needs review"),
    automatic_disabled: l("自动识别已关闭", "Automatic reading is off"),
    no_model: l("尚未配置视觉模型", "No vision model")
  };
  const label = (i: string) => labels[i] || t("courseDraft.reason." + i, {
    defaultValue: l("请对照原页核实", "Check against the source")
  });
  const methods: Record<string, string> = {
    readable_extract: l("可辨认的原文", "Legible source text"),
    semantic_correction: l("按原件证据修正", "Corrected using source evidence"),
    layout_recovery: l("按原页布局恢复", "Recovered from page layout"),
    published: l("此前确认的正文", "Previously confirmed text"),
    native: l("原始文字", "Native text"),
    page_ocr: l("整页图像识别", "Full-page reading"),
    saved_image: l("已保存的图像识别结果", "Saved image reading"),
    manual: l("人工正文", "Edited text")
  };
  const current = detail?.revision === revision ? detail : undefined;
  const figure = (f: CoursewareFigure) => <div key={f.figure_id}>
    <CoursewareFigures items={[f]} reviews={current?.figure_edits[f.figure_id]?.revision===f.revision?current.figure_edits[f.figure_id].relation_reviews:undefined} onViewOriginal={() => setImage({
      box: f.bbox
    })} />
    {current?.recovered_alternatives?.[f.figure_id] && <details className="rounded border p-2">
      <summary>{l("查看另一个已恢复的图像识别结果", "View the recovered alternative")}</summary>
      <CoursewareFigures items={[current.recovered_alternatives[f.figure_id]]} onViewOriginal={()=>setImage({box:f.bbox})}/>
      <button className="underline" disabled={locked || Boolean(edit || quote)}
        onClick={()=>begin({figure:f,text:figureText(current.recovered_alternatives![f.figure_id])})}>
        {l("以这个版本为底稿编辑", "Edit from this alternative")}</button>
    </details>}
    <FigureRelations figure={f} decisions={current?.figure_edits[f.figure_id]}
      locked={locked || Boolean(edit || quote)} onView={() => setImage({box:f.bbox})}
      onDecide={(index,text) => void act({figures:[{figure_id:f.figure_id,revision:f.revision,
        action:text === undefined ? "confirm_relation" : "correct_relation",relation_index:index,text}]})}/>
    {current?.figure_edits[f.figure_id]?.text && <p>{current.figure_edits[f.figure_id].text}</p>}
    {f.status !== "decorative" && <div className="flex gap-3">
      {(["accept", "edit", "exclude"] as const).map((a, i) => <button
        type="button"
        key={a}
        disabled={locked || Boolean(edit || quote)}
        className="underline"
        onClick={() => a === "edit" ? begin({
          text: current?.figure_edits[f.figure_id]?.text || figureText(f),
          figure: f
        }) : void act({
          figures: [{
            figure_id: f.figure_id,
            revision: f.revision,
            action: a
          }]
        })}
      >
        {[l("采用图解", "Accept figure"), l("修改图解", "Edit figure"), l("排除图解", "Exclude figure")][i]}
        {current?.figure_edits[f.figure_id]?.action === a ? " ✓" : ""}
      </button>)}
    </div>}
  </div>;
  return <article
    id={"courseware-reading-" + p.page}
    data-testid={"courseware-page-" + p.page}
    className="min-w-0 space-y-2 rounded border p-2"
  >
    <header className="flex flex-wrap items-center gap-2">
      <strong>{l("第", "Page ")}{p.page}{l(" 页", "")}</strong>
      {p.issues.map(i => <span key={i} className="text-amber-800">{label(i)}</span>)}
      <button type="button" className="underline" onClick={() => setImage(image ? undefined : {})}>
        {image ? l("收起原图", "Close image") : l("放大原页", "Open original page")}
      </button>
    </header>
    {p.reading_regions?.length ? p.reading_regions.map((r, i) => r.kind === "image" ? <div key={i}>
      <RegionImage
        region={r}
        url={imageUrl}
        request={() => setNeedImage(true)}
        label={l("查看此区域原图", "View original region")}
      />
      <small>
        {l("此区域已保留原图，可用于索引的文字待补。", "Original pixels retained. Indexable text is pending.")}
      </small>
    </div> : r.text && <SubjectTextRenderer
      key={i}
      className="max-w-full overflow-x-auto break-words"
      content={r.kind === "formula" ? "$$\n" + r.text + "\n$$" : r.text}
      variant="compact"
    />) : p.text && <SubjectTextRenderer
      className="max-w-full overflow-x-auto break-words"
      content={p.text}
      variant="compact"
    />}
    {image && imageUrl && <div className="relative">
      <a href={imageUrl} target="_blank" rel="noreferrer">
        <img src={imageUrl} alt={l("整页原图", "Original page")} className="w-full" />
      </a>
      {image.box && <span
        className="pointer-events-none absolute border-2 border-amber-500"
        style={{
          left: image.box[0] * 100 + "%",
          top: image.box[1] * 100 + "%",
          width: (image.box[2] - image.box[0]) * 100 + "%",
          height: (image.box[3] - image.box[1]) * 100 + "%"
        }}
      />}
    </div>}
    {imageError && <p role="alert">
      {imageError} <button className="underline" onClick={() => setRetry(v => v + 1)}>{l("重试", "Retry")}</button>
    </p>}
    <div className="flex flex-wrap gap-3">
      <button
        className="underline"
        type="button"
        aria-expanded={open}
        disabled={Boolean(edit || quote)}
        onClick={onToggleDetails}
      >
        {l("核对详情与其他读法", "Review details and other readings")}
      </button>
      <button
        type="button"
        disabled={locked || Boolean(edit || quote)}
        className="underline"
        onClick={() => begin({
          text: p.text
        })}
      >
        {l("修改本页正文", "Edit page text")}
      </button>
      <label>
        <input
          type="checkbox"
          checked={p.issues.includes("human_uncertain")}
          disabled={locked || Boolean(edit || quote)}
          onChange={e => void act({
            uncertain: e.target.checked
          })}
        /> {l("这页仍不确定", "Still uncertain")}
      </label>
    </div>
    {open && <div className="min-w-0 max-w-full space-y-2 overflow-x-auto border-t pt-2">
      {error ? <p role="alert">
        {error} <button className="underline" onClick={() => setRetry(v => v + 1)}>{l("重试", "Retry")}</button>
      </p> : !current && <p role="status">{l("正在读取核对详情…", "Loading details…")}</p>}
      {current && <>
        {Boolean(current.semantic_issues?.length) && <section aria-label={l("逐项核对", "Review individual readings")}>
          <strong>{l("逐项核对", "Review individual readings")}</strong>
          {current.semantic_issues?.map(item => <div key={item.issue_id} data-testid="semantic-issue" className="my-2 space-y-1 rounded border p-2">
            <div className="font-medium">{item.status === "auto_corrected" ? l("已根据两项证据修正", "Corrected using two sources") :
              item.status === "resolved" ? l("已人工核对", "Reviewed") : l("待核对", "Needs review")}</div>
            {item.reading && <p className="break-words">{l("原读法", "Original reading")}（{methods[item.reading_evidence?.method ?? ""] ?? item.reading_source}） · <code>{item.reading}</code></p>}
            {item.alternative && <p className="break-words">{l("原件备选", "Source alternative")} · <code>{item.alternative}</code></p>}
            <p className="text-sm">{item.evidence.map(e => e.source).join(" · ")}{item.start == null && <> · {item.reason}</>}</p>
            <div className="flex flex-wrap gap-3">
              <button type="button" className="underline" onClick={() => setImage(item.bbox ? {box:item.bbox} : {})}>
                {l("对照原页", "Compare original")}
              </button>
              {item.start != null && (item.status === "pending" ? (["keep", "adopt"] as const) : (["reopen"] as const)).map(action =>
                <button type="button" key={action} className="underline" disabled={locked || Boolean(edit || quote)}
                  onClick={() => void act({semantic_decision: {issue_id: item.issue_id, action}})}>
                  {action === "keep" ? l("确认原读法", "Keep original reading") : action === "adopt" ? l("采用备选读法", "Use source alternative") :
                    l("撤销此项，重新核对", "Undo this decision")}
                </button>)}
            </div>
          </div>)}
        </section>}
        {[0, 1, 2].map(group => {
          const rows = current.differences.filter(d => diffGroup(d) === group);
          return rows.length > 0 && <details key={group}>
            <summary>
              {[l("原始候选的关键差异", "Critical differences in the original candidates"), l("原生公式待定位", "Unlocated native formulas"), l("其他文字及排版差异", "Other text and layout differences")][group]} · {rows.length}
            </summary>
            {rows.map((d, i) => <p key={i} className="break-words">
              {d.quoted_text && <>{l("原件", "Source")} <code>{d.quoted_text}</code></>}
              {d.transcript_text && <> · {l("照录", "Transcription")} <code>{d.transcript_text}</code></>}
              {group === 1 && <> · {l("尚未确定对应位置", "Location not yet established")}</>}
              {!d.quoted_text && !d.transcript_text && d.observed_difference}
              {d.bbox && <button
                type="button"
                className="ml-2 underline"
                onClick={() => setImage({
                  box: d.bbox
                })}
              >
                {l("定位原图", "Locate on page")}
              </button>}
            </p>)}
          </details>;
        })}
        {current.coverage_regions.map((r, i) => <details key={r.region_id}>
          <summary>{l("核对可能遗漏的区域", "Review a possible omission")} {i + 1}</summary>
          <p>{r.expected}</p>
          {r.bbox && <button
            className="underline"
            disabled={locked || Boolean(edit || quote)}
            onClick={() => {
              setQuote({
                id: r.region_id,
                text: ""
              });
              onEditing(p.page);
              setImage({
                box: r.bbox
              });
            }}
          >
            {l("定位原图并对应到正文", "Locate and map to text")}
          </button>}
        </details>)}
        {Object.entries(current.candidates).map(([id, c]) => <details key={id}>
          <summary>{methods[c.method] || c.method}{id === current.selected ? " ✓" : ""}</summary>
          <pre className="max-w-full overflow-x-auto whitespace-pre-wrap break-words">{c.text}</pre>
          <button
            type="button"
            disabled={locked || Boolean(edit || quote || c.evidence?.bbox)}
            onClick={() => void act({
              candidate_id: id,
              resolve_symbol: true
            })}
          >
            {l("核对原图后采用此读法", "Use this reading after checking the original")}
          </button>
        </details>)}
        <details onToggle={e => setDiagnose(e.currentTarget.open)}>
          <summary>{l("查看原始识别回执（诊断）", "Inspect the original recognition receipt")}</summary>
          {diagnose && (receipt?.raw ? <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words">{receipt.raw}</pre> : <p>
            {receipt ? l("本页没有可验证的原始回执。", "No verified receipt for this page.") : l("正在读取回执…", "Loading receipt…")}
          </p>)}
        </details>
        {Boolean(current.animations?.length) && <div className="space-y-2">
          <p>{l("PDF 只保留一个时刻的静帧。可查看课件中这一页的原动画。", "The PDF retains one still frame. View the original slide animations.")}</p>
          {current.animations?.map((animation, i) => <OriginalAnimation key={revision+animation.id}
            client={client} mid={mid} page={p.page} id={animation.id} revision={revision} index={i}/>)}
        </div>}
        {current.figures.filter(f => f.status !== "decorative" && f.relevance !== "non_instructional").map(figure)}
        {Boolean(p.notices?.length || current.figures.some(f => f.status === "decorative" || f.relevance === "non_instructional")) && <details>
          <summary>{l("版式提示及参考图", "Layout notes and reference illustrations")}</summary>
          {p.notices?.map(i => <p key={i}>{label(i)}</p>)}
          {current.figures.filter(f => f.status === "decorative" || f.relevance === "non_instructional").map(figure)}
        </details>}
      </>}
    </div>}
    {quote && <div>
      <input
        className="w-full rounded border p-2"
        aria-label={l("摘录对应的正文", "Quote matching text")}
        value={quote.text}
        onChange={e => setQuote({
          ...quote,
          text: e.target.value
        })}
      />
      <button
        disabled={busy || !quote.text.trim()}
        onClick={() => void act({
          region_quote: {
            region_id: quote.id,
            quote: quote.text
          }
        })}
      >
        {l("保存位置与摘录", "Save evidence")}
      </button>
      <button disabled={busy} onClick={stop}>{l("取消", "Cancel")}</button>
    </div>}
    {edit && <div>
      <textarea
        aria-label={l("修改内容", "Edit text")}
        className="w-full rounded border p-2"
        value={edit.text}
        onChange={e => setEdit({
          ...edit,
          text: e.target.value
        })}
      />
      <button
        disabled={busy || !edit.text.trim()}
        onClick={() => void act(edit.figure ? {
          figures: [{
            figure_id: edit.figure.figure_id,
            revision: edit.figure.revision,
            action: "edit",
            text: edit.text
          }]
        } : {
          text: edit.text,
          resolve_symbol: true
        })}
      >
        {l("保存核对结果", "Save review")}
      </button>
      <button disabled={busy} onClick={stop}>{l("取消", "Cancel")}</button>
    </div>}
  </article>;
}
