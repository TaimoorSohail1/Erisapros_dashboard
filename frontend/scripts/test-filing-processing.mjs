import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {runInNewContext} from 'node:vm';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import * as icons from 'lucide-react';
import ts from 'typescript';

const options={compilerOptions:{target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.CommonJS,jsx:ts.JsxEmit.React}};
const helpers={};
runInNewContext(ts.transpileModule(await readFile(new URL('../src/filingProcessing.ts',import.meta.url),'utf8'),options).outputText,{exports:helpers});
const component={};
runInNewContext(ts.transpileModule(await readFile(new URL('../src/ui/FilingProcessingNotice.tsx',import.meta.url),'utf8'),options).outputText,{
  React,exports:component,require:id=>id==='lucide-react'?icons:id==='../filingProcessing'?helpers:{formatDate:value=>value}
});
const filing={created_at:'2026-12-01T00:00:00',automation_status:'COMPLETED',processing_summary:{
  retry_available:true,is_reprocessing:false,skipped_broker_count:2,last_processed_at:'2026-12-10T00:00:00Z',
  last_duplicate_detected_at:'2026-12-14T00:00:00Z'},schedule_a_broker_rows:[{name:'Example broker'}],
  ftw_review:{schedule_a_broker_roster:{merge_actions:[{action:'SKIPPED',extracted_index:0,reason:'Ambiguous role'}]}}};
const render=f=>renderToStaticMarkup(React.createElement(component.FilingProcessingNotice,{filing:f,busy:false,onRetry(){}}));
const done=render(filing);
assert.match(done,/Completed/);
assert.match(done,/Some broker payments were skipped/);
assert.match(done,/Ambiguous role/);
assert.match(done,/not included in the verified update/);
assert.match(done,/existing record reused; processing was not restarted/);
assert.match(done,/Uploaded 2026-12-01T00:00:00Z/);
assert.doesNotMatch(done,/disabled=""|Decisions Needed|Approve/);
const active={...filing,processing_summary:{...filing.processing_summary,is_reprocessing:true,extraction_status:'QUEUED',retry_available:false}};
assert.equal(helpers.processingLabel(active),'Reprocessing queued');
assert.match(render(active),/disabled=""/);
assert.equal(helpers.processingLabel({...filing,status:'FAILED'}),'Processing failed');
assert.equal(helpers.processingLabel({...filing,ftw_send_operation_state:'VERIFYING'}),'Verifying FT Williams update');
assert.doesNotMatch(render({...filing,processing_summary:{...filing.processing_summary,skipped_broker_count:0}}),/Some broker payments were skipped/);
const dashboard=await readFile(new URL('../src/pages/DashboardPage.tsx',import.meta.url),'utf8');
const slice=dashboard.slice(dashboard.indexOf('function dashboardUpdateMode('),dashboard.indexOf('function automationPriority('));
const api=runInNewContext(ts.transpileModule(slice,{compilerOptions:{target:ts.ScriptTarget.ES2022}}).outputText+'\n({dashboardAutomationState,dashboardUpdateMode})',{automationIsActive:()=>false});
assert.equal(api.dashboardAutomationState(filing).label,'Completed');
assert.equal(api.dashboardAutomationState(active).label,'Processing');
const reviewPage=await readFile(new URL('../src/pages/FilingReviewPage.tsx',import.meta.url),'utf8');
const polling=reviewPage.slice(reviewPage.indexOf('const shouldPollReview ='),reviewPage.indexOf('\n  );',reviewPage.indexOf('const shouldPollReview ='))+6);
const poll=(f,paused=false)=>runInNewContext(ts.transpileModule(polling,options).outputText+'\nshouldPollReview',{
  filing:f,pollingPaused:paused,isProcessingStatus:()=>false,timedOutFtwRequest:null,id:'qa',pendingFtwSend:false});
assert.equal(poll(filing),false,'Completed runs can stop polling after cleanup.');
assert.equal(poll({...filing,import_reprocessing_job_id:'retry:finishing'}),true,'Keep polling until the retry owner releases its guard.');
assert.equal(poll({...filing,import_reprocessing_job_id:null}),false,'The next refresh stops polling and re-enables Retry.');
assert.equal(poll({...filing,import_reprocessing_job_id:'retry:finishing'},true),false,'Interactions still pause polling.');
console.log('Retesting progress, original upload date, informational skips and Completed preservation passed.');
