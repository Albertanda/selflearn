import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("DL03 pair DTO keeps one primary-only logical source without fusion", () => {
  const dto = read("lib/subject-document-pairs.ts");
  assert.match(dto, /effective_material_id: string \| null/);
  assert.match(dto, /fused: boolean/);
  assert.match(dto, /index_rule: "primary_only_no_fusion" \| "effective_only"/);
  assert.match(dto, /index_notice/);
  assert.match(dto, /alignmentHasUnresolved/);
});

test("DL03 client exposes explicit read, plan and confirmation calls", () => {
  const client = read("lib/subject-workbench.ts");
  for (const name of [
    "listDocumentPairs",
    "getDocumentPairSources",
    "getDocumentPairAlignment",
    "planDocumentPairAlignment",
    "saveDocumentPairAlignment",
    "changeDocumentPairPrimary",
    "dissolveDocumentPair",
  ]) {
    assert.match(client, new RegExp(name));
  }
  assert.match(client, /expected_alignment_revision/);
  assert.match(client, /source_set_digest/);
});

test("DL03 UI exposes pair, physical list, region and confirmation controls", () => {
  const dialog = read("components/subjects/materials/DocumentPairDialog.tsx");
  const panel = read("components/subjects/materials/DocumentAlignmentPanel.tsx");
  const index = read("components/subjects/materials/IndexBuildDialog.tsx");
  const row = read("components/subjects/materials/MaterialRow.tsx");
  assert.match(dialog, /document-pair-create-button/);
  assert.match(dialog, /document-pair-set-primary/);
  assert.match(dialog, /document-pair-unpair/);
  assert.match(dialog, /DocumentAlignmentPanel/);
  assert.match(dialog, /dirty && !window\.confirm\(t\("subjectDocumentPairs\.draftUnsaved"\)\)/);
  assert.match(panel, /document-pair-source-list/);
  assert.match(panel, /document-alignment-bbox/);
  assert.match(panel, /document-alignment-repair/);
  assert.match(panel, /document-alignment-confirm/);
  assert.match(panel, /currentPrimaryNotice/);
  assert.match(index, /index-document-pair-notice/);
  assert.match(row, /pair-document/);
});
