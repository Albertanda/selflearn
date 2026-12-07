"use client";

import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { apiFetch, apiUrl } from "@/lib/api";

type State = { display_name: string; ready: boolean; configured: boolean; version: string | null; reason: string | null };

export default function TeachingFigureTools() {
  const { i18n } = useTranslation();
  const zh = i18n.language.startsWith("zh");
  const [tools, setTools] = useState<Record<string, State>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState(false);
  const path = "/api/v1/settings/teaching-figure-tools";
  const reasons: Record<string, string> = {
    local_resource_limit: zh ? "内存或显存不足" : "Out of memory",
    local_dependency_missing: zh ? "缺少本地依赖" : "Missing runtime dependency",
    local_device_error: zh ? "计算设备不可用" : "Compute device unavailable",
    sandbox_unavailable: zh ? "无法启动隔离进程" : "Local sandbox unavailable",
    specialist_timeout: zh ? "测试超时" : "Test timed out",
    self_test_mismatch: zh ? "样例结果不符" : "Sample output did not match",
  };
  useEffect(() => {
    const abort = new AbortController();
    apiFetch(apiUrl(path), { signal: abort.signal }).then(async response => {
      if (response.ok) setTools(await response.json());
      else if (response.status !== 403) setError(true);
    }).catch(() => { if (!abort.signal.aborted) setError(true); });
    return () => abort.abort();
  }, []);
  async function test(name: string) {
    setBusy(name);
    setError(false);
    try {
      const response = await apiFetch(apiUrl(path + "/" + name + "/self-test"), { method: "POST" });
      if (!response.ok) throw new Error();
      const state: State = await response.json();
      setTools(previous => ({ ...previous, [name]: state }));
    } catch { setError(true); }
    finally { setBusy(null); }
  }
  if (!error && Object.keys(tools).length === 0) return null;
  return <section className="mt-5 space-y-3 rounded-xl border border-[var(--border)] p-4">
    <h2 className="font-medium">{zh ? "图解专用工具" : "Figure recognition tools"}</h2>
    <p className="text-sm text-[var(--muted-foreground)]">{zh
      ? "管理员可在服务端安装可选工具。用内置样例通过本机测试后，图解任务才会使用该工具。"
      : "Install optional tools on the server, then run a local sample before using them in figure recognition."}</p>
    {Object.entries(tools).map(([name, state]) => <div key={name} className="flex flex-wrap items-center justify-between gap-2">
      <span>{state.display_name}</span>
      <span className="text-sm">{state.ready ? (zh ? "可用" : "Ready") : !state.configured ? (zh ? "未配置" : "Not configured")
        : state.reason === "self_test_required" ? (zh ? "待测试" : "Test required")
        : (reasons[state.reason ?? ""] || (zh ? "测试未通过" : "Test failed"))}</span>
      <button type="button" disabled={busy !== null || !state.configured} onClick={() => void test(name)}
        className="rounded-md border border-[var(--border)] px-3 py-1 text-sm disabled:opacity-50">
        {busy === name ? (zh ? "测试中…" : "Testing…") : (zh ? "测试本机工具" : "Test local tool")}</button>
    </div>)}
    {error && <p role="alert" className="text-sm text-red-600">{zh ? "无法读取工具状态或测试结果。" : "Could not retrieve tool status or test results."}</p>}
  </section>;
}
