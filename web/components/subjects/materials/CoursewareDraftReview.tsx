"use client";

import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import SubjectTextRenderer from "@/components/subjects/SubjectTextRenderer";
import type { SubjectWorkbenchClient } from "@/lib/subject-workbench";
import type { PageDetails, Reading, Summary } from "@/lib/courseware-preview";
import CoursewareReadingPage from "./CoursewareReadingPage";

// Retain the public type of the original full-draft endpoint for older callers.
export type CoursewareDraft = Omit<Summary, "pages" | "pending_count"> & {
  pages: (Reading & PageDetails)[];
};
export type DraftLocation = {
  offset: number;
  filtered: boolean;
};
type Props = {
  client: SubjectWorkbenchClient;
  mid: string;
  onPublished: () => void;
  onDirtyChange: (dirty: boolean) => void;
  onReady: () => void;
  onUnavailable: () => void;
  location: DraftLocation;
  onNavigate: (location: DraftLocation) => void;
};
export default function CoursewareDraftReview({
  client,
  mid,
  onPublished,
  onDirtyChange,
  onReady,
  onUnavailable,
  location,
  onNavigate
}: Props) {
  const {
    i18n,
    t
  } = useTranslation();
  const l = (zh: string, en: string) => i18n.language.startsWith("zh") ? zh : en;
  const [summary, setSummary] = useState<Summary>(),
    [refresh, reload] = useState(0);
  const [loaded, setLoaded] = useState<{
    key: string;
    pages: Reading[];
  }>();
  const [partial, allowPartial] = useState(false),
    [busy, setBusy] = useState(false);
  const [error, setError] = useState(""),
    [message, setMessage] = useState("");
  const [editing, setEditing] = useState<number | null>(null);
  const [reference, setReference] = useState<File>(),
    [orderSure, setOrderSure] = useState(false);
  const targetPage = useRef<number | null>(null);
  const rid = useRef(""),
    mounted = useRef(true);
  const {
    offset,
    filtered
  } = location;
  // A saved revision briefly replaces the page window. Keep the active review
  // panels attached to physical pages while the new window and details load.
  const [openDetails, setOpenDetails] = useState<number[]>([]);
  const [openReadings, setOpenReadings] = useState<Record<string, boolean>>({});
  const lastLocation = useRef(location);
  lastLocation.current = location;
  const [showManual, setShowManual] = useState(false),
    [manual, setManual] = useState<{
      revision: string;
      text: string;
    }>();
  const initial = useRef("");
  const count = filtered ? summary?.pending_count || 0 : summary?.total_pages || 0;
  const actualOffset = Math.min(offset, Math.max(0, Math.floor((count - 1) / 10) * 10));
  const key = [summary?.revision, actualOffset, filtered].join("/");
  const pages = loaded?.key === key ? loaded.pages : undefined;
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  useEffect(() => {
    const ctl = new AbortController();
    setError("");
    const loc = lastLocation.current;
    // Defer until this effect is still mounted; Strict Mode may immediately replay it.
    const timer = window.setTimeout(() => {
      void client.coursewareSummary(mid, loc.offset, loc.filtered, ctl.signal).then(d => {
        if (!ctl.signal.aborted) {
          if (d.initial_window) {
            const initialKey = [d.revision, d.initial_window.offset, loc.filtered].join("/");
            initial.current = initialKey;
            setLoaded({
              key: initialKey,
              pages: d.initial_window.pages
            });
          }
          setSummary(d);
          rid.current = crypto.randomUUID();
        }
      }).catch(e => {
        if (!ctl.signal.aborted) setError(String(e));
      });
    }, 0);
    return () => {
      window.clearTimeout(timer);
      ctl.abort();
    };
  }, [client, mid, refresh]);
  useEffect(() => {
    if (!summary?.available) return;
    if (initial.current === key) {
      initial.current = "";
      return;
    }
    const ctl = new AbortController();
    setError("");
    client.coursewareWindow(mid, summary.revision, actualOffset, filtered, ctl.signal).then(d => {
      if (!ctl.signal.aborted && d.revision === summary.revision) setLoaded({
        key,
        pages: d.pages
      });
    }).catch(e => {
      if (!ctl.signal.aborted) setError(String(e));
    });
    return () => ctl.abort();
  }, [client, mid, summary, actualOffset, filtered, key]);
  useEffect(() => {
    if (pages || summary?.available === false) onReady();
  }, [pages, onReady, summary?.available]);
  useEffect(() => {
    if (!showManual || !summary?.has_unlocated_manual) return;
    const ctl = new AbortController();
    client.previousCoursewareManual(mid, summary.revision, ctl.signal).then(d => {
      if (!ctl.signal.aborted) setManual(d);
    }).catch(e => {
      if (!ctl.signal.aborted) setError(String(e));
    });
    return () => ctl.abort();
  }, [client, mid, summary, showManual]);
  useEffect(() => {
    if (summary?.available === false) onUnavailable();
  }, [summary, onUnavailable]);
  useEffect(() => {
    if (pages && targetPage.current) {
      document.getElementById("courseware-reading-" + targetPage.current)?.scrollIntoView({
        block: "start"
      });
      targetPage.current = null;
    }
  }, [pages]);
  const setEdit = (page: number | null) => {
    setEditing(page);
    onDirtyChange(page !== null);
  };
  async function save(n: number, body: Record<string, unknown>) {
    if (busy || !summary) return false;
    setBusy(true);
    setError("");
    setMessage("");
    try {
      const next = await client.editCoursewareSummary(mid, n, {
        expected_revision: summary.revision,
        ...body
      });
      if (mounted.current) {
        setSummary(next);
        allowPartial(false);
        rid.current = crypto.randomUUID();
        setEdit(null);
      }
      return true;
    } catch (e) {
      if (mounted.current) setError(String(e));
      return false;
    } finally {
      if (mounted.current) setBusy(false);
    }
  }
  async function confirm() {
    if (busy || !summary || !rid.current) return;
    setBusy(true);
    setError("");
    try {
      const r = await client.confirmCourseware(mid, {
        expected_revision: summary.revision,
        request_id: rid.current,
        accept_partial: partial
      });
      if (mounted.current) {
        setMessage(r.status === "partial" ? l("已部分确认。待核对页已保留。", "Partially confirmed. Remaining issues were retained.") : l("整份正文已确认，可手动建立索引。", "Confirmed. The text is ready for manual indexing."));
        reload(n => n + 1);
        allowPartial(false);
        onPublished();
      }
    } catch (e) {
      if (mounted.current) setError(String(e));
    } finally {
      if (mounted.current) setBusy(false);
    }
  }
  const disabled = busy || editing !== null;
  const nav = (next: number, only: boolean) => {
    if (disabled) return;
    onNavigate({
      offset: next,
      filtered: only
    });
  };
  const navBar = count > 10 && <div className="flex flex-wrap items-center gap-2 text-sm">
    <button
      type="button"
      disabled={disabled || actualOffset === 0}
      onClick={() => nav(actualOffset - 10, filtered)}
    >
      {l("上一组", "Previous pages")}
    </button>
    <span>{actualOffset + 1}–{Math.min(actualOffset + 10, count)} / {count}</span>
    <button
      type="button"
      disabled={disabled || actualOffset + 10 >= count}
      onClick={() => nav(actualOffset + 10, filtered)}
    >
      {l("下一组", "Next pages")}
    </button>
  </div>;
  return <section className="space-y-3 rounded-lg border p-3" data-testid="courseware-draft">
    <header>
      <strong>{l("整份课件草稿", "Courseware draft")}</strong>
      {summary?.available && <> · {summary.total_pages} {l("页", "pages")} · {summary.pending_count} {l("页待核对", "pages to review")}
      </>}
    </header>
    {error && <p role="alert">
      {error} <button className="underline" onClick={() => reload(v => v + 1)}>{l("重新载入", "Reload")}</button>
    </p>}
    {message && <p role="status">{message}</p>}
    {!summary && !error && <p role="status">{l("正在读取草稿摘要…", "Loading draft summary…")}</p>}
    {summary?.available === false && <p>
      {l("尚无整份草稿。可切换到「完整原件页」查看已有内容。", "No draft is available. Open the original pages to view existing content.")} <button className="underline" onClick={() => reload(n => n + 1)}>
        {l("重新检查", "Check again")}
      </button>
    </p>}
    {summary?.available && <>
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
        {[{
          title: l("内容缺口", "Content gaps"),
          pages: summary.gap_pages
        }, {
          title: l("已定位关键差异", "Located critical differences"),
          pages: summary.critical_pages
        }, {
          title: l("可能受字体替换影响", "Possible font substitution"),
          pages: summary.layout_pages
        }].map(group => <details key={group.title}>
          <summary>{group.title} · {group.pages.length} {l("页", "pages")}</summary>
          <div className="flex max-w-md flex-wrap gap-2">
            {group.pages.map(n => <button
              type="button"
              className="underline"
              key={n}
              disabled={disabled}
              onClick={() => {
                const next = Math.floor((n - 1) / 10) * 10;
                if (!filtered && actualOffset === next) {
                  document.getElementById("courseware-reading-" + n)?.scrollIntoView({
                    block: "start"
                  });
                } else {
                  targetPage.current = n;
                  nav(next, false);
                }
              }}
            >
              {n}
            </button>)}
          </div>
        </details>)}
      </div>
      {summary.preparation_error && <p role="alert">
        {t("courseDraft.reason." + summary.preparation_error, {
          defaultValue: l("未能准备原页，请核对文件或补充原软件导出的 PDF。", "Could not prepare the source. Check the file or provide an exported PDF.")
        })}
      </p>}
      {summary.presentation && <details>
        <summary>
          {summary.layout_reference ? l("已使用原软件导出的 PDF", "Using an exported PDF") : l("补充原软件导出的 PDF", "Provide an exported PDF")}
        </summary>
        {summary.comparison_reference && <p>
          {l("已绑定对照 PDF，可核实的对应页", "Comparison PDF bound, verified page matches")} {summary.comparison_reference.verified_pages}/{summary.comparison_reference.pages}
          {" "}<button type="button" className="underline" disabled={disabled} onClick={async()=>{
            setBusy(true); setError("");
            try {await client.removeCoursewareComparison(mid,summary.revision);if(mounted.current)reload(v=>v+1);}
            catch(e){if(mounted.current)setError(String(e));} finally{if(mounted.current)setBusy(false);}
          }}>{l("解除对照","Remove comparison")}</button>
        </p>}
        <input
          type="file"
          accept=".pdf,application/pdf"
          onChange={e => {
            setReference(e.target.files?.[0]);
            setOrderSure(false);
          }}
        />
        <label>
          <input type="checkbox" checked={orderSure} onChange={e => setOrderSure(e.target.checked)} /> {l("我已核对页数、隐藏页和顺序，与原幻灯片一致", "I checked the page count, hidden slides and presentation order")}
        </label>
        <button type="button" className="rounded border px-2" disabled={disabled || !reference || !orderSure}
          onClick={async()=>{
            if(!reference)return;
            setBusy(true);setError("");
            try {await client.attachCoursewareReference(mid,reference,summary.revision,true);
              if(mounted.current){reload(v=>v+1);setReference(undefined);setOrderSure(false);setMessage(l("已保存对照 PDF。","Comparison PDF saved."));}}
            catch(e){if(mounted.current)setError(String(e));}finally{if(mounted.current)setBusy(false);}
          }}>{l("用此 PDF 核对已有识别","Compare existing readings with this PDF")}</button>
        <button
          disabled={disabled || !reference || !orderSure}
          onClick={async () => {
            if (!reference) return;
            setBusy(true);
            setError("");
            try {
              await client.attachCoursewareReference(mid, reference, summary.revision);
              if (mounted.current) {
                reload(v => v + 1);
                setReference(undefined);
                setOrderSure(false);
                setMessage(l("版式参考已保存。", "Layout reference saved."));
              }
            } catch (e) {
              if (mounted.current) setError(String(e));
            } finally {
              if (mounted.current) setBusy(false);
            }
          }}
        >
          {l("使用这份版式参考", "Use this layout reference")}
        </button>
      </details>}
      {summary.has_unlocated_manual && <details onToggle={e => setShowManual(e.currentTarget.open)}>
        <summary>{l("此前保留的人工正文", "Previous manual text")}</summary>
        {manual?.revision === summary.revision && <SubjectTextRenderer content={manual.text} />}
      </details>}
      <label>
        <input
          type="checkbox"
          checked={filtered}
          disabled={disabled}
          onChange={e => nav(0, e.target.checked)}
        /> {l("只看待核对页", "Only pages to review")}
      </label>
      {navBar}
      {!pages && !error && <p role="status">{l("正在读取本组页面…", "Loading pages…")}</p>}
      {pages?.map(p => <CoursewareReadingPage
        key={p.page}
        page={p}
        client={client}
        mid={mid}
        revision={summary.revision}
        save={save}
        busy={busy}
        blocked={editing !== null && editing !== p.page}
        open={openDetails.includes(p.page)}
        onToggleDetails={() => setOpenDetails(current => current.includes(p.page)
          ? current.filter(number => number !== p.page)
          : [...current, p.page])}
        openReadings={openReadings}
        setReadingOpen={(id, open) => setOpenReadings(current => Boolean(current[id]) === open ? current : {...current, [id]:open})}
        onEditing={setEdit}
      />)}
      {filtered && count === 0 && <p>{l("没有待核对页。", "No pages need review.")}</p>}
      {navBar}
      <div className="flex flex-wrap items-center gap-3">
        {summary.pending_count > 0 && <label>
          <input
            type="checkbox"
            disabled={disabled}
            checked={partial}
            onChange={e => {
              allowPartial(e.target.checked);
              rid.current = crypto.randomUUID();
            }}
            aria-describedby={partial ? mid + "-partial-meaning" : undefined}
          /> {l("部分确认并保留以上疑点", "Confirm partially and retain issues")}
        </label>}
        <button
          className="rounded border px-3 py-1"
          disabled={disabled || !summary.total_pages || !pages || Boolean(error) || Boolean(summary.pending_count && !partial)}
          onClick={() => void confirm()}
        >
          {l("确认整份正文", "Confirm document")}
        </button>
      </div>
      {partial && <p id={mid + "-partial-meaning"} className="text-sm">
        {l("未核实的读法和教学图将附带警告和原页位置。手动建立索引后，复习时仍可查看这些依据。",
          "Unverified readings and figures will include warnings and page references. After manual indexing, you can consult this evidence during review.")}
      </p>}
    </>}
  </section>;
}
