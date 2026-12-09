import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {createRequire} from 'node:module';
import {runInNewContext} from 'node:vm';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import ts from 'typescript';
const require=createRequire(import.meta.url);
const source=await readFile(new URL('../src/ui/AttachmentCountNotice.tsx',import.meta.url),'utf8');
const exports={};
runInNewContext(ts.transpileModule(source,{compilerOptions:{jsx:ts.JsxEmit.ReactJSX,module:ts.ModuleKind.CommonJS}}).outputText,{exports,require});
const render=status=>renderToStaticMarkup(React.createElement(exports.AttachmentCountNotice,{status}));
assert.equal(render(null),'');assert.equal(render({state:'NOT_CHECKED'}),'');
for(const count of [0,7])assert.match(render({state:'VERIFIED',expected_count:count}),new RegExp(`attached: ${count} — verified`));
for(const state of ['PENDING','UNAVAILABLE']){
 const html=render({state,expected_count:7,reason:'Fresh inventory unavailable.'});
 assert.match(html,/attachment count pending/);assert.match(html,/Other verified updates are retained/);
 assert.doesNotMatch(html,/button|Decisions Needed|Needs review|>.*— verified</);
}
console.log('Attachment counts display verified zero/nonzero and independent pending status without approval controls.');
