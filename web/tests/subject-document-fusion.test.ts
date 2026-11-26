import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import path from "node:path";
import test from "node:test";

const read = (rel: string) => readFileSync(path.join(process.cwd(), rel), "utf8");

test("DL04 client exposes explicit build, selection, publish and provenance calls", () => {
  const client = read("lib/subject-workbench.ts");
  for (const name of ["getDocumentFusion", "buildDocumentFusion", "selectDocumentFusion",
    "createDocumentFusionVisualJob", "getDocumentFusionJob", "publishDocumentFusion",
    "getMaterialFusionProvenance"]) {
    assert.match(client, new RegExp(name));
  }
  assert.match(client, /expected_fusion_revision/);
  assert.match(client, /expected_alignment_revision/);
  assert.match(client, /accept_partial/);
});

test("DL04 UI uses one panel with explicit candidate, manual and publish controls", () => {
  const panel = read("components/subjects/materials/DocumentFusionPanel.tsx");
  const dialog = read("components/subjects/materials/DocumentPairDialog.tsx");
  const preview = read("components/subjects/materials/MaterialTextPreview.tsx");
  assert.match(dialog, /DocumentFusionPanel/);
  assert.match(panel, /document-fusion-build/);
  assert.match(panel, /document-fusion-candidate/);
  assert.match(panel, /document-fusion-manual/);
  assert.match(panel, /fusion-save-batch/);
  assert.match(panel, /saveFusionSelections/);
  assert.match(panel, /document-fusion-publish/);
  assert.match(panel, /document-fusion-accept-partial/);
  assert.match(panel, /region_links/);
  assert.match(preview, /material-fusion-provenance/);
});
