import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

// Exercise the exported API against a failing external HTTP transport. Only
// authentication/environment wiring is replaced; decision code runs unchanged.
const source = fs.readFileSync(new URL('../src/api.ts', import.meta.url), 'utf8');
let compiled = ts.transpileModule(source, {compilerOptions: {module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022}}).outputText;
compiled = compiled.replace('import { getIdToken } from "./auth";', 'const getIdToken = async () => null;')
  .replaceAll('import.meta.env', '({PROD:false})');
globalThis.window = globalThis;
const temporary = fs.mkdtempSync(path.join(os.tmpdir(), 'erisapros-decision-api-'));
const modulePath = path.join(temporary, 'api.mjs');
fs.writeFileSync(modulePath, compiled);
const api = await import(pathToFileURL(modulePath).href);
fs.unlinkSync(modulePath);
fs.rmdirSync(temporary);
const requests = [];
globalThis.fetch = async (_url, options) => {
  requests.push(JSON.parse(options.body));
  if (requests.length < 3) throw new TypeError('Connection lost after the server accepted the choice');
  return new Response(JSON.stringify({operation_id:'same-durable-command', field_id:'field', state:'QUEUED', revision:1}), {status:202});
};
const result = await api.updateField('filing', 'field', '100', {decision:'KEEP_CURRENT', expectedRevision:0});
assert.equal(result.operation_id, 'same-durable-command');
assert.equal(requests.length, 3);
assert.ok(requests[0].request_id);
assert.ok(requests.every(r => JSON.stringify(r) === JSON.stringify(requests[0])), 'A lost acknowledgement must reuse the same command identity and payload');

let rejected = 0;
globalThis.fetch = async () => {rejected++; return new Response(JSON.stringify({detail:'Field changed'}), {status:409});};
await assert.rejects(api.updateField('filing','field','100'), e => e instanceof api.ApiRequestError && e.status === 409);
assert.equal(rejected, 1, 'A known stale decision must not be resubmitted');

globalThis.fetch = async () => {throw new TypeError('Offline');};
await assert.rejects(api.updateField('filing','field','100'), e => e instanceof api.FieldDecisionUnconfirmedError);
console.log('Decision transport recovers lost acknowledgements with one command identity; stale and unknown outcomes stay distinct.');
