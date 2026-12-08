"""Accept usable extracted rows without asserting independent verification."""
from decimal import Decimal
import re

from app.models import FormType
from app.services.schedule_a_broker_matching import (match_schedule_a_brokers, _current_broker_row,
    _broker_name_key, _broker_alias_core_key, _broker_address_key, _location_conflicts, _zip_key, _key)
from app.services.broker_payment_policy import payment_category
from app.services.schedule_a_scalar_context import money_proposal
from app.services.xml_builder import schedule_a_broker_update_values
from app.services.ftwilliams_contract import FTWPayloadValidationError, normalize_ftw_update_value
from app.services.schedule_a_customer_rules import has_broker_recipient_name


def accepted_row(original):
    row = original.model_copy(deep=True)
    if (not has_broker_recipient_name(row.name) or row.name.strip().casefold() in {'unknown', 'not found', 'unreadable'}
            or re.fullmatch(r'\$?\s*(?:commissions?|fees?)(?:\s+(?:and|&)\s+(?:commissions?|fees?))?\s+paid', row.name, re.I)):
        raise ValueError('No usable extracted recipient name.')
    if row.payment_components:
        cells = {}
        commission, fees = Decimal(0), Decimal(0)
        for index, component in enumerate(row.payment_components):
            identity = component.component_id or ('unidentified', index)
            if identity in cells:
                continue  # Repeated observation, not another physical payment.
            cells[identity] = component
            category = payment_category(component.source_label)
            amount = money_proposal(component.amount)
            if not category or amount is None:
                raise ValueError('Payment amount or category is unusable.')
            if category == 'COMMISSION':
                commission += Decimal(amount)
            else:
                fees += Decimal(amount)
        row.commission_total, row.fee_total = str(commission), str(fees)
    else:
        for attr, parts in [('commission_total', row.commission_rows), ('fee_total', row.fee_rows)]:
            value = str(getattr(row, attr) or '').strip()
            if not value and parts:
                amounts = [money_proposal(p.amount) for p in parts]
                if any(v is None for v in amounts):
                    raise ValueError('An extracted payment amount is unreadable.')
                value = str(sum((Decimal(v) for v in amounts), Decimal(0)))
            if value and money_proposal(value) is None:
                raise ValueError('An extracted payment amount is unreadable.')
            setattr(row, attr, money_proposal(value) if value else None)
        if row.commission_total is None and row.fee_total is None:
            raise ValueError('No usable extracted payment amount.')
        # These totals already occupy the extractor's named Commission/Fees
        # buckets. Purpose describes the service (for example Agent of Record
        # or Administration); it is not a second payment-category selector.
    # Preserve the original row/evidence. The wire copy is policy-accepted, not
    # verified. Its real vendor format is still checked by the payload builder.
    row.validation_results = []
    row.decision = 'AUTO_ACCEPTED'
    return row


def merge_brokers(rows, current, previous_matches=()):
    def identity(row):
        return (_broker_name_key(row.name), _broker_address_key(row), _key(row.city), _key(row.state), _zip_key(row.zip_code))
    decisions, stale_choices = {}, {}
    for previous in previous_matches:
        choice = previous.reviewer_choice_status or previous.status
        if choice != 'CONFIRMED' or not 0 <= previous.extracted_index < len(rows):
            continue
        snapshot = previous.current_row
        source = rows[previous.extracted_index]
        candidates = [i for i, raw in enumerate(current) if snapshot and identity(_current_broker_row(raw)) == identity(snapshot)]
        if (snapshot and len(candidates) == 1 and _broker_alias_core_key(source.name)
                and _broker_alias_core_key(source.name) == _broker_alias_core_key(snapshot.name)
                and not _location_conflicts(source, snapshot)):
            decisions[previous.extracted_index] = {'ftw_index': candidates[0]}
        else:
            stale_choices[previous.extracted_index] = previous
    identity_rows = []
    for source in rows:
        row = source.model_copy(deep=True)
        try:
            row.name = normalize_ftw_update_value(FormType.SCHEDULE_A, 'NameXX', row.name)
        except FTWPayloadValidationError:
            pass  # The row is skipped by actual payload validation below.
        identity_rows.append(row)
    matches = match_schedule_a_brokers(identity_rows, current, decisions=decisions, use_payment_identity=False)
    for index, previous in stale_choices.items():
        matches[index] = previous.model_copy(deep=True, update={'status': 'SKIPPED', 'resolved': True,
            'reviewer_choice_status': 'CONFIRMED',
            'reason': 'Previously selected recipient cannot be uniquely rebound to the fresh roster; existing entries preserved.'})
    aligned, actions = [None] * len(current), []
    for match in matches:
        try:
            if match.status == 'SKIPPED':
                raise ValueError(match.reason)
            if not match.resolved:
                raise ValueError('Recipient cannot be uniquely matched; existing entries preserved.')
            row = accepted_row(rows[match.extracted_index])
            if match.ftw_index is not None:
                existing = _current_broker_row(current[match.ftw_index])
                for attr in ('name', 'city', 'state', 'zip_code', 'organization_code', 'commission_total', 'fee_total'):
                    if not str(getattr(row, attr) or '').strip():
                        setattr(row, attr, getattr(existing, attr))
                # Address lines are a unit: avoid duplicating a current suite
                # when the source expresses it using a different line split.
                if not row.address_line_1 and not row.address_line_2:
                    row.address_line_1, row.address_line_2 = existing.address_line_1, existing.address_line_2
            schedule_a_broker_update_values([row], allow_partial_addresses=True)
        except (ValueError, FTWPayloadValidationError) as exc:
            match.status, match.resolved, match.reason = 'SKIPPED', True, str(exc)
            actions.append({'extracted_index': match.extracted_index, 'action': 'SKIPPED', 'reason': str(exc)})
            continue
        if match.ftw_index is None:
            aligned.append(row)
        else:
            aligned[match.ftw_index] = row
        actions.append({'extracted_index': match.extracted_index, 'ftw_index': match.ftw_index,
                        'action': 'ADD' if match.ftw_index is None else 'UPDATE'})
    return matches, aligned, actions
