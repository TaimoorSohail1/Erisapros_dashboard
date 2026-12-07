import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { runInNewContext } from "node:vm";
import ts from "typescript";

const source = await readFile(new URL("../src/pages/FilingReviewPage.tsx", import.meta.url), "utf8");
const ast = ts.createSourceFile("review.tsx", source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
let expression, hasValue;
function visit(node) {
  if (ts.isVariableDeclaration(node) && node.name.getText(ast) === "extracted") expression = node.initializer.getText(ast);
  if (ts.isFunctionDeclaration(node) && node.name?.text === "hasValue") hasValue = node.getText(ast);
  ts.forEachChild(node, visit);
}
visit(ast);
assert.ok(expression && hasValue);
const runtime = ts.transpileModule(`${hasValue}\nfunction countFound(reviewRelevantFields) { return (${expression}).length; }`, {
  compilerOptions: { target: ts.ScriptTarget.ES2022 },
}).outputText;
const countFound = runInNewContext(`${runtime}\ncountFound`);
const fields = [
  { value: "314", status: "MATCHED", priority: "HIGH" },
  { value: "000-69019", status: "LOW_CONFIDENCE", priority: "HIGH" },
  { value: "0", status: "MATCHED", priority: "IGNORE" },
  { value: "Yes", status: "MATCHED", priority: "IGNORE" },
  { value: "Not provided", status: "MISSING", priority: "LOW" },
  { value: "Unmapped text", status: "UNMAPPED", priority: "LOW" },
  { value: "", status: "MATCHED", priority: "MEDIUM" },
];
assert.equal(countFound(fields), 2, "Ignored defaults and missing placeholders must not inflate found fields; a held extracted value is still found.");
assert.equal(countFound([]), 0);
console.log("Review field coverage excludes ignored defaults, missing placeholders and unmapped values.");
