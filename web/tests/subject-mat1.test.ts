import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";

import { sanitizeSubjectMarkdown } from "../lib/subject-display";
import { SubjectWorkbenchClient } from "../lib/subject-workbench";

test("subject display blocks Markdown images but keeps code and originals", () => {
  const source = [
    "正文 $x^2$ ![tracking](https://tracker.example/pixel.png)",
    "![ref][logo]",
    "`![inline](https://bad.example/x.png)`",
    "```md",
    "![fenced](https://bad.example/y.png)",
    "```",
  ].join("\n");
  const display = sanitizeSubjectMarkdown(source);
  assert.match(display, /正文 \$x\^2\$ \[图片已阻止：tracking\]/);
  assert.match(display, /\[图片已阻止：ref\]/);
  assert.match(display, /`!\[inline\]\(https:\/\/bad\.example\/x\.png\)`/);
  assert.match(display, /```md\n!\[fenced\]\(https:\/\/bad\.example\/y\.png\)\n```/);
  assert.doesNotMatch(display, /!\[tracking\]/);
  assert.doesNotMatch(display, /!\[ref\]\[logo\]/);
  assert.equal(source.includes("![tracking]"), true, "the storage string is untouched");
});

test("subject display leaves currency pairs and real formulas distinct", () => {
  const display = sanitizeSubjectMarkdown("金额 $5 and $10 不应当作公式；单价 $7 元；正题 $2x+1$、$5$ 与 $5 + x$。");
  assert.ok(display.includes("\\$5 and \\$10"));
  assert.ok(display.includes("\\$7 元"));
  assert.match(display, /\$2x\+1\$/);
  assert.match(display, /\$5\$/);
  assert.match(display, /\$5 \+ x\$/);
});

test("upload sends file-index metadata and project binding in multipart", async () => {
  const seen: {url: string; form: FormData}[] = [];
  const client = new SubjectWorkbenchClient(async (input, init) => {
    seen.push({url: String(input), form: init?.body as FormData});
    return new Response(JSON.stringify({
      materials: [], job: null, catalog_revision: "cat_new", meta_revision: "meta_new", items: [],
    }), {status: 202, headers: {"Content-Type": "application/json"}});
  }, "subject A");
  await client.upload({
    kind: "assignment",
    files: [new File(["a"], "a.txt"), new File(["b"], "b.txt")],
    expectedRevision: "cat_old",
    fileMetadata: [
      {file_index: 0, display_name: "第一份", note: "备注一"},
      {file_index: 1, note: "备注二"},
    ],
    itemId: "itm_1",
    itemExpectedRevision: "itmrev_1",
    requestId: "11111111-1111-4111-8111-111111111111",
  });
  assert.equal(seen[0].url, "/api/v1/subjects/subject%20A/materials/upload");
  const metadata = JSON.parse(String(seen[0].form.get("file_metadata_json")));
  assert.deepEqual(metadata, [
    {file_index: 0, display_name: "第一份", note: "备注一"},
    {file_index: 1, note: "备注二"},
  ]);
  assert.equal(seen[0].form.get("item_id"), "itm_1");
  assert.equal(seen[0].form.get("item_expected_revision"), "itmrev_1");
  assert.equal(seen[0].form.get("new_item"), null);
});

test("project and presentation clients use optimistic metadata revisions", async () => {
  const calls: {url: string; method: string; body: Record<string, unknown>}[] = [];
  const client = new SubjectWorkbenchClient(async (input, init) => {
    const url = String(input);
    const method = String(init?.method || "GET");
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    calls.push({url, method, body});
    return new Response(JSON.stringify({
      item: {item_id: "itm_1", kind: "assignment", title: "作业1", note: "", revision: "itmrev_1",
        position: 0, members: [], missing_member_ids: [], missing_count: 0,
        created_at: "2026-10-29T00:00:00Z", updated_at: "2026-10-29T00:00:00Z"},
      meta_revision: "meta_new",
      material_id: "mat_a",
      presentation: {display_name: "显示名", note: "备注", meta_revision: "filerev_1", item: null},
    }), {status: 200, headers: {"Content-Type": "application/json"}});
  }, "s1");
  await client.createMaterialItem({
    kind: "assignment", title: "作业1", materialIds: ["mat_a", "mat_b"],
    expectedMetaRevision: "meta_old", requestId: "11111111-1111-4111-8111-111111111111",
  });
  assert.equal(calls[0].method, "POST");
  assert.equal(calls[0].url, "/api/v1/subjects/s1/material-items");
  assert.equal(calls[0].body.expected_meta_revision, "meta_old");
  assert.deepEqual(calls[0].body.material_ids, ["mat_a", "mat_b"]);
  await client.updateMaterialItem("itm_1", {
    title: "作业1改", materialIds: ["mat_b", "mat_a"], position: 1,
    expectedMetaRevision: "meta_new",
  });
  assert.equal(calls[1].method, "PATCH");
  assert.equal(calls[1].url, "/api/v1/subjects/s1/material-items/itm_1");
  assert.deepEqual(calls[1].body.material_ids, ["mat_b", "mat_a"]);
  assert.equal(calls[1].body.position, 1);
  await client.deleteMaterialItem("itm_1", {expectedMetaRevision: "meta_2"});
  assert.equal(calls[2].method, "DELETE");
  assert.equal(calls[2].body.expected_meta_revision, "meta_2");
  await client.updateMaterialPresentation("mat_a", {
    displayName: null, note: "新备注", expectedMetaRevision: "meta_3",
  });
  assert.equal(calls[3].url, "/api/v1/subjects/s1/materials/mat_a/presentation");
  assert.equal(calls[3].body.display_name, null);
  assert.equal(calls[3].body.note, "新备注");
});

test("preview clients send opaque cursors and bounded limits", async () => {
  const seen: string[] = [];
  const client = new SubjectWorkbenchClient(async input => {
    seen.push(String(input));
    const item = String(input).includes("material-items");
    return new Response(JSON.stringify(item ? {
      item_id: "itm_1", item_revision: "itmrev_1", title: "作业1", note: "", kind: "assignment",
      preview_revision: "prev_1", members: [], missing_member_ids: [], sections: [],
      next_cursor: null, total_blocks: 0, total_chars: 0, total_units: 0, read_only_reason: "x",
    } : {
      material_id: "mat_a", filename: "a.txt", display_name: null, kind: "textbook",
      text_revision: "auto_1", effective_text_signature: "sig", origin: "plain_text",
      quality: "complete", quality_reasons: [], quality_pages: [], quality_summary: {},
      read_only_reason: "x", blocks: [], next_cursor: null, total_blocks: 0,
      total_chars: 0, status: "available",
    }), {status: 200, headers: {"Content-Type": "application/json"}});
  }, "s1");
  await client.getMaterialTextPreview("mat_a", "cur+1", 100);
  await client.getItemTextPreview("itm_1", "cur 2", 50);
  assert.match(seen[0], /\/materials\/mat_a\/text-preview\?limit=100&cursor=cur%2B1$/);
  assert.match(seen[1], /\/material-items\/itm_1\/text-preview\?limit=50&cursor=cur\+2$/);
});


test("all required SUB-MAT1 math surfaces use the shared safe renderer", () => {
  const files = [
    "components/subjects/materials/MaterialTextPreview.tsx",
    "components/subjects/study-index/StudyResultBrowser.tsx",
    "components/subjects/wrongbook/WrongBookQuestionLink.tsx",
    "components/subjects/wrongbook/WrongBookPanel.tsx",
    "components/subjects/lectures/LectureWorkspace.tsx",
    "components/subjects/lectures/ExamPointsPanel.tsx",
  ];
  for (const relative of files) {
    const source = readFileSync(path.join(process.cwd(), relative), "utf8");
    assert.match(source, /SubjectTextRenderer/, relative);
    assert.doesNotMatch(source, /dangerouslySetInnerHTML/, relative);
  }
  const renderer = readFileSync(path.join(process.cwd(), "components/subjects/SubjectTextRenderer.tsx"), "utf8");
  assert.match(renderer, /enableMath/);
  assert.match(renderer, /allowHtml=\{false\}/);
  assert.match(renderer, /enableMermaid=\{false\}/);
  assert.match(renderer, /sanitizeSubjectMarkdown/);
  assert.match(renderer, /subject-text-fallback/);
});

test("multiple numeric formulas survive currency handling exactly", () => {
  for (const source of ["$5 + x$ and $10 + y$", "$2$ and $3$", "先 $5 x$，再 $10 y$"]) {
    assert.equal(sanitizeSubjectMarkdown(source), source);
  }
});
