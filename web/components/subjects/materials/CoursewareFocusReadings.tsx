"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { ClaimDecision, FigureAlternative, FigureClaim, FocusExcerpt, FocusQuestion, FocusReview, ReceiptQuote } from "@/lib/courseware-preview";
import CoursewareFigures from "./CoursewareFigures";

type Translate = (zh: string, en: string) => string;

function questionStatus(status: string, l: Translate) {
  if (status === "answered") return l("已回答", "Answered");
  if (status === "partial" || status === "partially_answered") return l("部分回答", "Partly answered");
  return l("未回答", "Unanswered");
}

const reasons: Record<string, [string, string]> = {
  map_check_coast_and_compass: ["方向标和相邻海岸仍需核图。", "Check the orientation mark and the adjacent coast."],
  map_bearing_uncertain: ["模型未能确定这个方位，请查看原句和原图。", "The model could not determine this direction. Inspect the original wording and the source."],
  map_conflicting_directions: ["同一对象相对同一参照物出现了互相矛盾的方位。", "The response gives conflicting directions for the same object and reference."],
  map_shared_reference_ambiguous: ["回复使用了多个参照物，请核实针对同一地物的读法。", "The response switched references. Check readings against the same landform."],
  trace_feature_needs_review: ["线状对象尚未辨清，请对照原图。", "Check which linear feature the reading describes."],
  trace_course_needs_review: ["走向或末段关系尚待核对。", "Check the course and its relationship to the surrounding features."],
  map_coast_unverified: ["仍需对照相邻海岸与方向标。", "Compare the adjacent coastline and the orientation mark."],
  map_side_contradicted: ["所报方位与图中的相邻海岸不符。", "The reported side conflicts with the adjacent coast in the image."],
  map_reference_or_subject_mismatch: ["这条观察更换了参照物或比较对象，原问题仍待核对。", "This observation used a different reference or subject. The requested relationship is still open."],
  prose_requires_source_review: ["请对照原图检查可辨认的观察和仍然模糊的部分。", "Compare each observation and its remaining uncertainty with the source."],
  caption_not_supported: ["图注与可核实的原文字样无法对应。", "The caption does not match a verifiable source label."],
  caption_panel_mismatch: ["图注属于另一幅子图。", "The caption belongs to a different panel."],
  morphology_not_supported: ["回复没有给出可在图中指认的轮廓变化。", "No visible outline change could be identified in this response."],
  invalid_relation_label: ["对象名称或数值中含有无法核实的说明。", "The label or value includes an unverified explanation."],
  relation_not_supported: ["原图无法支持所报的对象关系或方位。", "The source does not support the reported relationship or direction."],
  source_relation_not_verified: ["仍需核实对象、图例与刻度之间的对应。", "The binding between objects, legend and scale is unverified."],
  duplicate_focus_question: ["同一问题出现了两套答案。", "The response contains two answers to the same question."],
  unknown_focus_question: ["回复含有未提问的问题。", "The response includes an unrequested question."],
  missing_focus_question: ["回复遗漏了这一问。", "The response omitted this question."],
  conflicting_focus_envelopes: ["回复同时用了两套答题结构，无法确定该采用哪一套。", "The response contains conflicting answer formats."],
  unsupported_focus_envelope: ["无法将这份回复对应到原问题。", "The response could not be matched to the original questions."],
  invalid_focus_answers: ["无法读取这组答案。", "The list of answers is invalid."],
  invalid_focus_observations: ["这条观察记录不完整。", "The observation record is incomplete."],
  ambiguous_panel_observations: ["多条记录可能指向同一子图，需要对照原图。", "More than one observation may belong to the same panel."],
  missing_or_ambiguous_panel_role: ["无法唯一确定两条记录各自对应的子图。", "The panel assignments are missing or ambiguous."],
  unbound_source_panels: ["记录的位置与指定子图无法对应。", "The reported positions cannot be assigned to the requested panels."],
  observation_outside_requested_scope: ["部分对象超出了这次提问的范围。", "Some observations fall outside the requested scope."],
  source_inventory_or_position_unconfirmed: ["对象或位置需要对照原图。", "Check the objects or their positions against the source."],
  missing_bound_evidence: ["缺少能将读法与原图对象对应起来的依据。", "Evidence linking the reading to a source object is missing."],
  figure_receipt_duplicate_key: ["回复含有重名字段。", "The response contains duplicate fields."],
  figure_receipt_extra_text: ["结构化回复中混入了额外文字。", "Extra text surrounds the structured response."],
  figure_receipt_truncated: ["回复被截断。", "The response was truncated."],
  figure_receipt_invalid_json: ["回复结构不完整或无法解析。", "The response structure is incomplete or invalid."],
  figure_receipt_too_large: ["回复超过了可检查的长度。", "The response exceeds the reviewable length."],
  figure_receipt_not_object: ["回复缺少预期的结构。", "The response is missing its expected structure."],
  figure_receipt_nested_fence: ["回复中嵌套了多层代码块。", "The response contains nested code fences."],
};

function readingStatus(c: FigureClaim, saved: ClaimDecision | undefined, reviewRequired: boolean, l: Translate) {
  if (saved) {
    if (saved.action === "correct_claim") return l("已采用人工更正", "Human correction adopted");
    if (c.origin === "manual_excerpt") return l("已采用人工摘录", "Human excerpt adopted");
    return saved.source_reviewed ? l("已核图采用", "Adopted after source review") : l("已采用", "Adopted");
  }
  if (c.origin === "manual_excerpt") return l("人工核实的读法", "Human reading checked against the source");
  if (!c.adoptable) return l("依据待补充", "More evidence needed");
  return reviewRequired ? l("模型读法，待核图", "Model reading awaiting source review") : l("模型读法", "Model reading");
}

function sourceInstructions(c: FigureClaim, q: FocusQuestion | undefined, l: Translate) {
  if (q?.id !== "land_water" || !q.common_reference) return c.review_instruction;
  const reference = q.common_reference;
  if (c.review_instruction_code === "coast_page_side" ||
      c.review_instruction === "请核对画面方位、同一参照物的海岸和该海域。") {
    return l(`沿「${reference}」的海岸，核对这片水域在画面中的位置。`,
      `Locate this water body on the image relative to the coast of ${reference}.`);
  }
  if (c.review_instruction_code === "coast_compass" ||
      c.review_instruction === "请核对方向标、同一参照物的海岸和该海域。") {
    return l(`请先看方向标，再沿「${reference}」的海岸核对这片水域所在的一侧。`,
      `Check the orientation mark, then locate this water body along the coast of ${reference}.`);
  }
  return c.review_instruction;
}

function QuoteEvidence({quote, l}: {quote: ReceiptQuote; l: Translate}) {
  const [open, setOpen] = useState(false);
  return <details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>{l("查看模型原句及上下文", "View original wording and context")}</summary>
    {open && <div className="space-y-1 border-l-2 pl-2">
      {quote.spans.map(s => <blockquote key={s.start + ":" + s.end}
        className="whitespace-pre-wrap break-words">{s.text}</blockquote>)}
      {quote.context && !quote.spans.some(s => s.text === quote.context) &&
        <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{quote.context}</p>}
    </div>}
  </details>;
}

type ReadRaw = (key: string, signal: AbortSignal) => Promise<{status: string; raw?: string}>;

function RawResponse({receiptKey, readRaw, l}: {receiptKey: string; readRaw: ReadRaw; l: Translate}) {
  const [receipt, setReceipt] = useState<{status: string; raw?: string} | null>(null);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  async function load(open: boolean) {
    if (!open || receipt || controller.current) return;
    const request = new AbortController();
    controller.current = request;
    try {
      const result = await readRaw(receiptKey, request.signal);
      if (!request.signal.aborted) setReceipt(result);
    } catch {
      if (!request.signal.aborted) setReceipt({status: "error"});
    } finally {
      controller.current = null;
    }
  }
  return <details className="my-1" onToggle={event => void load(event.currentTarget.open)}>
    <summary>{l("查看模型原始回复", "View raw model response")}</summary>
    {receipt?.raw ? <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-all text-xs">{receipt.raw}</pre> :
      <p>{!receipt ? l("正在读取…", "Loading…") : receipt.status === "error"
        ? l("读取失败，请刷新后重试。", "Could not load the response. Refresh to retry.")
        : l("未找到与这次调用匹配的原始回复。", "No matching original response is available.")}</p>}
  </details>;
}

function Questions({ items, l }: { items?: FocusQuestion[]; l: Translate }) {
  if (!items?.length) return null;
  return <ul className="list-disc space-y-1 pl-5">{items.map(q =>
    <li key={q.id}><span>{l(q.zh || q.text, q.text)}</span> · <strong>{questionStatus(q.status, l)}</strong>
      {q.common_reference && <p>{l("共同参照物", "Shared reference")} · {q.common_reference}</p>}
      {q.detail && Object.hasOwn(reasons, q.detail) && <span> · {l(...reasons[q.detail])}</span>}
      {!!q.unbound_observations?.length && <details>
        <summary>{l("查看尚未配对的原始读法", "Inspect unpaired observations")}</summary>
        <ul>{q.unbound_observations.map((o, i) =>
          <li key={i}>{["before", "before_shape"].includes(o.role) ? l("回复标作前图", "Reported as the first panel") :
              l("回复标作后图", "Reported as the second panel")} · {o.label}</li>)}</ul>
      </details>}</li>
  )}</ul>;
}

export function FocusAttempts({ items, readRaw }: { items: FocusReview[]; readRaw?: ReadRaw }) {
  const { i18n } = useTranslation();
  const l: Translate = (zh, en) => i18n.language.startsWith("zh") ? zh : en;
  if (!items.length) return null;
  return <details className="rounded border p-2">
    <summary>{l("本页补读记录", "Reading attempts on this page")} ({items.length})</summary>
    {items.map((r, i) => {
      let status = l("已收到回执", "Response received");
      if (r.reason === "truncated" || r.reason === "output_limit") status = l("达到输出上限，回复不完整", "Output limit reached; incomplete response");
      else if (r.delivery === "unknown_delivery" || r.wire_status === "unknown_delivery") status = l("送达情况未知，已暂停重发", "Delivery unknown; repeat sending paused");
      else if (r.reason === "focus_questions_partial") status = l("已收到回复，部分问题仍待核对", "Response received; some questions still need review");
      else if (r.reason === "focus_questions_unanswered") status = l("已收到回复，未能核实所问内容", "Response received; no requested reading was verified");
      else if (r.reason && Object.hasOwn(reasons, r.reason)) status = l(...reasons[r.reason]);
      else if (r.delivery === "cached") status = l("已复用缓存", "Reused cached response");
      else if (r.delivery === "failed" || r.reason) status = l("未取得可用回复", "No usable response");
      const usage = r.usage;
      return <div key={r.cache_key || i} data-receipt-key={r.cache_key} className="mt-2 border-t pt-2">
        <p>{status}</p>
        {usage && <p className="text-sm text-muted-foreground">
          {l("输入 token", "Input tokens")} {usage.actual_input_tokens ?? l("未知", "unknown")} · {l("输出 token", "Output tokens")} {usage.actual_output_tokens ?? l("未知", "unknown")}
        </p>}
        {r.assessment_origin === "archived_receipt" && <>
          <p>{l("根据已保存的回复逐项复核", "Questions assessed from a saved response")}</p>
          {r.wire_prompt && <details>
            <summary>{l("查看当时实际发送的问题", "View the original request")}</summary>
            <p className="whitespace-pre-wrap break-words">{r.wire_prompt.system}</p>
            <p className="break-words">{r.wire_prompt.user}</p>
          </details>}
        </>}
        {r.protocol_issue && Object.hasOwn(reasons, r.protocol_issue) && <p>{l(...reasons[r.protocol_issue])}</p>}
        <Questions items={r.questions} l={l}/>
        {r.cache_key && readRaw && <RawResponse receiptKey={r.cache_key} readRaw={readRaw} l={l}/>}
        {!r.questions?.length && <p>{l("旧记录缺少逐项核对信息。", "The earlier receipt has no per-question assessment.")}</p>}
      </div>;
    })}
  </details>;
}

type Props = {
  items: FigureAlternative[];
  reviews?: Record<string, ClaimDecision>;
  disabled: boolean;
  view: (box: number[]) => void;
  sourceVersion?: string;
  expanded?: boolean;
  updateExpanded?: (expanded: boolean) => void;
  startExcerpt?: (item: FigureAlternative, excerpt: FocusExcerpt) => void;
  evidenceImage?: (box: number[], onReady: () => void) => ReactNode;
  decide: (v: FigureAlternative, c: FigureClaim, action: "adopt_claim" | "correct_claim" | "revoke_claim", sourceReviewed?: boolean) => void;
};

export default function CoursewareFocusReadings({ items, reviews, disabled, view, decide, evidenceImage, sourceVersion, startExcerpt, expanded, updateExpanded }: Props) {
  const { i18n } = useTranslation();
  const l: Translate = (zh, en) => i18n.language.startsWith("zh") ? zh : en;
  const [opened, setOpened] = useState("");
  const [loaded, setLoaded] = useState("");
  const inspect = (key: string, box: number[]) => {
    if (key !== opened) setLoaded("");
    setOpened(key);
    view(box);
  };
  if (!items.length) return null;
  return <details open={expanded} onToggle={e => updateExpanded?.(e.currentTarget.open)}
    className="min-w-0 rounded border p-2" data-testid="focus-readings">
    <summary>{l("定向补读结果", "Focused readings")} ({items.length})</summary>
    {items.map((item, i) => <section key={item.candidate_id} className="mt-2 space-y-2 break-words border-t pt-2">
      <strong>{l("候选", "Reading")} {i+1} · {l("原页", "Page")} {item.page}</strong>
      {item.superseded_assessment && <p>{l("同一份回复已重新核验。这是旧读法，可查看、对照原图更正或撤销已有采用。", "This response has been reassessed. Previous readings can be inspected, corrected against the source, or revoked.")}</p>}
      {!item.applicable && <code className="block break-all text-xs">{item.source_sha256}</code>}
      {!item.applicable && <p>{l("历史版本，来源或父图已变化。", "Historical reading; the source or figure has changed.")}</p>}
      <Questions items={item.focus_review?.questions} l={l}/>
      {!item.focus_review?.questions?.length && <p>{l("历史回执，请对照原图核实读法和位置。", "Earlier reading. Check the source image and location.")}</p>}
      {!item.claims.length && (!item.focus_review?.questions?.length
        ? <CoursewareFigures items={[item]} />
        : <p>{l("本次没有可逐条采用的结论。", "No claims are available to adopt from this reading.")}</p>)}
      {item.applicable && !item.superseded_assessment && startExcerpt && item.focus_review?.excerptable?.map(x => {
        const key = item.candidate_id + ":" + x.excerpt_id;
        const proof = key + ":" + sourceVersion;
        const scope = item.bbox;
        const span = x.source_quote.spans[0];
        if (!span || !scope?.length) return null;
        return <details key={key} data-excerpt-id={x.excerpt_id} className="rounded border p-2">
          <summary>{l("从原句摘录", "Record a reading from the original wording")} · {span.text.slice(0, 48)}</summary>
          <blockquote className="whitespace-pre-wrap break-words">{x.source_quote.context || span.text}</blockquote>
          <button type="button" className="underline" onClick={() => inspect(key, scope)}>{l("对照摘录原图", "View source for this excerpt")}</button>
          {opened === key && evidenceImage && <div key={proof}>{evidenceImage(scope, () => setLoaded(proof))}</div>}
          <button type="button" className="ml-3 underline" disabled={disabled || opened !== key || loaded !== proof}
            onClick={() => startExcerpt(item, x)}>{l("摘录并填写人工读法", "Select a quote and write a human reading")}</button>
        </details>;
      })}
      {item.claims.map(c => {
        const question = item.focus_review?.questions?.find(q => q.id === c.question_id);
        const saved = reviews?.[c.claim_id];
        const chosen = saved?.candidate_id === item.candidate_id && saved.action !== "revoke_claim";
        const exact = c.location_status === "verified" && c.bbox?.length === 4;
        const reviewRequired = c.adoption_mode ? c.adoption_mode === "review_source" : !exact;
        const scope = c.review_bbox || (exact ? c.bbox! : item.bbox);
        const rowKey = item.candidate_id + ":" + c.claim_id;
        const evidenceKey = rowKey + ":" + sourceVersion;
        const inspected = opened === rowKey && loaded === evidenceKey;
        const instruction = sourceInstructions(c, question, l);
        return <div key={c.claim_id} data-claim-id={c.claim_id} className="min-w-0 space-y-1 rounded border p-2">
          {(question ? (item.focus_review?.questions?.length ?? 0) > 1 : Boolean(c.question)) &&
            <p className="text-sm text-muted-foreground">{question?.common_reference
              ? `${l("共同参照物", "Shared reference")} · ${question.common_reference}`
              : question ? l(question.zh || question.text, question.text) : c.question}</p>}
          <p className="text-sm font-medium" data-testid="focus-claim-status">
            {readingStatus(c, chosen ? saved : undefined, reviewRequired, l)}
          </p>
          <p data-testid="focus-claim-text">{c.text}</p>
          {chosen && saved.text && saved.text !== c.text && <p>{saved.text}</p>}
          {!!c.uncertainty?.length && <p className="text-sm text-amber-800">{l("仍需核实", "Uncertainty")} · {c.uncertainty.join(" · ")}</p>}
          {c.source_quote && <QuoteEvidence quote={c.source_quote} l={l}/>}
          {c.adoption_mode === "blocked" && c.origin !== "manual_excerpt" && <p>{l("原图依据不足，可核图后填写更正。", "Insufficient evidence. Compare the source to enter a correction.")}</p>}
          {c.historical_decision && <p>{l("此前已采用；本轮未能重新核实。", "Previously adopted; this assessment could not verify the reading.")}</p>}
          <p className="text-sm text-muted-foreground">{exact ? l("已核实原图位置", "Source location verified") :
            c.evidence_scope === "panel" ? l("精确位置待核对，请对照下方子图", "Precise location needs review; compare the source panel") :
            l("精确位置待核对，请对照完整图区", "Precise location needs review; compare the whole figure")}</p>
          {item.applicable && opened === rowKey && evidenceImage &&
            <div key={evidenceKey} className="w-full max-w-2xl">
              {instruction && <p className="mb-1 text-sm">{instruction}</p>}
              {evidenceImage(scope, () => setLoaded(evidenceKey))}
            </div>}
          {item.applicable && <div className="flex flex-wrap gap-x-3 gap-y-1">
            <button type="button" className="underline" onClick={() => inspect(rowKey, scope)}>{l("对照原图", "View source")}</button>
            {c.origin !== "manual_excerpt" && <button type="button" className="underline" disabled={disabled || chosen || !c.adoptable || (reviewRequired && !inspected)}
              onClick={() => decide(item, c, "adopt_claim", reviewRequired && inspected)}>{reviewRequired ?
                l("已对照原图，采用此读法", "Adopt after checking the source") : l("采用这条结论", "Adopt claim")}</button>}
            <button type="button" className="underline" disabled={disabled || ((reviewRequired || c.adoption_mode === "blocked") && !inspected)}
              onClick={() => decide(item, c, "correct_claim", inspected)}>{l("人工更正", "Correct claim")}</button>
            {chosen && <button type="button" className="underline" disabled={disabled}
              onClick={() => decide(item, c, "revoke_claim")}>{l("撤销这条采用", "Revoke adoption")}</button>}
          </div>}
        </div>;
      })}
    </section>)}
  </details>;
}
