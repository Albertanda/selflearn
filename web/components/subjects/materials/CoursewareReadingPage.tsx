"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import {findReceiptQuotes, receiptSelection, type Difference, type FocusExcerpt, type PageDetails, type Reading, type Region} from "@/lib/courseware-preview";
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
  openReadings: Record<string, boolean>;
  setReadingOpen: (id: string, open: boolean) => void;
  save: (page: number, body: Record<string, unknown>) => Promise<boolean>;
};
import CoursewareFocusReadings, { FocusAttempts } from "./CoursewareFocusReadings";
import FigureRelations, { OriginalAnimation } from "./CoursewareFigureRelations";
type ExcerptDraft = {
  baseRevision: string;
  candidate_id: string;
  entry: FocusExcerpt;
  selection: {start: number; end: number} | null;
  typedQuote: string;
};
type EditTarget = { text: string; figure?: CoursewareFigure; claim?: { candidate_id: string; claim_id: string; sourceReviewed?: boolean }; excerpt?: ExcerptDraft };
function Crop({
  url,
  box,
  alt,
  onReady,
  fitInView = false
}: {
  url: string;
  box?: number[] | null;
  alt: string;
  onReady?: () => void;
  fitInView?: boolean;
}) {
  const [ratio, setRatio] = useState(1);
  const [x, y, right, bottom] = box?.length === 4 ? box : [0, 0, 1, 1];
  const width = right - x,
    height = bottom - y;
  if (width <= 0 || height <= 0) return null;
  const aspect = ratio * width / height;
  return <div
    className="relative w-full overflow-hidden rounded border"
    style={{
      aspectRatio: aspect,
      maxWidth: fitInView ? `min(100%, ${50 * aspect}dvh)` : undefined
    }}
  >
    <img
      alt={alt}
      src={url}
      className="absolute max-w-none"
      onLoad={e => {
        setRatio(e.currentTarget.naturalWidth / e.currentTarget.naturalHeight);
        onReady?.();
      }}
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
  openReadings,
  setReadingOpen,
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
  const [sequence, setSequence] = useState<string>();
  const showSequence = Boolean(sequence && p.continuous_readings?.includes(sequence));
  const [image, setImage] = useState<{
    box?: number[];
  }>(),
    [needImage, setNeedImage] = useState(false),
    [imageUrl, setImageUrl] = useState("");
  const [edit, setEdit] = useState<EditTarget>();
  const excerptSource = useRef<HTMLTextAreaElement>(null);
  const [selectionError, setSelectionError] = useState(false);
  const lastClaimRequest = useRef<{key: string; id: string} | null>(null);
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
    if (!open && !showSequence) return;
    const ctl = new AbortController();
    setError("");
    client.coursewarePageDetails(mid, p.page, revision, ctl.signal).then(d => {
      if (!ctl.signal.aborted && d.revision === revision) setDetail(d);
    }).catch(e => {
      if (!ctl.signal.aborted) setError(String(e));
    });
    return () => ctl.abort();
  }, [open, showSequence, client, mid, p.page, revision, retry]);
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
  const begin = (target: EditTarget) => {
    setSelectionError(false);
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
  const decideClaim = async (f: CoursewareFigure, candidate: string, claim: string,
    action: "adopt_claim" | "correct_claim" | "revoke_claim", text?: string, sourceReviewed?: boolean) => {
    const decision = { figure_id: f.figure_id, revision: f.revision, action,
      candidate_id: candidate, claim_id: claim, ...(text !== undefined && {text}), ...(sourceReviewed && {source_reviewed: true}) };
    await saveClaimDecision(decision);
  };
  const saveClaimDecision = async (decision: Record<string, unknown>) => {
    const key = JSON.stringify([mid, p.page, revision, decision]);
    if (lastClaimRequest.current?.key !== key) lastClaimRequest.current = {key, id: crypto.randomUUID()};
    if (await save(p.page, {request_id: lastClaimRequest.current.id, figures: [decision]})) {
      lastClaimRequest.current = null;
      stop();
    }
  };
  const locked = busy || blocked;
  const labels: Record<string, string> = {
    single_image_reading: l("正文来自整页图像照录，缺少可独立比对的文字层", "Page transcribed from the image; no independent text layer"),
    unlocated_labels: l("部分图中名称尚未定位，请核对原页", "Some labels still need locating on the original"),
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
    literal_or_figure_receipt: l("这段 JSON 可能是课件示例，也可能是单独的图解。已保留原文，请对照原页。", "This JSON could be lesson content or a figure response. Check the preserved text against the source."),
    source_extent_clipped: l("原件文本框超出幻灯片边界，请对照原件", "The original text box extends beyond the slide"),
    conversion_text_shortfall: l("已从原始课件补回转换文字层遗漏的内容", "Original text restored after conversion loss"),
    original_textbox: l("原课件文本框", "Original text box"),
    embedded_content: l("原页中有嵌入内容，仍需核对", "Embedded content needs review"),
    overlapping_regions: l("原页区域重叠，阅读顺序待核对", "Overlapping source regions need review"),
    formula_not_decoded: l("此处公式未能完整还原", "The formula could not be fully decoded"),
    position_unverified: l("未能确定原页中的位置", "Source position unverified"),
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
    evidence_screened: l("已定位的正文", "Source-located text"),
    readable_extract: l("可辨认的原文", "Legible source text"),
    semantic_correction: l("按原件证据修正", "Corrected using source evidence"),
    region_recovery: l("按原件补齐的正文", "Text restored from the source"),
    layout_recovery: l("按原页布局恢复", "Recovered from page layout"),
    published: l("此前确认的正文", "Previously confirmed text"),
    native: l("原始文字", "Native text"),
    page_ocr: l("整页图像识别", "Full-page reading"),
    saved_image: l("已保存的图像识别结果", "Saved image reading"),
    manual: l("人工正文", "Edited text")
  };
  const current = detail?.revision === revision && detail.page === p.page ? detail : undefined;
  const figure = (f: CoursewareFigure) => {
    const focused = Boolean(f.focus_review || f.review_question);
    const readings = current?.figure_alternatives?.[f.figure_id] || [];
    const reviews = current?.figure_edits[f.figure_id];
    return <div key={f.figure_id}>
    {!!readings.length && <h4 className="font-medium">{l("当前图解", "Current figure reading")}</h4>}
    {!!current?.same_crop_readings?.[f.figure_id]?.length && <details className="rounded border p-2">
      <summary>{l("同一张原图在其他位置有不同读法", "Different readings of the same source image")}</summary>
      <p>{l("请结合各页的题目和图注核对。相同裁图只算一份图像依据。", "Check each page’s question and caption. These readings share one image.")}</p>
      {current.same_crop_readings[f.figure_id].map(peer => <section key={peer.material_id+peer.figure_id}>
        <strong>{peer.filename} · {l("第", "Page ")} {peer.page} {l("页", "")}</strong>
        {peer.other_readings.map(line=><p key={line}>{l("该页读法", "Other reading")} · {line}</p>)}
        {peer.this_readings.map(line=><p key={line}>{l("本页读法", "This page")} · {line}</p>)}
      </section>)}
    </details>}
    <CoursewareFigures items={[f]} locked={locked || Boolean(edit || quote)}
      readingReviews={current?.figure_edits[f.figure_id]?.revision===f.revision?current.figure_edits[f.figure_id].reading_reviews:undefined}
      onReview={focused ? undefined : (group,index,text)=>void act({figures:[{figure_id:f.figure_id,revision:f.revision,
        action:text===undefined?"confirm_reading":"correct_reading",reading_group:group,reading_index:index,text}]})}
      reviews={current?.figure_edits[f.figure_id]?.revision===f.revision?current.figure_edits[f.figure_id].relation_reviews:undefined} onViewOriginal={() => setImage({
      box: f.bbox
    })} />
    {!readings.length && current?.recovered_alternatives?.[f.figure_id] && <details className="rounded border p-2">
      <summary>{l("查看另一个已恢复的图像识别结果", "View the recovered alternative")}</summary>
      <CoursewareFigures items={[current.recovered_alternatives[f.figure_id]]} onViewOriginal={()=>setImage({box:f.bbox})}/>
      <button className="underline" disabled={locked || Boolean(edit || quote)}
        onClick={()=>begin({figure:f,text:figureText(current.recovered_alternatives![f.figure_id],true,i18n.language.startsWith("zh"))})}>
        {l("以这个版本为底稿编辑", "Edit from this alternative")}</button>
    </details>}
    <CoursewareFocusReadings items={readings} reviews={reviews?.revision === f.revision ? reviews.claim_reviews : undefined}
      disabled={locked || Boolean(edit || quote)} view={box => setImage({box})}
      sourceVersion={revision + ":" + imageUrl}
      evidenceImage={(box, onReady) => imageUrl
        ? <a className="block" href={imageUrl} target="_blank" rel="noreferrer"
            title={l("打开原页大图", "Open the full-size source page")} aria-label={l("打开原页大图", "Open the full-size source page")}>
            <Crop url={imageUrl} box={box} alt={l("核对这条读法的原图", "Source for this reading")} fitInView onReady={onReady}/>
          </a>
        : <span role="status">{imageError ? l("原图加载失败，请重试。", "Could not load source; please retry.") : l("正在加载原图…", "Loading source…")}</span>}
      expanded={Boolean(openReadings[mid + ":" + p.page + ":" + f.figure_id])}
      updateExpanded={opened => setReadingOpen(mid + ":" + p.page + ":" + f.figure_id, opened)}
      startExcerpt={(v, entry) => begin({text: "", figure: f, excerpt: {
        baseRevision: revision, candidate_id: v.candidate_id, entry, selection: null, typedQuote: "",
      }})}
      decide={(v, c, action, sourceReviewed) => {
        if (action === "correct_claim") {
          const existing = reviews?.claim_reviews?.[c.claim_id];
          begin({figure: f, text: existing?.candidate_id === v.candidate_id ? existing.text ?? c.text : c.text,
            claim: {candidate_id: v.candidate_id, claim_id: c.claim_id, sourceReviewed}});
        } else void decideClaim(f, v.candidate_id, c.claim_id, action, undefined, sourceReviewed);
      }}/>
    {!focused && <FigureRelations figure={f} decisions={current?.figure_edits[f.figure_id]}
      locked={locked || Boolean(edit || quote)} onView={() => setImage({box:f.bbox})}
      onDecide={(index,text) => void act({figures:[{figure_id:f.figure_id,revision:f.revision,
        action:text === undefined ? "confirm_relation" : "correct_relation",relation_index:index,text}]})}/>}
    {current?.figure_edits[f.figure_id]?.text && <p>{current.figure_edits[f.figure_id].text}</p>}
    {!focused && f.status !== "decorative" && <div className="flex gap-3">
      {(["accept", "edit", "exclude"] as const).map((a, i) => <button
        type="button"
        key={a}
        disabled={locked || Boolean(edit || quote)}
        className="underline"
        onClick={() => a === "edit" ? begin({
          text: current?.figure_edits[f.figure_id]?.text || figureText(f,true,i18n.language.startsWith("zh")),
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
  };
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
    {!!p.continuous_readings?.length && <div className="min-w-0 space-y-2 rounded border p-2">
      {p.continuous_readings.map((id,i) => <button type="button" key={id} className="mr-2 underline"
        aria-expanded={sequence === id} onClick={() => setSequence(sequence === id ? undefined : id)}>
        {l("从同页 PDF 连续阅读", "Read the paired PDF page in sequence")}{p.continuous_readings!.length > 1 ? " " + (i + 1) : ""}
      </button>)}
      {showSequence && <section data-testid="continuous-page-reading" className="min-w-0">
        <p className="text-sm">{l("第", "Page ")}{p.page}{l(" 页 · 版式参考 PDF 的整页识别，可对照原件核对条件和各步公式。", " · Full reading from the layout-reference PDF. Check conditions and steps against the original.")}</p>
        {error ? <p role="alert">{error} <button type="button" className="underline" onClick={() => setRetry(v => v + 1)}>{l("重试", "Retry")}</button></p>
          : current?.candidates[sequence!] ? <SubjectTextRenderer className="max-w-full overflow-x-auto break-words"
              content={current.candidates[sequence!].text} variant="compact"/>
          : <p role="status">{l("正在读取同页正文…", "Loading page reading…")}</p>}
      </section>}
    </div>}
    {p.reading_regions?.length ? p.reading_regions.map((r, i) => r.kind === "image" ? <div key={i}>
      <RegionImage
        region={r}
        url={imageUrl}
        request={() => setNeedImage(true)}
        label={r.bbox ? l("查看此区域原图", "View original region") : l("查看整页原图", "View original page")}
      />
      <small>
        {r.bbox ? l("此区域已保留原图，可用于索引的文字待补。", "Original pixels retained. Indexable text is pending.")
          : l("这处缺漏的位置尚未确定。请对照整页原图。", "This omission has no verified region. Check the full original page.")}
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
        <FocusAttempts key={mid + ":" + p.page + ":" + revision} items={current.focus_reviews ?? []}
          readRaw={(key, signal) => client.coursewareFocusReceipt(mid, p.page, revision, key, signal)} />
        {!!current.historical_figure_alternatives?.length && <details>
          <summary>{l("查看历史来源中的补读", "Readings from superseded sources")}</summary>
          <CoursewareFocusReadings items={current.historical_figure_alternatives} disabled view={()=>{}} decide={()=>{}}/>
        </details>}
        {Boolean(current.semantic_issues?.length) && <section aria-label={l("逐项核对", "Review individual readings")}>
          <strong>{l("逐项核对", "Review individual readings")}</strong>
          {current.semantic_issues?.map(item => <div key={item.issue_id} data-testid="semantic-issue" className="my-2 space-y-1 rounded border p-2">
            <div className="font-medium">{item.status === "auto_corrected" ? l("已根据两项证据修正", "Corrected using two sources") :
              item.status === "resolved" ? l("已人工核对", "Reviewed") : l("待核对", "Needs review")}</div>
            {item.quarantine && <p>{l("这组名称只在整页照录中出现。请对照原页决定是否收录。", "These names are only in the full-page transcription. Compare the original before including them.")}</p>}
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
                  {action === "keep" ? (item.quarantine ? l("已对照原图，收录这组名称", "Verified on the original; include these labels") : l("确认原读法", "Keep original reading")) : action === "adopt" ? (item.quarantine ? l("从正文排除", "Exclude from text") : l("采用备选读法", "Use source alternative")) :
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
          {r.expected && <p>{r.expected}</p>}
          {r.context && r.context!==r.expected && <p>{l("相邻原文", "Adjacent source text")} · {r.context}</p>}
          {r.receipt_needs_review && <p className="text-amber-800">{labels.literal_or_figure_receipt}</p>}
          {r.historical_crop_unverified && <p className="text-amber-800">{l("这一区域有旧补读记录，但无法核实对应原图和正文，请对照原页。", "An earlier reading could not be matched to its source pixels and text. Check the original page.")}</p>}
          {r.crop_text && <div><strong>{l("局部补读结果，位置仍需核对", "Region transcript, placement unverified")}</strong>
            <pre className="whitespace-pre-wrap break-words">{r.crop_text}</pre></div>}
          {r.reason && <p>{labels[r.reason] || (r.reason.includes("_") ? label(r.reason) : r.reason)}</p>}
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
        {current.content_regions?.some(r=>r.status==="restored") && <details>
          <summary>{l("已从其他来源补齐的内容", "Content restored from other sources")}</summary>
          {current.content_regions.filter(r=>r.status==="restored").map(r=><p key={r.region_id}>
            {r.expected} · {r.source==="original"?l("原件","Original"):r.source}
          </p>)}
        </details>}
        {Object.entries(current.candidates).map(([id, c]) => <details key={id}>
          <summary>{methods[c.method] || c.method}{id === current.selected ? " ✓" : ""}</summary>
          <SubjectTextRenderer className="max-w-full overflow-x-auto break-words" content={c.text} variant="compact" />
          <details><summary>{l("查看识别原文", "View raw transcription")}</summary><pre className="max-w-full overflow-x-auto whitespace-pre-wrap break-words">{c.text}</pre></details>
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
      {edit.excerpt && (() => {
        const excerpt = edit.excerpt;
        const source = excerpt.entry.source_quote.spans[0];
        const selection = excerpt.selection;
        const matches = findReceiptQuotes(source, excerpt.typedQuote);
        const update = (range: ExcerptDraft["selection"]) => {
          setSelectionError(!range);
          setEdit({...edit, excerpt: {...excerpt, selection: range}});
        };
        return <div className="space-y-2 rounded border p-2">
          <p>{l("选中要引用的原句，再填写从原图核实的读法。", "Select the wording to quote, then enter the reading checked against the source.")}</p>
          {excerpt.entry.source_quote.context !== source.text && <blockquote className="whitespace-pre-wrap break-words">{excerpt.entry.source_quote.context}</blockquote>}
          <textarea ref={excerptSource} readOnly rows={3} className="w-full rounded border p-2" value={source.text}
            aria-label={l("选择原句片段", "Select original wording")}/>
          <button type="button" className="mr-3 underline" onClick={() => {
            const input = excerptSource.current;
            if (input) update(receiptSelection(source, input.selectionStart, input.selectionEnd));
          }}>{l("引用选中片段", "Quote selection")}</button>
          <button type="button" className="underline" onClick={() => update({start:source.start, end:source.end})}>{l("引用整段", "Quote the whole passage")}</button>
          <label className="block">
            {l("也可输入或粘贴原句中的片段", "Or enter exact wording from the source")}
            <input className="block w-full rounded border p-2" value={excerpt.typedQuote}
              onChange={event => {
                const typedQuote = event.target.value;
                const found = findReceiptQuotes(source, typedQuote);
                setSelectionError(false);
                setEdit({...edit, excerpt:{...excerpt, typedQuote, selection:found.length === 1 ? found[0] : null}});
              }}/>
          </label>
          {excerpt.typedQuote && !matches.length && <p>{l("这段引文与原句不符。", "This quote was not found in the passage.")}</p>}
          {matches.length > 1 && <fieldset className="space-y-1"><legend>{l("请选择引文在原句中的位置", "Select the occurrence to quote")}</legend>
            {matches.map((m,i) => <label key={m.start} className="block">
              <input type="radio" name={"occurrence-"+excerpt.entry.excerpt_id} checked={selection?.start===m.start}
                onChange={()=>update(m)}/> {i+1}. {m.context}
            </label>)}
          </fieldset>}
          {selectionError && <p role="alert">{l("请在上方原句中选中文字，或引用整段。", "Select text in the passage above or quote the whole passage.")}</p>}
          {selection && <p className="break-words">{l("已选引文", "Selected quote")} · {Array.from(source.text).slice(selection.start-source.start, selection.end-source.start).join("")}</p>}
          {excerpt.baseRevision !== revision && <p role="alert">{l("草稿版本已更新，请重新对照原图后摘录。", "The draft changed. Reopen the source and select the quote again.")}</p>}
        </div>;
      })()}
      <textarea
        aria-label={edit.excerpt ? l("人工核实的读法", "Human reading checked against the source") : l("修改内容", "Edit text")}
        className="w-full rounded border p-2"
        value={edit.text}
        onChange={e => setEdit({
          ...edit,
          text: e.target.value
        })}
      />
      <button
        disabled={busy || !edit.text.trim() || Boolean(edit.excerpt && (!edit.excerpt.selection || revision !== edit.excerpt.baseRevision))}
        onClick={() => edit.excerpt && edit.figure && edit.excerpt.selection
          ? void saveClaimDecision({figure_id:edit.figure.figure_id, revision:edit.figure.revision,
              candidate_id:edit.excerpt.candidate_id, excerpt_id:edit.excerpt.entry.excerpt_id,
              start:edit.excerpt.selection.start, end:edit.excerpt.selection.end,
              action:"excerpt_claim", text:edit.text.trim(), source_reviewed:true})
          : edit.claim && edit.figure
          ? void decideClaim(edit.figure, edit.claim.candidate_id, edit.claim.claim_id, "correct_claim", edit.text.trim(), edit.claim.sourceReviewed)
          : void act(edit.figure ? {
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
