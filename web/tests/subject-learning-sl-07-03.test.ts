import assert from "node:assert/strict";
import test from "node:test";

import { DEFAULT_MODEL_SERVICES, parseDefaultModelsResponse } from "../lib/default-models";
import { validateRerankDiagnostics } from "../lib/subject-learning";

test("rerank is a first-class default service but always starts unset", () => {
  assert.ok(DEFAULT_MODEL_SERVICES.includes("rerank"));
  const parsed = parseDefaultModelsResponse({
    revision: "rev",
    defaults: { rerank: null },
    services: {
      rerank: {
        kind: "model",
        profiles: [
          {
            profile_id: "rp",
            profile_name: "Gateway",
            provider: "jina_v1",
            provider_label: "Jina Rerank v1",
            models: [{ model_id: "rm", model_name: "Jina small" }],
          },
        ],
      },
    },
  });
  assert.equal(parsed.defaults.rerank, null);
  assert.equal(parsed.services.rerank.profiles.length, 1);
});

test("rerank diagnostics are strict about observed calls and usage", () => {
  const valid = {
    status: "degraded",
    calls: 1,
    input_tokens: null,
    output_tokens: null,
    usage_source: "unavailable",
    protocol: "cohere_v2",
    profile_id: "rp",
    model_id: "rm",
    elapsed_ms: 31,
    allow_subset: true,
  };
  assert.equal(validateRerankDiagnostics(valid).calls, 1);
  assert.throws(() => validateRerankDiagnostics({...valid, calls: 2}));
  assert.throws(() => validateRerankDiagnostics({...valid, protocol: "openai_rerank"}));
  assert.throws(() => validateRerankDiagnostics({...valid, status: "disabled"}));
  assert.throws(() => validateRerankDiagnostics({...valid, fake_body: "x"}));
});
