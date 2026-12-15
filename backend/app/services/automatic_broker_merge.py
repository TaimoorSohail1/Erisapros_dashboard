"""Accept usable extracted rows without asserting independent verification."""
from decimal import Decimal
import re

from app.models import FormType, ScheduleABrokerMatch
from app.services.schedule_a_broker_matching import (match_schedule_a_brokers, _current_broker_row,
    _broker_name_key, _broker_alias_core_key, _broker_address_key, _location_conflicts, _zip_key, _key)
from app.services.broker_payment_policy import payment_category
from app.services.schedule_a_scalar_context import money_proposal
from app.services.xml_builder import schedule_a_broker_update_values
from app.services.ftwilliams_contract import FTWPayloadValidationError, normalize_ftw_update_value
from app.services.schedule_a_customer_rules import has_broker_recipient_name


def _source_address(row):
    row=row.model_copy(deep=True)
    if not row.city and row.address_line_1 and row.state and row.zip_code:
        from app.services.broker_address_policy import split_flat_source_address
        parts=split_flat_source_address(' '.join(str(value or '') for value in
            [row.address_line_1,row.address_line_2,row.state,row.zip_code]))
        if parts:
            row.address_line_1,row.address_line_2,row.city,row.state,row.zip_code=parts
    return row


def _source_groups(rows, protected, excluded=()):
    """Group one recipient's source payments, retaining original source indexes."""
    def key(row):
        row=_source_address(row)
        # Names alone cannot combine offices. Use full source names BEFORE the
        # vendor's name-length conversion, and retain real unit/direction changes.
        return (_broker_name_key(row.name), _broker_address_key(row), _key(row.city),
                _key(row.state), _zip_key(row.zip_code), str(row.organization_code or '3').lstrip('0'))
    protected_keys = {key(rows[index]) for index in protected}
    groups, by_key = [], {}
    for index, row in enumerate(rows):
        if index in excluded:
            continue
        identity = key(row)
        if not identity[0] or not identity[1] or identity in protected_keys:
            groups.append([index])
        elif identity in by_key:
            groups[by_key[identity]].append(index)
        else:
            by_key[identity] = len(groups)
            groups.append([index])
    return groups


def _accepted_group(rows, indexes):
    accepted = [accepted_row(rows[index]) for index in indexes]
    if len(accepted) == 1:
        return accepted[0]
    combined = accepted[0].model_copy(deep=True)
    totals = {'COMMISSION': Decimal(0), 'FEE': Decimal(0)}
    present, cells = set(), {}
    for row in accepted:
        if row.payment_components:
            for component in row.payment_components:
                identity = (component.source_page, component.component_id)
                if identity in cells:
                    continue  # A second reading of one cell is not another payment.
                cells[identity] = component
                category = payment_category(component.source_label)
                totals[category] += Decimal(money_proposal(component.amount))
                present.add(category)
        else:
            for category, attr in [('COMMISSION', 'commission_total'), ('FEE', 'fee_total')]:
                value = getattr(row, attr)
                if value is not None:
                    totals[category] += Decimal(value)
                    present.add(category)
    combined.commission_total = str(totals['COMMISSION']) if 'COMMISSION' in present else None
    combined.fee_total = str(totals['FEE']) if 'FEE' in present else None
    combined.payment_components = list(cells.values())
    combined.organization_code_defaulted = all(
        row.organization_code_defaulted or not str(row.organization_code or '').strip() for row in accepted)
    if not combined.organization_code_defaulted:
        combined.organization_code = next(row.organization_code for row in accepted
            if not row.organization_code_defaulted and str(row.organization_code or '').strip())
    combined.commission_rows = [part for row in accepted for part in row.commission_rows]
    combined.fee_rows = [part for row in accepted for part in row.fee_rows]
    combined.evidence = [evidence for row in accepted for evidence in row.evidence]
    combined.purpose = ('COMMISSIONS AND FEES' if totals['COMMISSION'] and totals['FEE']
                        else 'FEES' if totals['FEE'] else 'COMMISSIONS')
    return combined


def accepted_row(original):
    row = _source_address(original)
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
    unusable = {}
    for index, row in enumerate(rows):
        try:
            accepted_row(row)
        except ValueError as exc:
            unusable[index] = str(exc)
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
    protected = {previous.extracted_index for previous in previous_matches
                 if (previous.reviewer_choice_status or previous.status) in {'CONFIRMED', 'CONFIRMED_NEW'}
                 and 0 <= previous.extracted_index < len(rows)}
    protected.update(index for index, row in enumerate(rows)
                     if any(v.validator.startswith('reviewer_') and v.status == 'PASS'
                            for v in row.validation_results))
    groups = _source_groups(rows, protected, unusable)
    identity_rows = []
    for indexes in groups:
        row = _accepted_group(rows, indexes)
        try:
            row.name = normalize_ftw_update_value(FormType.SCHEDULE_A, 'NameXX', row.name)
        except FTWPayloadValidationError:
            pass  # The row is skipped by actual payload validation below.
        identity_rows.append(row)
    group_decisions = {group_index: decisions[indexes[0]] for group_index, indexes in enumerate(groups)
                       if len(indexes) == 1 and indexes[0] in decisions}
    matches = match_schedule_a_brokers(identity_rows, current, decisions=group_decisions,
        use_payment_identity=False, use_role_identity=True, allow_unique_address_change=True)
    for group_index, indexes in enumerate(groups):
        if indexes[0] not in stale_choices:
            continue
        previous = stale_choices[indexes[0]]
        matches[group_index] = previous.model_copy(deep=True, update={'extracted_index': group_index,
            'status': 'SKIPPED', 'resolved': True,
            'reviewer_choice_status': 'CONFIRMED',
            'reason': 'Previously selected recipient cannot be uniquely rebound to the fresh roster; existing entries preserved.'})
    aligned = [None] * len(current)
    actions = [{'extracted_index': index, 'action': 'SKIPPED', 'reason': reason}
               for index, reason in unusable.items()]
    source_matches = [ScheduleABrokerMatch(extracted_index=index, status='SKIPPED', resolved=True, reason=reason)
                      for index, reason in unusable.items()]
    for match in matches:
        indexes = groups[match.extracted_index]
        try:
            if match.status == 'SKIPPED':
                raise ValueError(match.reason)
            if not match.resolved:
                raise ValueError('Recipient cannot be uniquely matched; existing entries preserved.')
            row = _accepted_group(rows, indexes)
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
            for index in indexes:
                actions.append({'extracted_index': index, 'action': 'SKIPPED', 'reason': str(exc)})
                source_matches.append(match.model_copy(deep=True, update={'extracted_index': index}))
            continue
        if match.ftw_index is None:
            aligned.append(row)
        else:
            aligned[match.ftw_index] = row
        for index in indexes:
            action = {'extracted_index': index, 'ftw_index': match.ftw_index,
                      'action': 'ADD' if match.ftw_index is None else 'UPDATE'}
            if len(indexes) > 1:
                action['source_indexes'] = indexes
                action['group_primary_index'] = indexes[0]
            actions.append(action)
            source_matches.append(match.model_copy(deep=True, update={'extracted_index': index}))
    return sorted(source_matches, key=lambda m: m.extracted_index), aligned, sorted(actions, key=lambda a: a['extracted_index'])
