import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";

const source = await readFile(new URL("../src/pages/FilingReviewPage.tsx", import.meta.url), "utf8");
const styles = await readFile(new URL("../src/styles.css", import.meta.url), "utf8");
const types = await readFile(new URL("../src/types.ts", import.meta.url), "utf8");
const qaHarness = await readFile(new URL("./qa-review.tsx", import.meta.url), "utf8");

assert.match(types, /export interface FTWilliamsUpdateReceipt/, "The API contract must type the verified FT Williams receipt.");
assert.match(types, /update_receipt\?: FTWilliamsUpdateReceipt \| null/, "A filing review must expose its persisted update receipt.");
assert.match(source, /function FTWUpdateSuccessNotice[\s\S]*?review\.update_receipt/, "The verified success surface must use the persisted receipt.");
assert.match(source, /New Schedule A created/, "The receipt must identify a newly created Schedule A.");
assert.match(source, /Existing Schedule A updated/, "The receipt must identify an updated Schedule A.");
assert.match(source, /Verified by FT Williams/, "The receipt must state that FT Williams read-back verified the update.");
assert.match(source, /Open in FT Williams/, "The receipt must link to the FT Williams destination.");
assert.match(source, /View verified PDF/, "The receipt must expose generated PDF evidence when available.");
assert.match(source, /const \[auditPdfBusy, setAuditPdfBusy\] = useState\(false\)/, "Opening verified evidence must have an explicit loading state.");
assert.match(source, /async function viewFtwAuditPdf[\s\S]*?setAuditPdfBusy\(true\)[\s\S]*?await openFTWilliamsAuditPDF\(id\)[\s\S]*?finally[\s\S]*?setAuditPdfBusy\(false\)/, "The verified PDF loader must cover the complete request lifecycle.");
assert.match(source, /disabled=\{auditPdfBusy\}[\s\S]*?InlineLoader label="Preparing verified PDF"/, "The verified PDF button must disable itself and show progress while opening evidence.");
assert.match(source, /<th>Sent<\/th>[\s\S]*?<th>FT Williams returned<\/th>[\s\S]*?<th>Status<\/th>/, "The receipt must show sent and returned field values with status.");
assert.match(source, /result\.returned_value == null \? "Not returned" : result\.returned_value \|\| "Blank"/, "Missing observation data must remain distinct from an explicitly returned blank.");
assert.match(source, /isVerifiedFTWilliamsUpdate\(review\)/, "The receipt must remain gated by verified read-back success.");
assert.match(source, /verifiedUpdateComplete \? \([\s\S]*?FT Williams verified[\s\S]*?verifiedNoChangeComplete \? \([\s\S]*?No changes needed[\s\S]*?: \([\s\S]*?Send to FT Williams/, "A completed update or verified no-change result must replace the send action with its accurate outcome.");
assert.match(source, /key: "REVIEW"[\s\S]*?state: updateSent \? "done"/, "A verified update must show the review workflow step as complete.");
assert.match(styles, /\.ftw-update-receipt-details/, "The receipt field evidence must have a responsive details surface.");
assert.match(qaHarness, /scenario === "verified-update"/, "Visual QA must include a read-only verified update receipt scenario.");

console.log("Verified FT Williams update receipt contracts passed.");

// Render the actual workflow dialog: a verified partial submission must not be
// described as failed verification or full filing completion.
const {default: React} = await import('react');
const {renderToStaticMarkup} = await import('react-dom/server');
const {runInNewContext} = await import('node:vm');
const {default: ts} = await import('typescript');
const icons = await import('lucide-react');
const ast = ts.createSourceFile('review.tsx',source,ts.ScriptTarget.Latest,true,ts.ScriptKind.TSX);
const names = ['isVerifiedFTWilliamsUpdate','isVerifiedFTWilliamsSubmission','timedOutFtwResultToast','WorkflowDetailDialog','WorkflowStatus','WorkflowActivity'];
const selected = ast.statements.filter(node=>ts.isFunctionDeclaration(node)&&names.includes(node.name?.text));
const runtime = ts.transpileModule(selected.map(node=>node.getText(ast)).join('\n'),{
  compilerOptions:{jsx:ts.JsxEmit.React,target:ts.ScriptTarget.ES2022,module:ts.ModuleKind.None},
}).outputText;
const components=runInNewContext(`${runtime}\n({WorkflowDetailDialog,isVerifiedFTWilliamsUpdate,timedOutFtwResultToast})`,{
  React,...icons,useRef:React.useRef,useState:React.useState,useDialogFocus(){},
  textValue:value=>value==null?'':String(value),scheduleACreationIdentity:()=>({}),
  formatScheduleAMatch:()=>'',ftwEditCheckOutcome:()=>null,
});
const verified={status:'UPDATE_SENT',update_verification_attempted:true,update_verification_success:true,
  update_access_status:'GRANTED',update_attempted_count:5,update_confirmed_count:5,update_remaining_count:0};
function dialog(review,options={}){return renderToStaticMarkup(React.createElement(components.WorkflowDetailDialog,{
  filing:{file_name:'Case.pdf',ftw_review:review,...options.filing},step:'FTW_UPDATE',scheduleCandidates:[],
  actionRequiredCount:2,foundCount:28,totalFields:32,willUpdateCount:0,ftwCurrentLoaded:true,
  ...options.props,
}));}
const partial=dialog({...verified,update_progress:'PARTIAL',decision_required_count:2});
assert.match(partial,/Selected updates verified/);
assert.match(partial,/filing incomplete/);
assert.doesNotMatch(partial,/verification needs attention|Update not yet verified|>Update verified</);
assert.equal(components.isVerifiedFTWilliamsUpdate({...verified,update_progress:'PARTIAL'}),false);
const refreshedPartial={...verified,status:'CURRENT_QUERIED',update_progress:'PARTIAL',
  current_query_success:true,current_query_complete:true,year:'2025',ftw_seq_no:'4',
  update_receipt:{receipt_id:'existing-verified',year:'2025',ftw_seq_no:'4',action:'SCHEDULE_A_CREATED'}};
assert.match(dialog(refreshedPartial),/Selected updates verified/,
  'A fresh query that preserves successful readback must retain credit for verified partial writes.');
assert.doesNotMatch(dialog(refreshedPartial),/verification needs attention|Update not yet verified/);
assert.equal(components.isVerifiedFTWilliamsUpdate({...refreshedPartial,update_progress:'COMPLETE'}),false,
  'Historical verified writes cannot establish completion of a refreshed comparison.');
for(const override of [
  {active_failure:true},{current_query_success:false},{current_query_complete:false},
  {update_receipt:null},{year:'2026'},{ftw_seq_no:'8'},
  {status:'UPDATE_UNKNOWN'},{update_verification_success:false},
])assert.doesNotMatch(dialog({...refreshedPartial,...override}),/Selected updates verified/);
const complete=dialog({...verified,update_progress:'COMPLETE'});
assert.match(complete,/>Update verified</);
assert.doesNotMatch(complete,/filing incomplete/);
const failed=dialog({...verified,update_progress:'PENDING',update_verification_success:false});
assert.match(failed,/verification needs attention/);
assert.doesNotMatch(failed,/Selected updates verified/);
const conflictsOnly=dialog({status:'CURRENT_QUERIED',decision_required_count:2});
assert.match(conflictsOnly,/Conflicts need review/);
assert.doesNotMatch(conflictsOnly,/Ready to send/,'A filing with only conflicts has no eligible update to send.');
for (const review of [
  {status:'CURRENT_QUERIED',schedule_a_match:null,will_update_count:10},
  {status:'CURRENT_QUERIED',decision_required_count:3,will_update_count:5},
]) {
  const held=dialog(review,{filing:{automation_status:'ACTION_NEEDED'},
    props:{willUpdateCount:review.will_update_count,ftwReadyToSend:true}});
  assert.match(held,/Action needed before sending/);
  assert.doesNotMatch(held,/Ready to send/,'Potential changes are not proof that backend prerequisites passed.');
}
const manualPending=dialog({status:'CURRENT_QUERIED'},{filing:{automation_status:'DISABLED'},
  props:{willUpdateCount:5,ftwReadyToSend:true}});
assert.match(manualPending,/Selected changes need checks/);
assert.doesNotMatch(manualPending,/Ready to send/);
assert.match(dialog({status:'CURRENT_QUERIED'},{filing:{automation_status:'SAFE_TO_SEND'},
  props:{willUpdateCount:5,ftwReadyToSend:true}}),/Ready to send/);
console.log('Partial submission dialog distinguishes verified writes from filing completion.');

assert.equal(typeof components.timedOutFtwResultToast,'function');
const pending={filingId:'case',previousReceiptId:'before'};
const saved={id:'case',ftw_review:{...verified,update_progress:'PARTIAL',update_receipt:{receipt_id:'after'}}};
const recovered=components.timedOutFtwResultToast(saved,pending);
assert.match(recovered.title,/Selected updates verified/);
assert.match(recovered.message,/filing.*incomplete/);
assert.equal(recovered.tone,'success');
assert.equal(components.timedOutFtwResultToast({...saved,id:'other'},pending),null);
for(const review of [
  {...saved.ftw_review,update_receipt:{receipt_id:'before'}},
  {...saved.ftw_review,update_receipt:null},
  {...saved.ftw_review,update_verification_success:false},
  {...saved.ftw_review,active_failure:true},
  {...saved.ftw_review,status:'UPDATE_UNKNOWN'},
])assert.equal(components.timedOutFtwResultToast({...saved,ftw_review:review},pending),null,
  'Only a new receipt with successful persisted readback can clear an uncertain timeout.');
assert.match(components.timedOutFtwResultToast({...saved,ftw_review:{...saved.ftw_review,update_progress:'COMPLETE'}},pending).title,/FT Williams update verified/);
assert.match(source,/Boolean\(timedOutFtwRequest\?\.filingId === id\)/,'A timed-out request must keep read-only result polling active even if other fields need review.');
assert.match(source,/10 \* 60_000/,'Timeout recovery polling must be bounded.');
console.log('Timeout recovery requires a fresh verified receipt and keeps partial work explicit.');
