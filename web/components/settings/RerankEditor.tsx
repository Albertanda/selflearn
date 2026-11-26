"use client";

import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { AlertCircle, CheckCircle2, FlaskConical, Loader2, Plus, Trash2 } from "lucide-react";
import { useTranslation } from "react-i18next";

import ProviderIcon from "@/components/common/ProviderIcon";
import { apiFetch, apiUrl } from "@/lib/api";
import {
  customProvidersForService,
  newCustomProviderId,
  type CustomProviderDefinition,
} from "@/lib/custom-providers";
import { inputClass, selectClass, selectOptionClass, SettingsPageHeader } from "./shared";
import { useSettings, type CatalogModel, type CatalogProfile } from "./SettingsContext";
import CustomProviderDialog, { type CustomProviderDialogValue } from "./CustomProviderDialog";

const PROTOCOLS = [
  {
    value: "jina_v1",
    label: "Jina Rerank v1",
    description: "Explicit Jina v1 request/response shape.",
    endpoint: "https://api.jina.ai/v1/rerank",
  },
  {
    value: "cohere_v2",
    label: "Cohere Rerank v2",
    description: "Explicit Cohere v2 request/response shape.",
    endpoint: "https://api.cohere.com/v2/rerank",
  },
] as const;

type ProtocolValue = (typeof PROTOCOLS)[number]["value"];

type TestState =
  | { kind: "idle" }
  | { kind: "running"; signature: string }
  | { kind: "success"; signature: string; text: string }
  | { kind: "error"; signature: string; text: string };

function protocolMeta(value: string) {
  return PROTOCOLS.find((item) => item.value === value) ?? PROTOCOLS[0];
}

function newId(prefix: string): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return `${prefix}-${crypto.randomUUID().slice(0, 8)}`;
  }
  return `${prefix}-${Date.now().toString(36)}`;
}

function testText(data: {
  status: string;
  sent_calls: number;
  degraded_reasons?: string[];
  items?: { candidate_id: string; score: number }[];
  usage?: { usage_source?: string };
}): string {
  if (data.status === "ok") {
    return `Test passed · ${data.sent_calls} synthetic request · ${data.items?.length ?? 0} ranked item(s)`;
  }
  return `Test failed safely · ${data.sent_calls} request · ${(data.degraded_reasons ?? ["unknown"]).join(", ")}`;
}

export default function RerankEditor() {
  const { t } = useTranslation();
  const {
    draft,
    mutateCatalog,
    customProviderCapabilities,
  } = useSettings();
  const service = draft.services.rerank;
  const profiles = service.profiles;
  const [selectedProfileId, setSelectedProfileId] = useState<string>(
    service.active_profile_id ?? profiles[0]?.id ?? "",
  );
  const [test, setTest] = useState<TestState>({ kind: "idle" });
  const [dialog, setDialog] = useState<
    | { mode: "create" }
    | { mode: "edit"; definition: CustomProviderDefinition }
    | null
  >(null);

  const effectiveSelectedProfileId = profiles.some(
    (item) => item.id === selectedProfileId,
  )
    ? selectedProfileId
    : (service.active_profile_id ?? profiles[0]?.id ?? "");
  const profile = profiles.find((item) => item.id === effectiveSelectedProfileId) ?? null;
  const model = profile?.models[0] ?? null;
  const signature = JSON.stringify([effectiveSelectedProfileId, draft]);
  const latestSignature = useRef(signature);
  const requestId = useRef(0);
  useLayoutEffect(() => {
    latestSignature.current = signature;
    requestId.current += 1;
  }, [signature]);
  const shownTest: TestState = test.kind !== "idle" && test.signature !== signature
    ? { kind: "idle" }
    : test;
  const customProviders = useMemo(
    () => customProvidersForService(draft, "rerank"),
    [draft],
  );
  const customProvider = profile?.custom_provider_id
    ? customProviders.find((item) => item.id === profile.custom_provider_id) ?? null
    : null;
  const protocols = (customProviderCapabilities?.protocols.rerank ?? [...PROTOCOLS]).map(
    (item) => ({ value: item.value, label: item.label, description: item.description }),
  );

  const updateService = (mutator: (next: NonNullable<typeof service>) => void) => {
    setTest({ kind: "idle" });
    mutateCatalog((next) => {
      mutator(next.services.rerank);
    });
  };

  const updateProfile = (mutator: (next: CatalogProfile) => void) => {
    if (!profile) return;
    setTest({ kind: "idle" });
    mutateCatalog((next) => {
      const target = next.services.rerank.profiles.find((item) => item.id === profile.id);
      if (target) mutator(target);
    });
  };

  const updateModel = (mutator: (next: CatalogModel) => void) => {
    if (!profile || !model) return;
    setTest({ kind: "idle" });
    mutateCatalog((next) => {
      const target = next.services.rerank.profiles
        .find((item) => item.id === profile.id)
        ?.models.find((item) => item.id === model.id);
      if (target) mutator(target);
    });
  };

  const addProfile = () => {
    const id = newId("rerank-profile");
    const modelId = newId("rerank-model");
    updateService((next) => {
      next.profiles.push({
        id,
        name: "Custom rerank gateway",
        binding: "jina_v1",
        base_url: PROTOCOLS[0].endpoint,
        api_key: "",
        api_version: "",
        extra_headers: {},
        models: [{ id: modelId, name: "Rerank model", model: "" }],
      });
    });
    setSelectedProfileId(id);
    setTest({ kind: "idle" });
  };

  const removeProfile = () => {
    if (!profile) return;
    updateService((next) => {
      next.profiles = next.profiles.filter((item) => item.id !== profile.id);
      if (next.active_profile_id === profile.id) {
        next.active_profile_id = null;
        next.active_model_id = null;
      }
    });
    setTest({ kind: "idle" });
  };

  const selectActive = () => {
    if (!profile || !model) return;
    updateService((next) => {
      next.active_profile_id = profile.id;
      next.active_model_id = model.id;
      // Deliberately does not set enabled: a default reference is not consent.
    });
  };

  const runTest = async () => {
    if (!profile || !model) return;
    const id = ++requestId.current;
    const isCurrent = () => requestId.current === id && latestSignature.current === signature;
    setTest({ kind: "running", signature });
    try {
      const response = await apiFetch(apiUrl("/api/v1/settings/rerank/test"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          catalog: draft,
          profile_id: profile.id,
          model_id: model.id,
        }),
      });
      const payload = (await response.json().catch(() => ({}))) as Record<string, unknown> & {
        detail?: string;
        status?: string;
        sent_calls?: number;
        degraded_reasons?: string[];
        items?: { candidate_id: string; score: number }[];
      };
      if (!isCurrent()) return;
      if (!response.ok || !payload.status) {
        setTest({
          kind: "error",
          signature,
          text: typeof payload.detail === "string" ? payload.detail : "Test request failed",
        });
        return;
      }
      const textValue = testText({
        status: String(payload.status),
        sent_calls: Number(payload.sent_calls ?? 0),
        degraded_reasons: payload.degraded_reasons,
        items: payload.items,
      });
      setTest(payload.status === "ok" ? { kind: "success", signature, text: textValue } : { kind: "error", signature, text: textValue });
    } catch {
      if (isCurrent()) setTest({ kind: "error", signature, text: "Test request failed" });
    }
  };

  const saveCustom = (value: CustomProviderDialogValue) => {
    if (!profile) return;
    setTest({ kind: "idle" });
    if (dialog?.mode === "edit" && dialog.definition) {
      const id = dialog.definition.id;
      mutateCatalog((next) => {
        const definition = (next.custom_providers || []).find((item) => item.id === id);
        if (definition) {
          definition.name = value.name;
          definition.icon = value.icon;
        }
      });
    } else {
      const id = newCustomProviderId();
      mutateCatalog((next) => {
        next.custom_providers = [
          ...(next.custom_providers || []),
          {
            id,
            service: "rerank",
            binding: value.binding,
            name: value.name,
            icon: value.icon,
          },
        ];
        const target = next.services.rerank.profiles.find((item) => item.id === profile.id);
        if (target) {
          target.custom_provider_id = id;
          target.binding = value.binding;
          target.name = value.name;
        }
      });
    }
    setDialog(null);
  };

  return (
    <div data-testid="rerank-editor">
      <SettingsPageHeader
        title={t("Rerank (optional)")}
        description={t(
          "Reranking is disabled by default and has no default model. It only reorders a bounded subset of already-authorized results; a failure returns the base ranking unchanged.",
        )}
      />
      <div className="mb-5 rounded-xl border border-[var(--border)]/70 bg-[var(--card)]/40 px-4 py-3 text-[12px] leading-relaxed text-[var(--muted-foreground)]">
        <p>
          {t(
            "Saving this page writes only the catalog. It does not call a reranker. The test button sends three synthetic short documents, never current search results or sources.",
          )}
        </p>
      </div>

      <div className="mb-5 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border)] px-4 py-3">
        <div>
          <div className="text-[13px] font-medium text-[var(--foreground)]">
            {service.enabled ? t("Rerank is enabled") : t("Rerank is disabled")}
          </div>
          <p className="mt-0.5 text-[11.5px] text-[var(--muted-foreground)]">
            {service.enabled
              ? t("Queries may send one bounded rerank request after base retrieval.")
              : t("No rerank request is sent. Base retrieval is unchanged.")}
          </p>
        </div>
        <label className="inline-flex cursor-pointer items-center gap-2 text-[12.5px]">
          <input
            type="checkbox"
            data-testid="rerank-enabled"
            checked={service.enabled === true}
            onChange={(event) => updateService((next) => { next.enabled = event.target.checked; })}
            className="h-4 w-4 accent-[var(--ring)]"
          />
          {t("Enable rerank")}
        </label>
      </div>

      <div className="grid gap-4 lg:grid-cols-[230px_minmax(0,1fr)]">
        <aside className="space-y-2">
          {profiles.map((item) => (
            <button
              key={item.id}
              type="button"
              data-testid={`rerank-profile-${item.id}`}
              onClick={() => { setSelectedProfileId(item.id); setTest({ kind: "idle" }); }}
              className={`flex w-full items-start gap-2 rounded-xl border px-3 py-2.5 text-left transition-colors ${
                item.id === effectiveSelectedProfileId
                  ? "border-[var(--ring)] bg-[var(--muted)]"
                  : "border-[var(--border)] hover:bg-[var(--muted)]/50"
              }`}
            >
              <ProviderIcon provider={item.binding} size={16} icon={customProviders.find((p) => p.id === item.custom_provider_id)?.icon ?? null} />
              <span className="min-w-0">
                <span className="block truncate text-[12.5px] font-medium">{item.name || t("Unnamed profile")}</span>
                <span className="mt-0.5 block truncate text-[10.5px] text-[var(--muted-foreground)]">
                  {protocolMeta(item.binding ?? "jina_v1").label} · {item.base_url || t("No endpoint")}
                </span>
              </span>
            </button>
          ))}
          <button type="button" onClick={addProfile} className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-dashed border-[var(--border)] px-3 py-2 text-[12px] text-[var(--muted-foreground)] hover:bg-[var(--muted)]/40">
            <Plus className="h-3.5 w-3.5" /> {t("Add profile")}
          </button>
        </aside>

        <section className="min-w-0 rounded-xl border border-[var(--border)] p-4">
          {!profile ? (
            <p className="text-[12.5px] text-[var(--muted-foreground)]">
              {t("Add a profile to choose a rerank protocol, endpoint, and model. Nothing is enabled automatically.")}
            </p>
          ) : (
            <div className="space-y-4">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="text-[11.5px] font-medium">
                  {t("Profile name")}
                  <input
                    data-testid="rerank-profile-name"
                    value={profile.name}
                    onChange={(event) => updateProfile((next) => { next.name = event.target.value; })}
                    className={`${inputClass} mt-1`}
                  />
                </label>
                <label className="text-[11.5px] font-medium">
                  {t("Provider identity (optional)")}
                  <select
                    data-testid="rerank-custom-provider"
                    value={profile.custom_provider_id ?? ""}
                    onChange={(event) => {
                      const id = event.target.value;
                      const definition = customProviders.find((item) => item.id === id);
                      updateProfile((next) => {
                        next.custom_provider_id = definition?.id;
                        if (definition) {
                          next.binding = definition.binding;
                          next.name = definition.name;
                        }
                      });
                    }}
                    className={`${selectClass} mt-1`}
                  >
                    <option value="" className={selectOptionClass}>{t("Built-in protocol")}</option>
                    {customProviders.map((item) => (
                      <option key={item.id} value={item.id} className={selectOptionClass}>{item.name}</option>
                    ))}
                  </select>
                  <span className="mt-1 flex flex-wrap gap-2">
                    <button type="button" className="text-[11px] underline" onClick={() => setDialog({ mode: "create" })}>
                      {t("Create custom gateway")}
                    </button>
                    {customProvider && (
                      <button type="button" className="text-[11px] underline" onClick={() => setDialog({ mode: "edit", definition: customProvider })}>
                        {t("Edit name or icon")}
                      </button>
                    )}
                  </span>
                </label>
                <label className="text-[11.5px] font-medium">
                  {t("Protocol")}
                  <select
                    data-testid="rerank-protocol"
                    value={profile.binding}
                    disabled={Boolean(customProvider)}
                    onChange={(event) => updateProfile((next) => { next.binding = event.target.value as ProtocolValue; })}
                    className={`${selectClass} mt-1`}
                  >
                    {protocols.map((item) => (
                      <option key={item.value} value={item.value} className={selectOptionClass}>{item.label}</option>
                    ))}
                  </select>
                </label>
                <label className="text-[11.5px] font-medium sm:col-span-2">
                  {t("Rerank endpoint")}
                  <input
                    data-testid="rerank-endpoint"
                    value={profile.base_url}
                    onChange={(event) => updateProfile((next) => { next.base_url = event.target.value; })}
                    className={`${inputClass} mt-1`}
                    placeholder={protocolMeta(profile.binding ?? "jina_v1").endpoint}
                  />
                </label>
                <label className="text-[11.5px] font-medium">
                  {t("API key (masked)")}
                  <input
                    data-testid="rerank-api-key"
                    type="password"
                    autoComplete="off"
                    value={profile.api_key}
                    onChange={(event) => updateProfile((next) => { next.api_key = event.target.value; })}
                    className={`${inputClass} mt-1`}
                    placeholder="••••••••"
                  />
                </label>
                <label className="text-[11.5px] font-medium">
                  {t("Provider model id")}
                  <input
                    data-testid="rerank-model"
                    value={model?.model ?? ""}
                    onChange={(event) => updateModel((next) => { next.model = event.target.value; })}
                    className={`${inputClass} mt-1`}
                    placeholder={t("Manual entry; discovery is not assumed")}
                  />
                </label>
                <label className="text-[11.5px] font-medium">
                  {t("Display name")}
                  <input
                    value={model?.name ?? ""}
                    onChange={(event) => updateModel((next) => { next.name = event.target.value; })}
                    className={`${inputClass} mt-1`}
                  />
                </label>
                <label className="text-[11.5px] font-medium">
                  {t("Top N (optional)")}
                  <input
                    data-testid="rerank-top-n"
                    type="number"
                    min={1}
                    max={30}
                    value={service.top_n ?? ""}
                    onChange={(event) => updateService((next) => {
                      const value = event.target.value.trim();
                      next.top_n = value ? Math.max(1, Math.min(30, Number(value))) : null;
                    })}
                    className={`${inputClass} mt-1`}
                    placeholder={t("Protocol default")}
                  />
                </label>
              </div>

              <div className="flex flex-wrap items-center gap-2 border-t border-[var(--border)]/60 pt-3">
                <button type="button" onClick={selectActive} className="rounded-lg border border-[var(--border)] px-3 py-1.5 text-[11.5px] hover:bg-[var(--muted)]">
                  {t("Use for retrieval")}
                </button>
                <span className="text-[10.5px] text-[var(--muted-foreground)]">
                  {service.active_profile_id === profile.id && service.active_model_id === model?.id
                    ? t("This profile is the saved default; it still needs Enable rerank.")
                    : t("Selecting a default does not enable rerank.")}
                </span>
                <button type="button" onClick={removeProfile} className="ml-auto inline-flex items-center gap-1 text-[11px] text-red-600 hover:underline dark:text-red-400">
                  <Trash2 className="h-3.5 w-3.5" /> {t("Remove profile")}
                </button>
              </div>

              <div className="rounded-lg border border-[var(--border)]/70 bg-[var(--muted)]/25 p-3">
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    data-testid="rerank-test"
                    disabled={!model || shownTest.kind === "running"}
                    onClick={runTest}
                    className="inline-flex items-center gap-1.5 rounded-lg border border-[var(--border)] px-3 py-1.5 text-[11.5px] disabled:opacity-50"
                  >
                    {shownTest.kind === "running" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FlaskConical className="h-3.5 w-3.5" />}
                    {t("Send synthetic test")}
                  </button>
                  <span className="text-[10.5px] text-[var(--muted-foreground)]">
                    {t("Explicit click only · three short synthetic documents · no saved data or current sources")}
                  </span>
                </div>
                {shownTest.kind === "success" && (
                  <p data-testid="rerank-test-result" className="mt-2 flex items-start gap-1.5 text-[11.5px] text-emerald-700 dark:text-emerald-400">
                    <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0" /> {shownTest.text}
                  </p>
                )}
                {shownTest.kind === "error" && (
                  <p data-testid="rerank-test-error" className="mt-2 flex items-start gap-1.5 text-[11.5px] text-red-600 dark:text-red-400">
                    <AlertCircle className="mt-0.5 h-3.5 w-3.5 shrink-0" /> {shownTest.text}
                  </p>
                )}
              </div>
            </div>
          )}
        </section>
      </div>

      {dialog && (
        <CustomProviderDialog
          service="rerank"
          mode={dialog.mode}
          initial={dialog.mode === "edit" ? dialog.definition : null}
          protocols={protocols}
          definitions={draft.custom_providers || []}
          onCancel={() => setDialog(null)}
          onSave={saveCustom}
        />
      )}
    </div>
  );
}
