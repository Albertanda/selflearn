import test from "node:test";
import assert from "node:assert/strict";
import {readingParts, proseInFormula, remarkSubjectTypography, suspectSubscript} from "../lib/subject-typography";

test("only source-evidenced prose uses normal word spacing", () => {
  assert.equal(proseInFormula(String.raw`Equation for \boldsymbol{\mathit{S}}tring Vibration`), "Equation for String Vibration");
  for (const expression of ["Amodeldescribingstringvibration", "H_2O", "Ca^{2+}", "v=4\\,m/s", "A for x_1"]) {
    assert.equal(proseInFormula(expression), null);
  }
  assert.ok(suspectSubscript("strin<sub>g</sub>"));
  assert.equal(suspectSubscript("H<sub>2</sub>O"), false);
});

test("only exact allowed tags pair; code examples and attributes stay literal", () => {
  const html=(value: string)=>({type:"html",value});
  const code={type:"inlineCode",value:"<sub>"};
  const opaque=html('<em title="text">');
  const root={type:"paragraph",children:[html("<strong>"),html("<em>"),{type:"text",value:"x"},html("</em>"),html("</strong>"),code,opaque]};
  remarkSubjectTypography()(root);
  assert.deepEqual(root.children,[{type:"subjectTypography",data:{hName:"strong"},children:[{type:"subjectTypography",data:{hName:"em"},children:[{type:"text",value:"x"}]}]},code,opaque]);
});

test("cache table keeps blank cells, headers and breaks; fenced code and unsupported markup stay literal", () => {
  const table = "<table>\n<tr><th>x</th><td>a<br>b</td><td></td></tr>\n</table>";
  assert.deepEqual(readingParts(table), [{rows: [[{header:true,text:"x"},{header:false,text:"a\n\nb"},{header:false,text:""}]]}]);
  for (const literal of ["~~~html\n"+table+"\n~~~", table.replace("<td>",'<td colspan="2">')]) {
    assert.deepEqual(readingParts(literal), [{text:literal}]);
  }
});
