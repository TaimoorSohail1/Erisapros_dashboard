"""Offline replay of a frozen production snapshot. No network or writes to FTW.

Usage: python backend/scripts/audit_automatic_policy.py BASELINE.json OUTPUT_DIR
Reports are explicitly offline predictions, not evidence of production saves.
"""
import csv
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
from html import escape
import json
import hashlib
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bson import json_util
from app.models import Filing, ExtractedField, FTWilliamsReview, FormType
from app.repositories import from_mongo
from app.services.ftwilliams_review import FTWilliamsReviewService
from app.services.automatic_update_policy import POLICY_VERSION, automatic_selection
from app.services.schedule_a_broker_roster import bind_roster_review
from app.services.ftwilliams_automation import FTWAutomationPolicy
from app.config import Settings


def replay(snapshot, settings=None):
    service = FTWilliamsReviewService()
    fields_by_id = defaultdict(list)
    for doc in snapshot['fields']:
        fields_by_id[str(doc['filing_id'])].append(from_mongo(doc, ExtractedField))
    reviews = {str(d['filing_id']): from_mongo(d, FTWilliamsReview) for d in snapshot['reviews']}
    clients = {fid: group for group in snapshot['scope']['groups'] for fid in group['filing_ids']}
    output = []
    for doc in snapshot['filings'] + snapshot['children']:
        filing = from_mongo(doc, Filing)
        previous = reviews.get(filing.id)
        client = clients.get(filing.id) or clients.get(filing.schedule_a_parent_filing_id) or {}
        row = {'client_index': client.get('index'), 'client_key': client.get('key'),
               'client': client.get('name'), 'filing_id': filing.id, 'file_name': filing.file_name,
               'kind': 'NESTED' if filing.schedule_a_parent_filing_id else 'ROOT',
               'scope_role': 'GROUP_OVERVIEW' if filing.schedule_a_group_ids or filing.schedule_a_grouping_state else 'FILING',
               'before_status': filing.automation_status.value, 'before_decisions': filing.decision_required_count,
               'policy_version': POLICY_VERSION, 'validation': 'OFFLINE_ONLY', 'actual_writes': 0}
        try:
            if previous is None:
                row.update(outcome='NO_STORED_REVIEW', reason='Live current query is required.')
                output.append(row)
                continue
            fields = deepcopy(fields_by_id[filing.id])
            summaries = previous.schedule_a_worksheet_summaries
            fields = service._fields_with_plan_worksheet_identity(fields, summaries)
            safe = [*service._safe_update_fields(fields, FormType.FORM_5500, previous.form_5500_current_values),
                    *service._safe_update_fields(fields, FormType.SCHEDULE_A, previous.schedule_a_current_values)]
            comparisons = service._comparison_fields(fields, previous.form_5500_current_values,
                previous.schedule_a_current_values, update_fields=safe,
                schedule_a_contract_type=previous.schedule_a_contract_type, worksheet_summaries=summaries)
            service._mark_plan_worksheet_conflicts(comparisons, fields, summaries)
            service._mark_structured_broker_comparisons(comparisons, filing.schedule_a_broker_rows)
            review = previous.model_copy(deep=True, update={'fields': comparisons})
            service._apply_preserved_current_decisions(filing, fields, review)
            review.plan_year_conflict = service._plan_year_conflict(fields, review.form_5500_current_values,
                                                                  review.schedule_a_current_values)
            review.plan_year_resolution = service._effective_plan_year_resolution(previous, fields,
                review.form_5500_current_values, review.schedule_a_current_values)
            brokers = service._normalized_schedule_a_broker_rows(filing.schedule_a_broker_rows)
            brokers = service._apply_legacy_broker_field_edits(brokers, fields)
            if brokers or filing.schedule_a_broker_roster:
                identity = service._identity_from_review(review)
                target = review.schedule_a_match or {}
                binding = service._broker_review_binding_identity(identity, bool(target.get('create_new')),
                    target.get('schedule_desc'), fields)
                roster = bind_roster_review(brokers, filing.schedule_a_broker_roster,
                    review.schedule_a_records, binding, service._can_replace_broker_roster(brokers,
                    review.schedule_a_records, review.ftw_seq_no, filing.schedule_a_broker_roster),
                    source_context=service.source_context_sha256(filing))
                review.schedule_a_broker_rows, review.schedule_a_broker_roster = brokers, roster
                matches, _ = service._resolve_schedule_a_brokers(brokers, review.schedule_a_records,
                    review.ftw_seq_no, review.schedule_a_broker_matches,
                    create_new=bool(target.get('create_new')), broker_roster=roster)
                review.schedule_a_broker_matches = matches
                service._mark_broker_review_destination(review, fields)
            counts = service._review_decision_count_updates(review)
            selected, broker_selected = automatic_selection(review)
            if settings:
                try:
                    if selected or broker_selected:
                        service._prepare_selected_update(review, fields, selected, include_broker_updates=broker_selected)
                except ValueError as exc:
                    row['payload_preview_issue'] = str(exc)
                decision = FTWAutomationPolicy(settings).evaluate(filing, review, fields)
                row['predicted_automation_status'] = decision.status.value
                row['automation_reasons'] = ' | '.join(decision.reasons)
            source_warnings = sum(bool(f.processing_warnings) for f in comparisons)
            protected = bool(filing.automation_status == 'COMPLETED' and filing.automation_completed_at)
            row.update(after_decisions=counts['decision_required_count'],
                technical_fields=counts['blocked_field_count'], candidate_field_updates=len(selected),
                candidate_broker_update=broker_selected, fields_with_warnings=source_warnings,
                skipped_broker_rows=sum(a['action'] == 'SKIPPED' for a in (review.schedule_a_broker_roster.merge_actions
                    if review.schedule_a_broker_roster else [])),
                duplicate_broker_scalars=sum(f.field_owner == 'BROKERS' for f in comparisons),
                outcome='COMPLETED_READ_ONLY' if protected else 'GROUP_OVERVIEW' if row['scope_role'] == 'GROUP_OVERVIEW' else 'REPLAYED',
                reason=(review.schedule_a_broker_roster.destination_reason if review.schedule_a_broker_roster else '') or '')
        except Exception as exc:
            row.update(outcome='REPLAY_ERROR', reason=f'{type(exc).__name__}: {exc}')
        output.append(row)
    return output


def main():
    source, target = map(Path, sys.argv[1:3])
    snapshot = json_util.loads(source.read_bytes())
    settings = Settings(_env_file=None, **json.loads(Path(sys.argv[3]).read_text(encoding='utf-8'))) if len(sys.argv) > 3 else None
    rows = replay(snapshot, settings)
    target.mkdir(parents=True, exist_ok=True)
    keys = list(dict.fromkeys(key for row in rows for key in row))
    with (target / 'offline-filing-report.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=keys)
        writer.writeheader()
        writer.writerows(rows)
    summary = {'at': datetime.now(timezone.utc).isoformat(), 'validation': 'OFFLINE_ONLY',
        'clients': len(snapshot['scope']['groups']), 'filings': len(rows),
        'errors': sum(r['outcome'] == 'REPLAY_ERROR' for r in rows),
        'before_decisions': sum(r.get('before_decisions') or 0 for r in rows),
        'after_decisions': sum(r.get('after_decisions') or 0 for r in rows),
        'active_before_decisions': sum(r.get('before_decisions') or 0 for r in rows if r['outcome'] == 'REPLAYED'),
        'active_after_decisions': sum(r.get('after_decisions') or 0 for r in rows if r['outcome'] == 'REPLAYED'),
        'snapshot_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        'policy_version': POLICY_VERSION, 'production_writes': 0, 'FTW_requests': 0,
        'candidate_note': 'Candidate updates remain subject to the listed target, authorization and payload prerequisites.'}
    (target / 'offline-replay.json').write_text(json.dumps({'summary': summary, 'filings': rows}, indent=2), encoding='utf-8')
    client_rows = []
    for group in snapshot['scope']['groups']:
        members = [r for r in rows if r['client_key'] == group['key']]
        client_rows.append({'client_index': group['index'], 'client_key': group['key'],
            'client': group['name'], 'filings': len(members),
            'completed_read_only': sum(r['outcome'] == 'COMPLETED_READ_ONLY' for r in members),
            'active_before_decisions': sum(r.get('before_decisions') or 0 for r in members if r['outcome'] == 'REPLAYED'),
            'active_after_decisions': sum(r.get('after_decisions') or 0 for r in members if r['outcome'] == 'REPLAYED'),
            'live_browser_validation': 'PENDING'})
    with (target / 'offline-client-summary.csv').open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.DictWriter(stream, fieldnames=list(client_rows[0]))
        writer.writeheader()
        writer.writerows(client_rows)
    client_table = ''.join('<tr>' + ''.join(f'<td>{escape(str(value))}</td>' for value in r.values()) + '</tr>' for r in client_rows)
    table = ''.join('<tr>' + ''.join(f'<td>{escape(str(row.get(key, "")))}</td>' for key in keys) + '</tr>' for row in rows)
    (target / 'offline-report.html').write_text('<!doctype html><meta charset="utf-8"><title>Offline automation replay</title>'
        '<style>body{font:14px system-ui;margin:24px}td,th{border:1px solid #ddd;padding:8px}table{border-collapse:collapse}</style>'
        '<h1>First-50-client offline replay</h1><p>No production writes or FTW requests. Live validation is pending.</p>'
        f'<pre>{escape(json.dumps(summary, indent=2))}</pre><h2>Client summary</h2><table><thead><tr>'
        + ''.join(f'<th>{escape(k)}</th>' for k in client_rows[0]) + '</tr></thead><tbody>' + client_table + '</tbody></table>'
        + '<h2>Filing details</h2><input id="search" placeholder="Filter clients, files or issues" aria-label="Filter report"><table id="filings"><thead><tr>'
        + ''.join(f'<th>{escape(k)}</th>' for k in keys) + '</tr></thead><tbody>' + table + '</tbody></table>', encoding='utf-8')
    with (target / 'offline-report.html').open('a', encoding='utf-8') as stream:
        stream.write('<script>document.getElementById("search").addEventListener("input",function(){const q=this.value.toLowerCase();document.querySelectorAll("#filings tbody tr").forEach(r=>r.hidden=!r.textContent.toLowerCase().includes(q));});</script>')
    print(json.dumps(summary))


if __name__ == '__main__':
    main()
