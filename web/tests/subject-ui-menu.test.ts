import assert from "node:assert/strict";
import test from "node:test";

import { edgeEnabled, fitMenuPosition, stepEnabled } from "../components/ui/DropdownMenu";

test("menu keyboard traversal skips disabled rows and stops at the edge", () => {
  const disabled = [false, true, false, true, false];
  assert.equal(stepEnabled(0, disabled.length, disabled, 1), 2);
  assert.equal(stepEnabled(2, disabled.length, disabled, 1), 4);
  assert.equal(stepEnabled(4, disabled.length, disabled, 1), 4);
  assert.equal(stepEnabled(4, disabled.length, disabled, -1), 2);
  assert.equal(stepEnabled(0, disabled.length, disabled, -1), 0);
});

test("Home and End choose the first and last enabled action", () => {
  assert.equal(edgeEnabled([true, false, true, false], "first"), 1);
  assert.equal(edgeEnabled([true, false, true, false], "last"), 3);
  assert.equal(edgeEnabled([true, true], "first"), -1);
  assert.equal(edgeEnabled([], "last"), -1);
});

test("fixed menu position stays in the viewport and flips above a low trigger", () => {
  const nearBottom = fitMenuPosition(
    {top: 850, bottom: 880, left: 1000, right: 1024},
    {width: 224, height: 280},
    {width: 1024, height: 900},
  );
  assert.ok(nearBottom.top >= 8);
  assert.ok(nearBottom.top + 280 <= 900 - 8);
  assert.ok(nearBottom.left + nearBottom.width <= 1024 - 8);
  const nearLeft = fitMenuPosition(
    {top: 40, bottom: 64, left: 0, right: 24},
    {width: 224, height: 180},
    {width: 390, height: 844},
    "start",
  );
  assert.ok(nearLeft.left >= 8);
  assert.ok(nearLeft.left + nearLeft.width <= 390 - 8);
});
