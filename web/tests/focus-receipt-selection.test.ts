import {strict as assert} from "node:assert";
import test from "node:test";
import {findReceiptQuotes, receiptSelection} from "../lib/courseware-preview";

test("a quote anchors to the original receipt across emoji, CRLF and duplicate text", () => {
  const span = {start:10, end:18, text:"点🗺\r\n边缘边缘"};
  assert.deepEqual(findReceiptQuotes(span, "边缘").map(m => [m.start,m.end]), [[14,16],[16,18]]);
  assert.deepEqual(findReceiptQuotes(span, "岸缘"), []);
  assert.deepEqual(receiptSelection(span, 0, 1), {start:10, end:11});
  assert.deepEqual(receiptSelection(span, 1, 3), {start:11, end:12});
  assert.deepEqual(receiptSelection(span, 4, 6), {start:14, end:16});
  assert.deepEqual(receiptSelection(span, 6, 8), {start:16, end:18});
  assert.equal(receiptSelection(span, 2, 3), null);
  assert.equal(receiptSelection(span, 4, 4), null);
  assert.equal(receiptSelection(span, 9, 12), null);
});
