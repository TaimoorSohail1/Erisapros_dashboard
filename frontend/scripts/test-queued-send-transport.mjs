import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
import ts from 'typescript';

const source=fs.readFileSync(new URL('../src/api.ts',import.meta.url),'utf8');
let compiled=ts.transpileModule(source,{compilerOptions:{module:ts.ModuleKind.ESNext,target:ts.ScriptTarget.ES2022}}).outputText;
compiled=compiled.replace('import { getIdToken } from "./auth";','const getIdToken = async () => null;')
  .replaceAll('import.meta.env','({PROD:false})');
globalThis.window=globalThis;
const temporary=fs.mkdtempSync(path.join(os.tmpdir(),'erisapros-queued-send-'));
const modulePath=path.join(temporary,'api.mjs');fs.writeFileSync(modulePath,compiled);
const api=await import(pathToFileURL(modulePath).href);
fs.unlinkSync(modulePath);fs.rmdirSync(temporary);
const requests=[];
globalThis.fetch=async (_url,options)=>{
  requests.push(options);
  if(requests.length<3)throw new TypeError('Acknowledgement lost after admission');
  return new Response(JSON.stringify({operation_id:'same-operation',state:'QUEUED'}),{status:202});
};
const result=await api.sendApprovedFTWilliamsUpdate('filing',{selected_field_ids:['field'],include_broker_updates:true});
assert.equal(result.operation_id,'same-operation');
assert.equal(requests.length,3);
assert.ok(JSON.parse(requests[0].body).request_id);
assert.ok(requests.every(r=>r.body===requests[0].body),'Network recovery must reuse the exact same command');
assert.equal(new Headers(requests[0].headers).get('Prefer'),'respond-async');
let calls=0;
globalThis.fetch=async ()=>{calls++;return new Response(JSON.stringify({detail:'Source changed'}),{status:409});};
await assert.rejects(api.sendApprovedFTWilliamsUpdate('filing',{}),e=>e instanceof api.ApiRequestError&&e.status===409);
assert.equal(calls,1);
globalThis.fetch=async ()=>{throw new TypeError('Offline');};
await assert.rejects(api.sendApprovedFTWilliamsUpdate('filing',{}),e=>e instanceof api.FTWSendUnconfirmedError);
console.log('Queued sends reuse one operation across lost acknowledgements; stale requests and unknown admission stay distinct.');
