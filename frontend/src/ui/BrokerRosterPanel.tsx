import { useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import type { BrokerIdentityReviewRequest, BrokerRosterReviewRequest, ScheduleABrokerRow, ScheduleABrokerRosterReview, FTWilliamsReview } from '../types';

type Disclosure = ScheduleABrokerRosterReview['other_disclosures'][number];
type Item = { source: string; row: ScheduleABrokerRow; included: boolean; disclosure?: Disclosure;
  treatment?: 'INCLUDED' | 'SUPPORTING_ONLY' | 'UNRESOLVED' };
type Draft = { items: Item[]; sourceRows: ScheduleABrokerRow[]; roster?: ScheduleABrokerRosterReview | null;
  context: string; dirty: boolean; emptyEvidence: string };
const moneyText = (value?: string | null) => {
  const text = String(value ?? '').replace(/[$,\s]/g, '');
  return /^\(.*\)$/.test(text) ? '-' + text.slice(1, -1) : text;
};
const cents = (value?: string | null): bigint | null => {
  const match = /^([+-]?)(\d+)(?:\.(\d{1,2}))?$/.exec(moneyText(value));
  return match ? (match[1] === '-' ? -1n : 1n) * (BigInt(match[2]) * 100n + BigInt((match[3] ?? '').padEnd(2, '0'))) : null;
};
const formatMoney = (value?: string | null) => {
  const amount = cents(value);
  if (amount === null) return 'Unconfirmed';
  const absolute = amount < 0n ? -amount : amount;
  return `${amount < 0n ? '-' : ''}$${new Intl.NumberFormat('en-US').format(absolute / 100n)}.${String(absolute % 100n).padStart(2,'0')}`;
};
const purpose = (row: ScheduleABrokerRow) => {
  const commission = cents(row.commission_total), fees = cents(row.fee_total);
  if (commission === null || fees === null) return 'Unclassified';
  return commission !== 0n && fees !== 0n ? 'COMMISSIONS AND FEES' : fees !== 0n ? 'FEES' : commission !== 0n ? 'COMMISSIONS' : 'COMMISSION';
};
const address = (row: ScheduleABrokerRow) => [row.address_line_1, row.address_line_2, row.city, row.state, row.zip_code].filter(Boolean).join(', ');
const partialAddress = (row: ScheduleABrokerRow) =>
  (['address_line_1','address_line_2','city','state','zip_code'] as const).some(key => String(row[key] ?? '').trim())
  && (['address_line_1','city','state','zip_code'] as const).some(key => !String(row[key] ?? '').trim());
const addressAccepted = (row: ScheduleABrokerRow) => (row.validation_results ?? []).some(v => v.validator === 'reviewer_partial_address_confirmation' && v.status === 'PASS');
const currentValue = (row: Record<string, unknown>, name: string) => String(Object.entries(row)
  .find(([tag]) => new RegExp(`^${name}(?:XX|\\d{1,2})$`).test(tag))?.[1] ?? '');

function makeDraft(rows: ScheduleABrokerRow[], roster?: ScheduleABrokerRosterReview | null): Draft {
  const disclosures = roster?.other_disclosures ?? [];
  const items: Item[] = rows.map((row, index) => {
    const previous = roster?.reviewer_confirmation?.row_sources[index];
    const disclosure = previous?.startsWith('DISCLOSURE:') ? disclosures.find(d => `DISCLOSURE:${d.id}` === previous) : undefined;
    return { source: disclosure ? previous! : `SOURCE:${index}`, row: { ...row }, included: true,
      disclosure, treatment: disclosure ? 'INCLUDED' : undefined };
  });
  disclosures.forEach((disclosure, index) => {
    if (items.some(item => item.source === `DISCLOSURE:${disclosure.id}`)) return;
    const treatment = roster?.reviewer_confirmation?.disclosure_decisions[disclosure.id ?? ''] ?? 'UNRESOLVED';
    items.push({ source: `DISCLOSURE:${disclosure.id ?? `missing-${index}`}`, disclosure, treatment, included: false,
      row: { name: disclosure.name ?? '', commission_total: null, fee_total: null, organization_code: '3', source_page: disclosure.page } });
  });
  return { items, sourceRows: rows, roster, context: roster?.review_context_sha256 ?? '', dirty: false, emptyEvidence: '' };
}
function itemProblem(item: Item, acceptPartial = false): string | null {
  if (item.disclosure && (!item.disclosure.id || item.treatment === 'UNRESOLVED')) return 'Confirm this payment’s Schedule A treatment and classification.';
  if (!item.included) return null;
  const commission = cents(item.row.commission_total), fees = cents(item.row.fee_total);
  if (commission === null || fees === null) return 'Confirm commission and fee amounts. Unknown amounts stay unconfirmed.';
  if (item.disclosure && (cents(item.disclosure.amount) === null || commission + fees !== cents(item.disclosure.amount))) return `Commission plus fees must equal the original ${formatMoney(item.disclosure.amount)}.`;
  if (!item.row.name.trim()) return 'Complete the broker name.';
  if (!acceptPartial && partialAddress(item.row) && !addressAccepted(item.row)) return 'Address is incomplete. Complete it or choose Save and send as-is.';
  return null;
}

function identityChoiceApplies(item: Item, view: Draft) {
  const index = Number(item.source.slice(7));
  const group = view.roster?.identity_groups?.find(g => g.choice && g.confirmed_by && g.source_indexes.includes(index));
  if (!group) return false;
  return group.source_indexes.every(i => {
    const member = i === index ? item : view.items.find(candidate => candidate.source === `SOURCE:${i}`);
    if (!member?.included) return group.choice === 'SEPARATE';
    const original = view.sourceRows[i];
    return Boolean(original) && (['name','address_line_1','address_line_2','city','state','zip_code'] as const)
      .every(key => String(member.row[key] ?? '').trim() === String(original[key] ?? '').trim())
      && cents(member.row.commission_total) === cents(original.commission_total)
      && cents(member.row.fee_total) === cents(original.fee_total);
  });
}
function blockingSourceIssues(item: Item, view: Draft) {
  if (!item.included || !item.source.startsWith('SOURCE:')) return [];
  const original = view.sourceRows[Number(item.source.slice(7))];
  // Whole-list confirmation resolves these four checks on the server. Other
  // source errors survive a draft edit and must remain visible here too.
  const reviewable = new Set(['complete_source_broker_roster', 'payment_classification_ambiguity',
    'business_rule_confirmation', 'source_section_ambiguity', 'broker_partial_address',
    'source_zip_shape', 'printed_recipient_address_unreadable', 'broker_address_semantics']);
  const code=String(item.row.organization_code ?? '').trim() || '3';
  const orgCorrected=/^0?\d$/.test(code) && code !== String(original?.organization_code ?? '').trim();
  return (original?.validation_results ?? []).filter(issue => issue.status === 'ERROR' && !reviewable.has(issue.validator)
    && !(issue.validator === 'source_organization_code_shape' && orgCorrected)
    && !(issue.validator === 'recipient_identity_ambiguity' && identityChoiceApplies(item, view)));
}
const paymentValidators=new Set(['broker_total_reconciliation','broker_column_semantics','broker_commission_components','source_component_total','incomplete_source_compensation_table']);
const manualSourceValidators=new Set(['source_evidence',...paymentValidators].filter(value=>value!=='broker_total_reconciliation'));
const needsReconciliation = (issue: { validator: string }) => paymentValidators.has(issue.validator);
function paymentAllocation(view: Draft) {
  const source = view.roster?.payment_reconciliation;
  if (!source?.required && !view.sourceRows.some(row => row.validation_results?.some(v => v.status === 'ERROR' && needsReconciliation(v)))) return null;
  const expected = [cents(source?.expected_commission), cents(source?.expected_fees)];
  view.items.filter(item => item.included && item.disclosure?.payment_category === 'ADDITIONAL_COMPENSATION').forEach(item => {
    (['commission_total','fee_total'] as const).forEach((key,index) => {
      const amount = cents(item.row[key]);
      expected[index] = expected[index] !== null && amount !== null ? expected[index]! + amount : null;
    });
  });
  const allocated = (['commission_total','fee_total'] as const).map(key => {
    const amounts = view.items.filter(item => item.included).map(item => cents(item.row[key]));
    return amounts.some(value => value === null) ? null : amounts.reduce<bigint>((sum,value) => sum + value!,0n);
  });
  const available = expected.every(value => value !== null) && allocated.every(value => value !== null);
  return {source, expected, allocated, balanced: available && expected.every((value,index) => value === allocated[index]),
    remaining: expected.map((value,index) => value !== null && allocated[index] !== null ? value - allocated[index]! : null)};
}
const moneyCents = (value: bigint | null) => value === null ? 'Unconfirmed' : formatMoney(`${value < 0n ? '-' : ''}${(value < 0n ? -value : value) / 100n}.${String((value < 0n ? -value : value) % 100n).padStart(2,'0')}`);
function sourceIssueMessage(issue: { validator: string; reason?: string }) {
  if (issue.validator === 'recipient_identity_ambiguity') return 'Confirm whether these entries belong to one broker or separate recipients. Their addresses differ.';
  return issue.reason || 'A source check needs correction before this broker can be approved.';
}
function sourceProblem(view: Draft) {
  const issue = view.items.flatMap(item => blockingSourceIssues(item, view))[0];
  return issue ? sourceIssueMessage(issue) : null;
}

export function BrokerRosterPanel({ busy, currentRows, roster, rows, onSaveReview, onRefreshReview, onReviewDestination, onSaveIdentityReview }: {
  busy: boolean; currentRows: Record<string, unknown>[]; roster?: ScheduleABrokerRosterReview | null; rows: ScheduleABrokerRow[];
  onSaveReview: (rows: ScheduleABrokerRow[], review: BrokerRosterReviewRequest) => Promise<boolean>;
  onRefreshReview?: () => Promise<FTWilliamsReview>;
  onReviewDestination?: () => void;
  onSaveIdentityReview?: (request: BrokerIdentityReviewRequest) => Promise<FTWilliamsReview | null>;
}) {
  const [draft, setDraft] = useState<Draft | null>(null);
  const [editing, setEditing] = useState<{ index: number; item: Item | null; emptyEvidence: string } | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const [message, setMessage] = useState('');
  const [sourceVerified, setSourceVerified] = useState(false);
  const [approvedContext, setApprovedContext] = useState('');
  const [identityEditing, setIdentityEditing] = useState<{ groupId: string; choice: '' | 'SAME' | 'SEPARATE'; addressIndex: string; verified: boolean } | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const approvalInFlight = useRef(false);
  const identityInFlight = useRef(false);
  const identityHeading = useRef<HTMLHeadingElement>(null);
  const view = draft ?? makeDraft(rows, roster);
  const automatic = roster?.write_strategy === 'MERGE' && !draft?.dirty;
  const stale = Boolean(draft && draft.context !== roster?.review_context_sha256);
  const destinationProblem = view.roster?.destination_ready === false ? view.roster.destination_reason || 'Select and refresh the correct Schedule A before approving brokers.' : null;
  const reconciliationIndex = view.items.findIndex(item => blockingSourceIssues(item, view).some(needsReconciliation));
  const canOpenReconciliation = !stale && !destinationProblem && reconciliationIndex >= 0;
  const canSubmitReconciliation = canOpenReconciliation && view.dirty && paymentAllocation(view)?.balanced
    && !view.items.some(item => itemProblem(item) || blockingSourceIssues(item, view).some(issue => !needsReconciliation(issue)));
  const rowProblemIndex = view.items.findIndex(item => itemProblem(item) || blockingSourceIssues(item, view)
    .some(issue => !needsReconciliation(issue) || !canSubmitReconciliation));
  const problem = stale ? 'Source or FTWilliam data changed. Cancel edits and reopen Edit to refresh.' :
    destinationProblem ?? (automatic ? null : sourceProblem(view) ?? view.items.map(item => itemProblem(item)).find(Boolean) ?? (!view.items.some(item => item.included) && !view.emptyEvidence.trim() ? 'Confirm the complete source broker list before replacing current brokers.' : null));
  const approved = !problem && !draft?.dirty && (automatic || roster?.mode === 'REPLACE' || Boolean(approvedContext && approvedContext === roster?.review_context_sha256));
  const statusProblem = problem ?? (!approved && !draft?.dirty && roster?.mode === 'PRESERVE' ? roster.reasons?.[0] : null);
  const skippedCount = automatic ? (roster?.merge_actions ?? []).filter(action => action.action === 'SKIPPED').length : 0;
  const shortStatus = stale ? 'Broker data changed. Refresh to continue.' : destinationProblem
    ? 'Choose the correct FT Williams record to continue.' : statusProblem ? 'Check broker details to continue.'
    : automatic ? 'Broker updates run automatically.' : approved ? 'Broker list approved.' : 'Ready to continue.';
  const disabled = busy || pending;
  useEffect(() => { if (editing) { heading.current?.focus(); heading.current?.scrollIntoView({ block: 'nearest' }); } }, [Boolean(editing)]);
  useEffect(() => { if (identityEditing) { identityHeading.current?.focus(); identityHeading.current?.scrollIntoView({ block: 'nearest' }); } }, [Boolean(identityEditing)]);
  if (!rows.length && !roster && !currentRows.length) return null;

  async function refreshedDraft(): Promise<Draft> {
    const fresh = onRefreshReview ? await onRefreshReview() : null;
    const next = makeDraft(fresh?.schedule_a_broker_rows ?? rows, fresh?.schedule_a_broker_roster ?? roster);
    if (draft?.dirty && draft.context !== next.context) throw new Error('Source or FTWilliam data changed. Your edits are retained. Cancel edits, then reopen Edit to refresh.');
    return draft?.dirty ? { ...draft, roster: next.roster, sourceRows: next.sourceRows } : next;
  }
  async function beginEdit(event: React.MouseEvent<HTMLButtonElement>, index: number) {
    setSourceVerified(false);
    returnFocus.current = event.currentTarget; setPending(true); setError(''); setMessage('');
    try {
      const next = await refreshedDraft(); setDraft(next);
      if (next.context !== view.context) throw new Error('Broker data refreshed. Check the displayed rows and click Edit again.');
      const existing = next.items[index];
      const item: Item | null = existing ? { ...existing, row: { ...existing.row } } : index === next.items.length
        ? { source: 'NEW', row: { name: '', organization_code: '3' }, included: true }
        : null;
      setEditing({ index, item, emptyEvidence: next.emptyEvidence });
    } catch (failure) { setError(failure instanceof Error ? failure.message : 'Unable to load the broker. Try again.'); }
    finally { setPending(false); }
  }
  async function beginIdentityReview(event: React.MouseEvent<HTMLButtonElement>, groupId?: string) {
    if (draft?.dirty) { setError('Cancel unsaved broker edits before confirming identity.'); return; }
    returnFocus.current = event.currentTarget; setPending(true); setError(''); setMessage('');
    try {
      const next = await refreshedDraft(); setDraft(next);
      const group = groupId ? next.roster?.identity_groups?.find(g => g.id === groupId) : next.roster?.identity_groups?.[0];
      if (!group || (groupId && next.context !== view.context)) throw new Error('Broker data refreshed. Check the displayed identity group and try again.');
      setIdentityEditing({ groupId: group.id, choice: group.choice || '', addressIndex: group.address_source_index == null ? '' : String(group.address_source_index), verified: false });
    } catch (failure) { setError(failure instanceof Error ? failure.message : 'Unable to load the identity review.'); }
    finally { setPending(false); }
  }
  async function saveIdentity(event: FormEvent) {
    event.preventDefault();
    if (!identityEditing?.choice || !identityEditing.verified || disabled || identityInFlight.current) return;
    identityInFlight.current = true; setPending(true); setError(''); setMessage('');
    try {
      const next = await refreshedDraft();
      if (next.context !== view.context || !next.context) throw new Error('Source or FTWilliam data changed. Cancel and reopen identity review.');
      const group = next.roster?.identity_groups?.find(g => g.id === identityEditing.groupId);
      if (!group || !onSaveIdentityReview) throw new Error('Identity review is unavailable. Refresh and try again.');
      const addressIndex = identityEditing.choice === 'SAME' && identityEditing.addressIndex !== '' ? Number(identityEditing.addressIndex) : null;
      if (identityEditing.choice === 'SAME' && !group.source_indexes.includes(addressIndex!)) throw new Error('Choose which source address to use.');
      const saved = await onSaveIdentityReview({ expected_context: next.context, group_id: group.id,
        choice: identityEditing.choice, address_source_index: addressIndex, verified: true,
        reason: identityEditing.choice === 'SAME' ? 'Reviewer verified that these source entries represent the same broker and selected the source address to use.' : 'Reviewer verified that these source entries represent separate brokers.' });
      const confirmed = saved?.schedule_a_broker_roster?.identity_groups?.find(g => g.id === group.id);
      if (!confirmed?.confirmed_by || confirmed.choice !== identityEditing.choice || confirmed.address_source_index !== addressIndex) throw new Error('Identity confirmation was not saved. Your selection is retained; review the error and try again.');
      setDraft(null); setIdentityEditing(null); setMessage('Identity confirmation saved. Review the complete list, then Approve. No FTWilliam update was sent.');
      returnFocus.current?.focus();
    } catch (failure) { setError(failure instanceof Error ? failure.message : 'Identity confirmation was not saved. Your selection is retained.'); }
    finally { identityInFlight.current = false; setPending(false); }
  }
  function closeEdit() { setEditing(null); setError(''); returnFocus.current?.focus(); }
  function editRow(field: keyof ScheduleABrokerRow, value: string) {
    setSourceVerified(false);
    setEditing(previous => previous?.item ? { ...previous, item: { ...previous.item, row: { ...previous.item.row, [field]: value,
      validation_results: (previous.item.row.validation_results ?? []).filter(v => v.validator !== 'reviewer_partial_address_confirmation') } } } : previous);
  }
  async function saveChanges(event: FormEvent) {
    event.preventDefault();
    if (!draft || !editing || disabled || approvalInFlight.current) return;
    const issue = editing.item && itemProblem(editing.item, true);
    if (issue) { setError(issue); return; }
    const items = [...draft.items];
    if (editing.item && (editing.index < items.length || editing.item.included)) items[editing.index] = editing.item;
    const next = { ...draft, dirty: true, emptyEvidence: editing.emptyEvidence, items };
    setDraft(next);
    const issues = next.items.flatMap(item => blockingSourceIssues(item, next));
    const sourceIssue = issues.find(issue => !needsReconciliation(issue) && !manualSourceValidators.has(issue.validator));
    if (sourceIssue) { setError(sourceIssueMessage(sourceIssue)); return; }
    const allocation = paymentAllocation(next);
    if (allocation && !allocation.balanced) {
      setEditing(null); setError('');
      setMessage('Changes staged in this review. Add or correct the recipients until both remaining category totals are zero, then save the complete list. No FT Williams update was sent. Leaving this filing discards these staged changes.');
      return;
    }
    if (issues.some(issue => manualSourceValidators.has(issue.validator)) && !sourceVerified) {
      setError('Confirm that you checked the complete source recipient list and payments before saving.'); return;
    }
    approvalInFlight.current = true; setPending(true); setError(''); setMessage('');
    try {
      const fresh = onRefreshReview ? await onRefreshReview() : null;
      if (fresh?.schedule_a_broker_roster?.destination_ready === false) throw new Error(fresh.schedule_a_broker_roster.destination_reason || 'Refresh the current editable Schedule A before sending brokers.');
      const context = fresh?.schedule_a_broker_roster?.review_context_sha256 ?? next.context;
      if (!context || context !== next.context) throw new Error('Source or FTWilliam data changed. Your edits are retained. Cancel and reopen Edit to refresh.');
      const included = next.items.filter(item => item.included);
      const saved = await onSaveReview(included.map(item => ({ ...item.row, purpose: purpose(item.row) })), {
        expected_context: context, complete_list_confirmed: true,
        source_verified: sourceVerified,
        accept_partial_addresses: included.some(item => partialAddress(item.row)),
        reason: sourceVerified ? 'Reviewer verified the complete recipient list, payments and organization choices against the source PDF or confirmed client instructions; incomplete addresses are accepted as shown.' : 'Reviewer saved the displayed broker list, payment classifications and organization choices; incomplete addresses, if any, are accepted as shown.',
        empty_list_evidence: next.emptyEvidence.trim(), row_sources: included.map(item => item.source),
        excluded_source_indexes: next.sourceRows.map((_, index) => index).filter(index => !included.some(item => item.source === `SOURCE:${index}`)),
        disclosure_decisions: next.items.filter(item => item.disclosure).map(item => ({ disclosure_id: item.disclosure!.id!, treatment: item.treatment! })),
      });
      if (!saved) throw new Error('Changes were not saved. Your edits are retained; check the error above and try again.');
      setDraft(null); closeEdit(); setMessage('Saved. Sending continues automatically when the other filing checks pass.');
    } catch (failure) { setError(failure instanceof Error ? failure.message : 'Changes were not saved. Your edits are retained.'); }
    finally { approvalInFlight.current = false; setPending(false); }
  }
  async function approve(event: React.MouseEvent<HTMLButtonElement>) {
    if (disabled || approved || editing || identityEditing || approvalInFlight.current) return;
    if (stale) { setError(problem || 'Cancel edits and refresh the broker review.'); return; }
    if (destinationProblem) { onReviewDestination?.(); return; }
    if (rowProblemIndex >= 0) {
      const item = view.items[rowProblemIndex];
      const identity = blockingSourceIssues(item, view).some(issue => issue.validator === 'recipient_identity_ambiguity');
      const group = identity ? view.roster?.identity_groups?.find(candidate => candidate.source_indexes.includes(Number(item.source.slice(7)))) : null;
      if (group) await beginIdentityReview(event, group.id);
      else await beginEdit(event, rowProblemIndex);
      return;
    }
    if (problem && !canSubmitReconciliation) { await beginEdit(event, view.items.length ? 0 : -1); return; }
    approvalInFlight.current = true;
    setPending(true); setError(''); setMessage('');
    try {
      const next = await refreshedDraft();
      if (next.roster?.destination_ready === false) { setDraft(next); throw new Error(next.roster.destination_reason || 'Select and refresh the correct Schedule A before approving brokers.'); }
      if (next.context !== view.context || !next.context) { setDraft(next); throw new Error('Broker data refreshed. Check the displayed list before approving.'); }
      const sourceIssue = next.items.flatMap(item => blockingSourceIssues(item, next))
        .find(issue => !(canSubmitReconciliation && needsReconciliation(issue)));
      if (sourceIssue) { setDraft(next); throw new Error(sourceIssueMessage(sourceIssue)); }
      const issue = next.items.map(item => itemProblem(item)).find(Boolean);
      if (issue) throw new Error(issue);
      const included = next.items.filter(item => item.included);
      const saved = await onSaveReview(included.map(item => ({ ...item.row, purpose: purpose(item.row) })), {
        expected_context: next.context, complete_list_confirmed: true,
        reason: 'Reviewer approved the complete displayed Schedule A broker list, including exclusions and payment classifications.',
        empty_list_evidence: next.emptyEvidence.trim(), row_sources: included.map(item => item.source),
        excluded_source_indexes: next.sourceRows.map((_, index) => index).filter(index => !included.some(item => item.source === `SOURCE:${index}`)),
        disclosure_decisions: next.items.filter(item => item.disclosure).map(item => ({ disclosure_id: item.disclosure!.id!, treatment: item.treatment! })),
      });
      if (!saved) throw new Error('Approval was not saved. Your edits are retained. Check the error above and try again.');
      setApprovedContext(next.context); setDraft(null); setMessage('Approved. Automatic processing continues when the other filing reviews are clear.');
    } catch (failure) { setError(failure instanceof Error ? failure.message : 'Approval was not saved. Your edits are retained.'); }
    finally { approvalInFlight.current = false; setPending(false); }
  }
  const approveButton = automatic ? <span role="status">{destinationProblem ? 'Waiting for Schedule A destination' : 'Automatic processing enabled'}</span> : approved ? <span role="status">Ready for automatic sending</span> : <button type="button" className="button primary" aria-describedby="broker-approval-scope broker-source-status"
    disabled={disabled || approved || stale || Boolean(destinationProblem && !onReviewDestination) || Boolean(editing) || Boolean(identityEditing)} onClick={approve}>{pending ? 'Please wait…' : approved ? 'Approved' : 'Approve'}</button>;
  const editItem = editing?.item;
  const editedItems = [...view.items];
  if (editing?.item && editing.index >= 0) editedItems[editing.index] = editing.item;
  const allocation = paymentAllocation({...view,items:editedItems});
  const manualSourceRequired = editedItems.some(item => blockingSourceIssues(item,view).some(issue => manualSourceValidators.has(issue.validator)));
  const emptyAfterEdit = editing && editedItems.every(item => !item.included && (!item.disclosure || item.treatment === 'SUPPORTING_ONLY'));
  const identityGroup = view.roster?.identity_groups?.find(g => g.id === identityEditing?.groupId);
  return <section className="schedule-a-broker-panel card" id="schedule-a-broker-rows">
    <div className="schedule-a-broker-panel-head"><h3>Schedule A brokers</h3><span>{view.items.length} item{view.items.length === 1 ? '' : 's'}</span></div>
    <p id="broker-source-status" role="status" className="broker-short-status">{shortStatus}</p>
    {skippedCount ? <p role="status">{skippedCount} broker {skippedCount === 1 ? 'row was' : 'rows were'} not included.</p> : null}
    {allocation && !automatic ? <section className="broker-payment-summary" aria-label="Payment reconciliation">
      <h4>Reconcile commission and fee totals</h4>
      <p>Keep each payment with its source-supported recipient. Do not assign an unnamed fee to another broker.</p>
      {view.items.some(item => item.included && item.disclosure?.payment_category === 'ADDITIONAL_COMPENSATION') ? <p>These totals include your classification of separately disclosed additional compensation.</p> : null}
      {allocation.source?.source === 'UNAVAILABLE' || allocation.source?.source === 'CONFLICTING_SOURCE' || !allocation.source ? <p role="alert">Source totals are unavailable or conflicting. Verify the commission and fee section totals before saving the complete list.</p> : null}
      <table><thead><tr><th>Category</th><th>Source total</th><th>Allocated to recipients</th><th>Remaining to reconcile</th></tr></thead><tbody>
        {(['Commission','Fees'] as const).map((label,index) => <tr key={label}><th>{label}</th><td aria-label={`Source ${label.toLowerCase()}`}>{`Source ${label.toLowerCase()}: ${moneyCents(allocation.expected[index])}`}</td><td>{moneyCents(allocation.allocated[index])}</td><td aria-label={`Remaining ${label.toLowerCase()}`}>{`Remaining ${label.toLowerCase()}: ${moneyCents(allocation.remaining[index])}`}</td></tr>)}
      </tbody></table>
      <p>{allocation.balanced ? 'Both categories reconcile. Save the complete list to continue.' : 'Edit the existing entries or add a confirmed recipient. Stage each correction until both categories reconcile.'}</p>
    </section> : null}
    {destinationProblem && onReviewDestination ? <button type="button" className="button secondary" disabled={disabled} onClick={onReviewDestination}>Review Schedule A</button> : null}
    {!view.roster?.identity_groups?.length && view.items.some(item => blockingSourceIssues(item,view).some(issue => issue.validator === 'recipient_identity_ambiguity')) ?
      <button type="button" className="button secondary" disabled={disabled || Boolean(editing) || Boolean(identityEditing) || Boolean(draft?.dirty) || !onRefreshReview} onClick={event => beginIdentityReview(event)}>Confirm identity</button> : null}
    {(automatic ? [] : view.roster?.identity_groups ?? []).map(group => <div className="broker-approval-bar" key={group.id}>
      <span>{group.choice ? group.choice === 'SAME' ? `Identity confirmed: same broker. Approve will combine ${group.source_indexes.length} source entries into one broker.` : 'Identity confirmed: separate brokers. Each entry will keep its own address and payment.' : `${group.name}: confirm whether these source entries represent the same broker or separate brokers.`}</span>
      <button type="button" className="button secondary" disabled={disabled || Boolean(editing) || Boolean(identityEditing) || Boolean(draft?.dirty)} onClick={event => beginIdentityReview(event,group.id)}>{group.choice ? 'Change identity choice' : 'Confirm identity'}</button>
    </div>)}
    {identityEditing && identityGroup ? <section id="broker-identity-editor" className="broker-review-editor" role="region" aria-labelledby="broker-identity-heading">
      <div className="broker-edit-toolbar"><h4 id="broker-identity-heading" tabIndex={-1} ref={identityHeading}>Confirm broker identity</h4><button type="button" className="button secondary" disabled={disabled} onClick={() => {setIdentityEditing(null);setError('');returnFocus.current?.focus();}}>Cancel identity review</button></div>
      <form onSubmit={saveIdentity}>
        <fieldset className="broker-payment-treatment" disabled={disabled}><legend>{identityGroup.name}</legend>
          {([['SAME','Same broker'],['SEPARATE','Separate brokers']] as const).map(([value,label]) => <label key={value}><input type="radio" name="recipient-identity" value={value} checked={identityEditing.choice === value} onChange={() => setIdentityEditing(previous => previous ? {...previous,choice:value,addressIndex:'',verified:false} : previous)} />{label}</label>)}
          {identityEditing.choice === 'SAME' ? <><label>Address to use<select aria-label="Address to use" required value={identityEditing.addressIndex} onChange={event => setIdentityEditing(previous => previous ? {...previous,addressIndex:event.target.value,verified:false} : previous)}><option value="">Select a source address</option>{identityGroup.address_options.map(option => <option key={option.source_index} value={option.source_index}>{option.address}</option>)}</select></label><p>One broker: Commission {formatMoney(identityGroup.commission_total)}; Fees {formatMoney(identityGroup.fee_total)}; Purpose {purpose({name:identityGroup.name,commission_total:identityGroup.commission_total,fee_total:identityGroup.fee_total})}.</p></> : null}
          {identityEditing.choice === 'SEPARATE' ? <p>Keep {identityGroup.source_indexes.length} separate entries with the addresses and payments shown below.</p> : null}
          <label><input type="checkbox" checked={identityEditing.verified} onChange={event => setIdentityEditing(previous => previous ? {...previous,verified:event.target.checked} : previous)} />I verified this identity choice against the source or confirmed instructions.</label>
        </fieldset>
        <div className="broker-simple-actions"><button type="submit" className="button primary" disabled={disabled || !identityEditing.choice || !identityEditing.verified || (identityEditing.choice === 'SAME' && identityEditing.addressIndex === '')}>Save confirmation</button><small>Saves identity only. Review the final list and Approve afterward.</small></div>
      </form>
    </section> : null}
    <div className="schedule-a-broker-table-wrap" aria-label="Schedule A broker rows" role="region" tabIndex={0}>
      <table className="schedule-a-broker-table"><thead><tr><th>Broker / person</th><th>Address</th><th>Payment</th><th>Purpose / status</th><th>Action</th></tr></thead><tbody>
        {view.items.map((item, index) => <tr key={item.source === 'NEW' ? `NEW:${index}` : item.source}>
          <td data-label="Broker / person">{item.row.name}<small className="broker-draft-badge">{item.disclosure?.payment_category === 'ADDITIONAL_COMPENSATION' ? 'Additional compensation' : item.disclosure ? 'Separate service-provider disclosure' : 'Schedule A broker'}{item.row.source_page ? ` · Page ${item.row.source_page}` : ''}</small></td>
          <td data-label="Address">{address(item.row) || item.disclosure?.address}</td>
          <td data-label="Payment">{item.disclosure ? <strong>Original {formatMoney(item.disclosure.amount)}<br /></strong> : null}Commission: {formatMoney(item.row.commission_total)}<br />Fees: {formatMoney(item.row.fee_total)}</td>
          <td data-label="Purpose / status">{item.treatment === 'SUPPORTING_ONLY' ? 'Supporting information only' : !item.included && !item.disclosure ? 'Excluded' : purpose(item.row)}{automatic ? blockingSourceIssues(item, view).length ? <p className="broker-review-error">Check broker details.</p> : null : blockingSourceIssues(item, view).map((issue, index) => <p className="broker-review-error" key={index}>Needs review: {issue.validator === 'recipient_identity_ambiguity' ? 'Broker identity not confirmed.' : sourceIssueMessage(issue)}</p>)}</td>
          <td><div className="broker-simple-actions"><button type="button" className="button secondary" disabled={disabled || Boolean(identityEditing)} onClick={event => beginEdit(event,index)}>Edit</button>{view.items.length === 1 ? approveButton : null}</div></td>
        </tr>)}
        {!view.items.length ? <tr><td colSpan={5}>No verified broker list. Current brokers remain unchanged. <button type="button" className="button secondary" disabled={disabled} onClick={event => beginEdit(event,-1)}>Edit</button></td></tr> : null}
      </tbody></table>
    </div>
    <div className="broker-approval-bar"><small id="broker-approval-scope">{automatic ? 'Existing brokers are preserved. Rows needing more information are not sent.' : 'Verified brokers continue automatically. Address fields are optional; partial addresses need review or Save and send as-is. Other filing reviews still apply.'}</small>{canOpenReconciliation ? <button type="button" className="button secondary" disabled={disabled || Boolean(editing) || Boolean(identityEditing)} onClick={event => beginEdit(event, view.items.length)}>Add broker</button> : null}{view.items.length !== 1 ? approveButton : null}</div>
    {message ? <p role="status">{message}</p> : null}
    {error ? <p role="alert" className="broker-review-error">{error}</p> : null}
    {draft?.dirty && !editing ? <button type="button" className="button secondary" disabled={disabled} onClick={() => {setDraft(null);setError('');setMessage('');}}>Cancel edits</button> : null}
    {editing ? <section className="broker-review-editor" role="region" aria-labelledby="broker-review-heading">
      <div className="broker-edit-toolbar"><h4 id="broker-review-heading" tabIndex={-1} ref={heading}>Edit broker</h4><button type="button" className="button secondary" disabled={disabled} onClick={closeEdit}>Cancel</button></div>
      {editItem?.disclosure ? <p>{editItem.disclosure.name} · Original {formatMoney(editItem.disclosure.amount)} · Page {editItem.disclosure.page}</p> : null}
      <form onSubmit={saveChanges}>
        {editItem ? blockingSourceIssues(editItem, view).map((issue, index) => <div className="broker-review-error" key={index}><strong>Source check needs review</strong><p>{issue.reason || sourceIssueMessage(issue)}</p><small>{needsReconciliation(issue) ? 'Verify each recipient and payment against the PDF. Save your corrections, then approve the reconciled list.' : 'This source check requires confirmation or correction before approval.'}</small></div>) : null}
        {editItem?.disclosure ? <fieldset className="broker-payment-treatment" disabled={disabled}><legend>Does this payment belong on this Schedule A?</legend>
          {([['INCLUDED','Use on this Schedule A'],['SUPPORTING_ONLY','Supporting information only']] as const).map(([value,label]) => <label key={value}><input type="radio" name="broker-treatment" checked={editItem.treatment === value} onChange={() => setEditing(previous => previous?.item ? { ...previous, item: { ...previous.item, treatment: value, included: value === 'INCLUDED' } } : previous)} />{label}</label>)}
          <small>Only choose a commission or fee classification supported by the source or confirmed instructions.</small>
        </fieldset> : editItem ? <label><input type="checkbox" disabled={disabled} checked={!editItem.included} onChange={event => setEditing(previous => previous?.item ? { ...previous, item: { ...previous.item, included: !event.target.checked } } : previous)} />Exclude from replacement</label> : null}
        {editItem?.included ? <fieldset className="broker-edit-form" disabled={disabled}>
          <legend>{editItem.row.name || 'Extracted broker'}</legend>
          <label>Name<input aria-label="Broker name" required maxLength={35} value={editItem.row.name} onChange={event => editRow('name',event.target.value)} /></label>
          <label>Commission<input aria-label="Commission" required inputMode="decimal" value={editItem.row.commission_total ?? ''} onChange={event => editRow('commission_total',event.target.value)} /></label>
          <label>Fees<input aria-label="Fees" required inputMode="decimal" value={editItem.row.fee_total ?? ''} onChange={event => editRow('fee_total',event.target.value)} /></label>
          <label>Purpose<input aria-label="Purpose" readOnly value={purpose(editItem.row)} /></label>
          <details className="broker-address-details" open={!editItem.row.address_line_1 || !editItem.row.city || !editItem.row.state || !editItem.row.zip_code}><summary>Address and organization</summary>
            {editItem.disclosure?.address ? <p>Source address: {editItem.disclosure.address}</p> : null}
            <p>Address fields are optional. Leave the address blank, complete it, or save a partial address as-is.</p>
            {([['Street','address_line_1',35],['Address line 2','address_line_2',35],['City','city',30],['State','state',2],['ZIP','zip_code',10]] as const).map(([label,key,max]) => <label key={key}>{label}<input aria-label={label} maxLength={max} value={editItem.row[key] ?? ''} onChange={event => editRow(key,event.target.value)} /></label>)}
            <label>Organization code<select aria-label="Organization code" value={editItem.row.organization_code?.trim() || '3'} onChange={event => editRow('organization_code',event.target.value)}><option value="">Use default (3)</option>{[['0','Other'],['1','Banking or financial institution'],['2','Trust company'],['3','Insurance agent or broker'],['4','Non-insurance agent or broker'],['5','Third-party administrator'],['6','Investment company or mutual fund'],['7','Investment manager or adviser'],['8','Labor union'],['9','Foreign entity']].map(([value,label]) => <option key={value} value={value}>{value} — {label}</option>)}</select><small>Blank codes default to 3. Existing codes are preserved.</small></label>
          </details>
        </fieldset> : null}
        {emptyAfterEdit ? <label className="broker-empty-evidence">Evidence of no reportable Schedule A brokers<textarea maxLength={2000} disabled={disabled} value={editing.emptyEvidence} onChange={event => setEditing(previous => previous ? { ...previous, emptyEvidence: event.target.value } : previous)} /><small>Required before approving an empty replacement, which removes current brokers. A blank table alone is not evidence.</small></label> : null}
        <details><summary>View evidence</summary>{(view.roster?.reasons ?? []).map((text,index) => <p key={index}>{text}</p>)}{editItem?.disclosure ? <pre>{editItem.disclosure.source_text}</pre> : null}{(view.roster?.evidence ?? []).map((item,index) => <p key={index}>Page {item.page}: {item.source_text}</p>)}</details>
        <details><summary>Current brokers ({currentRows.length})</summary><ul>{currentRows.map((row,index) => <li key={index}>{['Name','AddressLine1','AddressLine2','City','State','ZipCode'].map(key => currentValue(row,key)).filter(Boolean).join(', ')}{` — Commission ${currentValue(row,'CommPdAmt') || 'Blank'}; Fees ${currentValue(row,'FeesPdAmt') || 'Blank'}`}</li>)}</ul></details>
        {manualSourceRequired ? <label className="broker-source-verification"><input type="checkbox" aria-label="Source verification" checked={sourceVerified} onChange={event => setSourceVerified(event.target.checked)} />I checked the complete recipient list, payments and organization choices against this source PDF or confirmed client instructions.</label> : null}
        <div className="broker-simple-actions"><button className="button primary" type="submit" disabled={disabled}>{allocation && !allocation.balanced ? 'Stage correction' : editedItems.some(item => item.included && partialAddress(item.row)) ? 'Save and send as-is' : 'Save and continue'}</button><small>{allocation && !allocation.balanced ? 'Keeps this correction in the current review without approving or sending an incomplete payment list.' : 'Saves the displayed broker list and accepts incomplete addresses as shown. Sending continues when other filing checks pass.'}</small></div>
      </form>
    </section> : null}
  </section>;
}
