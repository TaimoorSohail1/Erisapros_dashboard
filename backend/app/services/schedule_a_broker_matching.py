from __future__ import annotations

from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
from typing import Mapping

from app.models import ScheduleABrokerMatch, ScheduleABrokerRow

BROKER_IDENTITY_ATTRIBUTES = ("name", "address_line_1", "address_line_2", "city", "state", "zip_code")


def broker_identity_review_key(row: ScheduleABrokerRow) -> str:
    return hashlib.sha256(json.dumps([str(getattr(row, attr) or "").strip()
        for attr in BROKER_IDENTITY_ATTRIBUTES], separators=(",", ":")).encode()).hexdigest()


def broker_identity_is_confirmed(row: ScheduleABrokerRow) -> bool:
    return any(v.validator == "reviewer_broker_identity_confirmation" and v.status == "PASS"
        and v.normalized_value == broker_identity_review_key(row) for v in row.validation_results)


def match_schedule_a_brokers(
    extracted_rows: list[ScheduleABrokerRow],
    current_rows: list[dict[str, str]],
    *,
    decisions: Mapping[int, Mapping[str, object]] | None = None,
    use_payment_identity: bool = True,
    use_role_identity: bool = False,
    allow_unique_address_change: bool = False,
) -> list[ScheduleABrokerMatch]:
    """Match extracted brokers to FT rows without relying on row order."""
    decisions = decisions or {}
    normalized_current = [_current_broker_row(row) for row in current_rows]
    reserved: set[int] = set()
    for source_index, decision in decisions.items():
        if source_index < 0 or source_index >= len(extracted_rows):
            raise ValueError("The extracted broker row no longer exists. Refresh before matching.")
        if not decision.get("create_new") and decision.get("ftw_index") is not None:
            index = int(decision["ftw_index"])
            if index < 0 or index >= len(current_rows):
                raise ValueError("The FT Williams broker row no longer exists. Refresh before matching.")
            if index in reserved:
                raise ValueError(f"FT Williams broker row {index + 1} was assigned more than once.")
            reserved.add(index)
    assigned: set[int] = set()
    matches: list[ScheduleABrokerMatch] = []

    for extracted_index, row in enumerate(extracted_rows):
        decision = decisions.get(extracted_index)
        if decision:
            create_new = bool(decision.get("create_new"))
            selected = decision.get("ftw_index")
            if create_new:
                duplicate_rows = [
                    index
                    for index, current in enumerate(normalized_current)
                    if index not in assigned and index not in reserved and _same_broker_business_row(row, current)
                ]
                if len(duplicate_rows) == 1:
                    ftw_index = duplicate_rows[0]
                    assigned.add(ftw_index)
                    matches.append(
                        ScheduleABrokerMatch(
                            extracted_index=extracted_index,
                            ftw_index=ftw_index,
                            status="AUTO_MATCHED",
                            resolved=True,
                            reason="Matched an exact existing broker row instead of adding a duplicate.",
                            current_row=normalized_current[ftw_index],
                        )
                    )
                    continue
                matches.append(
                    ScheduleABrokerMatch(
                        extracted_index=extracted_index,
                        status="CONFIRMED_NEW",
                        resolved=True,
                        reason="Reviewer confirmed this is a new FT Williams broker row.",
                    )
                )
                continue
            if selected is None:
                raise ValueError(f"Broker row {extracted_index + 1} needs an FT Williams row or create_new=true.")
            ftw_index = int(selected)
            if ftw_index < 0 or ftw_index >= len(current_rows):
                raise ValueError(f"FT Williams broker row {ftw_index + 1} does not exist.")
            if ftw_index in assigned:
                raise ValueError(f"FT Williams broker row {ftw_index + 1} was assigned more than once.")
            assigned.add(ftw_index)
            matches.append(
                ScheduleABrokerMatch(
                    extracted_index=extracted_index,
                    ftw_index=ftw_index,
                    status="CONFIRMED",
                    resolved=True,
                    reason="Reviewer confirmed the FT Williams broker row.",
                    current_row=normalized_current[ftw_index],
                )
            )
            continue

        available = [
            index
            for index in range(len(current_rows))
            if index not in assigned and index not in reserved and _has_broker_content(normalized_current[index])
        ]
        name_matches = [
            index
            for index in available
            if _broker_name_key(row.name)
            and _broker_name_key(row.name) == _broker_name_key(normalized_current[index].name)
        ]
        possible_name_matches = list(name_matches)
        name_matches = [index for index in name_matches
                        if not _location_conflicts(row, normalized_current[index])]
        identity_scores = {
            index: _secondary_identity_score(row, normalized_current[index]) for index in name_matches
        }
        best_identity_score = max(identity_scores.values(), default=0)
        identity_matches = [
            index for index, score in identity_scores.items() if score == best_identity_score and score > 0
        ]
        business_candidates = identity_matches or name_matches
        business_scores = {
            index: _broker_business_score(row, normalized_current[index])
            for index in business_candidates
        }
        best_business_score = max(business_scores.values(), default=0)
        business_matches = [
            index
            for index, score in business_scores.items()
            if score == best_business_score and score > 0
        ]
        address_matches = [
            index
            for index in available
            if (
                _key(row.address_line_1)
                and _key(row.address_line_1) == _key(normalized_current[index].address_line_1)
            )
            or (
                _broker_address_key(row)
                and _broker_address_key(row) == _broker_address_key(normalized_current[index])
            )
        ]
        possible_address_matches = list(address_matches)
        address_matches = [index for index in address_matches
                           if not _location_conflicts(row, normalized_current[index])
                           and _broker_alias_core_key(row.name)
                           and _broker_alias_core_key(row.name) == _broker_alias_core_key(normalized_current[index].name)]
        if allow_unique_address_change:
            # A truncated legal suffix is not another recipient. Require the
            # complete location as well as a compatible name; address alone
            # cannot assign a source payment to an unrelated organization.
            address_matches = sorted(set(address_matches) | {
                index for index in available
                if _same_complete_location(row, normalized_current[index])
                and _location_name_compatible(row.name, normalized_current[index].name)
            })

        selected: int | None = None
        reason = ""
        if use_payment_identity and len(business_matches) == 1 and len(business_candidates) > 1:
            selected = business_matches[0]
            reason = "Matched by broker identity, compensation, fees, and purpose."
        elif len(identity_matches) == 1:
            selected = identity_matches[0]
            reason = "Matched by broker name and address or ZIP."
        elif len(name_matches) == 1:
            selected = name_matches[0]
            reason = "Matched by a unique broker name."
        elif len(address_matches) == 1:
            selected = address_matches[0]
            reason = "Matched by a unique exact broker address."
        if selected is None and use_role_identity:
            # A role only disambiguates an established recipient identity. Never
            # use the amounts being updated, source order or an invented code.
            role_candidates = identity_matches or name_matches or address_matches
            explicit_code = (_organization_code_key(row.organization_code)
                             if not row.organization_code_defaulted else '')
            same_code = [index for index in role_candidates if explicit_code
                         and _organization_code_key(normalized_current[index].organization_code) == explicit_code]
            if same_code:
                role_candidates = same_code
            if len(role_candidates) > 1:
                from app.services.ftwilliams_tags import values_meaningfully_different
                purpose = _purpose_key(row.purpose)
                same_purpose = [index for index in role_candidates if purpose
                                and normalized_current[index].purpose
                                and not values_meaningfully_different(normalized_current[index].purpose,
                                    row.purpose,tag='FeesPdTextXX')]
                if same_purpose:
                    role_candidates = same_purpose
            if len(role_candidates) == 1:
                selected = role_candidates[0]
                reason = "Matched by recipient identity and explicit organization or payment-purpose role."
        if selected is None and allow_unique_address_change:
            # A move does not create a new recipient. This fallback requires a
            # unique identity in BOTH complete rosters, not merely the rows left
            # after another source row consumed a possible destination.
            name_key = _broker_name_key(row.name)
            source_count = sum(_broker_name_key(source.name) == name_key for source in extracted_rows)
            current_candidates = [index for index, current in enumerate(normalized_current)
                                  if name_key and _broker_name_key(current.name) == name_key]
            if source_count == 1 and len(current_candidates) == 1 and current_candidates[0] in available:
                selected = current_candidates[0]
                reason = "Matched a unique recipient by name; source address replaces the prior address."
        duplicate_candidates = identity_matches or name_matches or address_matches
        if (
            selected is None
            and use_payment_identity
            and len(duplicate_candidates) > 1
            and len({_exact_current_broker_key(normalized_current[index]) for index in duplicate_candidates}) == 1
        ):
            selected = min(duplicate_candidates)
            reason = "Matched the first of several byte-equivalent duplicate FT Williams broker rows."
        if selected is not None:
            assigned.add(selected)
            matches.append(
                ScheduleABrokerMatch(
                    extracted_index=extracted_index,
                    ftw_index=selected,
                    status=(
                        "AUTO_DEDUPLICATE"
                        if reason.startswith("Matched the first of several byte-equivalent")
                        else "AUTO_MATCHED"
                    ),
                    resolved=True,
                    reason=reason,
                    current_row=normalized_current[selected],
                    candidate_ftw_indexes=available,
                )
            )
            continue

        candidates = identity_matches or name_matches or address_matches or possible_name_matches or possible_address_matches
        if not candidates:
            matches.append(
                ScheduleABrokerMatch(
                    extracted_index=extracted_index,
                    status="AUTO_NEW",
                    resolved=True,
                    reason="No existing FT Williams broker matched; this broker will be added as new.",
                    candidate_ftw_indexes=[],
                )
            )
            continue
        matches.append(
            ScheduleABrokerMatch(
                extracted_index=extracted_index,
                status="NEEDS_CONFIRMATION",
                resolved=False,
                reason=(
                    "Broker location details differ or more than one row could match; confirm the correct row or add as new."
                ),
                candidate_ftw_indexes=candidates or available,
            )
        )

    if allow_unique_address_change:
        _resolve_brand_placeholders(extracted_rows, normalized_current, matches, reserved)
    return matches


def _resolve_brand_placeholders(rows, current, matches, reserved):
    """Resolve an address-less brand stub only by a unique remaining pairing.

    Complete office matches are established first. This is independent of row
    order and amounts; multiple possible offices/stubs remain unresolved.
    """
    assigned = {m.ftw_index for m in matches if m.resolved and m.ftw_index is not None}
    pending = [m for m in matches if m.status in {'AUTO_NEW', 'NEEDS_CONFIRMATION'}]
    candidates = {}
    for match in pending:
        row = rows[match.extracted_index]
        if not row.address_line_1 or not _zip_key(row.zip_code) or not row.state:
            continue
        words = re.findall(r'[A-Z0-9]+', row.name.upper())
        candidates[match.extracted_index] = [i for i, stub in enumerate(current)
            if i not in assigned and i not in reserved
            and not any(getattr(stub, attr) for attr in BROKER_IDENTITY_ATTRIBUTES[1:])
            and re.fullmatch(r'[A-Z0-9]{3,}', stub.name.upper())
            and words and words[0] == stub.name.upper()]
    for match in pending:
        indexes = candidates.get(match.extracted_index, [])
        if not indexes:
            continue
        unique = len(indexes) == 1 and sum(indexes[0] in choices for choices in candidates.values()) == 1
        if unique:
            match.ftw_index = indexes[0]
            match.status, match.resolved = 'AUTO_MATCHED', True
            match.current_row = current[indexes[0]]
            match.reason = 'Matched the unique remaining brand placeholder after other offices were identified.'
        else:
            match.status, match.resolved = 'NEEDS_CONFIRMATION', False
            match.reason = 'A brand placeholder could represent more than one recipient; existing entries preserved.'
        match.candidate_ftw_indexes = indexes


def resolved_schedule_a_broker_rows(
    extracted_rows: list[ScheduleABrokerRow],
    current_rows: list[dict[str, str]],
    matches: list[ScheduleABrokerMatch],
    *,
    source_roster_complete: bool = False,
) -> list[ScheduleABrokerRow | None]:
    """Return positional overrides while preserving every unmatched FT row."""
    if any(not match.resolved for match in matches):
        raise ValueError("Every Schedule A broker row must be matched or confirmed as new before updating FT Williams.")
    aligned: list[ScheduleABrokerRow | None] = [None] * len(current_rows)
    for match in matches:
        row = extracted_rows[match.extracted_index]
        if match.status in {"CONFIRMED_NEW", "AUTO_NEW"}:
            aligned.append(row)
        elif match.ftw_index is not None:
            if aligned[match.ftw_index] is not None:
                raise ValueError(f"FT Williams broker row {match.ftw_index + 1} was assigned more than once.")
            if broker_identity_is_confirmed(row):
                aligned[match.ftw_index] = row
                continue
            # A source that exposes fewer broker rows than FT Williams is not a
            # complete per-recipient breakdown. Its commission/fee figures may
            # be summary totals, so applying them to one matched row can double
            # the Schedule A totals. The reviewer still confirms identity, but
            # every existing FT broker row is preserved byte-for-byte.
            lacks_row_identity_detail = not any(
                (row.address_line_1, row.address_line_2, row.city, row.state, row.zip_code)
            )
            if len(extracted_rows) < len(current_rows) and lacks_row_identity_detail and not source_roster_complete:
                continue
            current = _current_broker_row(current_rows[match.ftw_index])
            # FT Williams often stores a suite/unit in AddressLine1 while the
            # source document splits it into AddressLine2.  Preserve the two
            # current address lines as one identity unit so we do not combine
            # those representations and duplicate the suite in the payload.
            current_has_address_lines = bool(current.address_line_1 or current.address_line_2)
            aligned[match.ftw_index] = row.model_copy(
                update={
                    "name": current.name or row.name,
                    "address_line_1": (
                        current.address_line_1 if current_has_address_lines else row.address_line_1
                    ),
                    "address_line_2": (
                        current.address_line_2 if current_has_address_lines else row.address_line_2
                    ),
                    "city": current.city or row.city,
                    "state": current.state or row.state,
                    "zip_code": current.zip_code or row.zip_code,
                }
            )
    return aligned


def current_schedule_a_broker_rows(record: dict | None) -> list[dict[str, str]]:
    rows = list((((record or {}).get("query_subparts") or {}).get("Broker") or []))
    if rows:
        return _trim_trailing_empty_broker_rows(normalize_schedule_a_broker_subparts(rows))
    grouped: dict[int, dict[str, str]] = {}
    for tag, value in ((record or {}).get("query_results") or {}).items():
        parsed = _tag_index(str(tag))
        if parsed is not None and str(value or "").strip():
            grouped.setdefault(parsed, {})[str(tag)] = str(value)
    return _trim_trailing_empty_broker_rows([grouped[index] for index in sorted(grouped)])


def normalize_schedule_a_broker_subparts(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """Normalize both FT Williams broker response shapes into business rows.

    Most responses return one ``Broker`` element containing all fields for a
    business row. Some responses return one ``Broker`` element per field and
    use the numeric suffix to identify the business row. Coalesce only that
    unambiguous singleton-fragment shape; repeated row-local suffixes remain
    separate rows.
    """
    cleaned = [
        {str(tag): str(value or "").strip() for tag, value in row.items() if str(value or "").strip()}
        for row in rows or []
    ]
    cleaned = [row for row in cleaned if row]
    if len(cleaned) < 2 or any(len(row) != 1 for row in cleaned):
        return cleaned

    indexed: list[tuple[int, str, str]] = []
    for row in cleaned:
        tag, value = next(iter(row.items()))
        index = _tag_index(tag)
        if index is None:
            return cleaned
        indexed.append((index, tag, value))
    if len({index for index, _, _ in indexed}) < 2:
        return cleaned

    grouped: dict[int, dict[str, str]] = {}
    for index, tag, value in indexed:
        target = grouped.setdefault(index, {})
        if tag in target and target[tag] != value:
            return cleaned
        target[tag] = value
    return [grouped[index] for index in sorted(grouped)]


def _trim_trailing_empty_broker_rows(rows: list[dict[str, str]]) -> list[dict[str, str]]:
    trimmed = list(rows)
    while trimmed and not _has_broker_content(_current_broker_row(trimmed[-1])):
        trimmed.pop()
    return trimmed


def _has_broker_content(row: ScheduleABrokerRow) -> bool:
    identity_values = (
        row.name,
        row.address_line_1,
        row.address_line_2,
        row.city,
        row.state,
        row.zip_code,
    )
    if any(str(value or "").strip() for value in identity_values):
        return True
    return any(
        str(value or "").strip() not in {"", "0", "0.0", "0.00"}
        for value in (row.commission_total, row.fee_total)
    )


def _current_broker_row(row: Mapping[str, object]) -> ScheduleABrokerRow:
    return ScheduleABrokerRow(
        name=_value(row, "Name"),
        address_line_1=_value(row, "AddressLine1") or None,
        address_line_2=_value(row, "AddressLine2") or None,
        city=_value(row, "City") or None,
        state=(_value(row, "State") or _value(row, "ProvinceOrState") or None),
        zip_code=(_value(row, "ZipCode") or _value(row, "PostalCode") or None),
        organization_code=_value(row, "Code") or None,
        commission_total=_value(row, "CommPdAmt") or None,
        fee_total=_value(row, "FeesPdAmt") or None,
        purpose=_value(row, "FeesPdText") or None,
    )


def _value(row: Mapping[str, object], base: str) -> str:
    for tag, value in row.items():
        tag_text = str(tag)
        if tag_text == f"{base}XX" or re.fullmatch(rf"{re.escape(base)}(?:0?[1-9]|[1-9][0-9])", tag_text):
            return str(value or "").strip()
    return ""


def _secondary_identity_score(extracted: ScheduleABrokerRow, current: ScheduleABrokerRow) -> int:
    address_matches = bool(
        _key(extracted.address_line_1) and _key(extracted.address_line_1) == _key(current.address_line_1)
    )
    zip_matches = bool(_zip_key(extracted.zip_code) and _zip_key(extracted.zip_code) == _zip_key(current.zip_code))
    return int(address_matches) + int(zip_matches)


def _zip_key(value: object) -> str:
    text = str(value or "").strip()
    return re.sub(r"\D", "", text)[:5] if re.fullmatch(r"\d{5}(?:-?\d{4})?", text) else _key(text)


def _location_conflicts(extracted: ScheduleABrokerRow, current: ScheduleABrokerRow) -> bool:
    """Known contradictory locations must not be overridden by a unique name."""
    first_address, second_address = _broker_address_key(extracted), _broker_address_key(current)
    address_conflict = bool(first_address and second_address and first_address != second_address)
    if address_conflict:
        def parts(row):
            text = " ".join(str(value or "") for value in (row.address_line_1, row.address_line_2))
            street, *unit = re.split(r"\b(?:SUITE|STE|UNIT)\b|#", text, maxsplit=1, flags=re.I)
            return _broker_address_key(ScheduleABrokerRow(name="", address_line_1=street)), _key(unit[0]) if unit else ""
        first_street, first_unit = parts(extracted)
        second_street, second_unit = parts(current)
        # An omitted suite is missing evidence, not a contradictory suite.
        address_conflict = first_street != second_street or bool(first_unit and second_unit and first_unit != second_unit)
    pairs = [(_zip_key(extracted.zip_code), _zip_key(current.zip_code))]
    pairs.extend((_key(getattr(extracted, attr)), _key(getattr(current, attr)))
                 for attr in ("city", "state"))
    return address_conflict or any(first and second and first != second for first, second in pairs)


def _same_broker_business_row(extracted: ScheduleABrokerRow, current: ScheduleABrokerRow) -> bool:
    if _location_conflicts(extracted, current):
        return False
    if not _broker_name_key(extracted.name) or _broker_name_key(extracted.name) != _broker_name_key(current.name):
        return False
    if _secondary_identity_score(extracted, current) == 0 and not _broker_compensation_matches(extracted, current):
        return False
    for attribute in ("commission_total", "fee_total"):
        proposed = getattr(extracted, attribute)
        current_value = getattr(current, attribute)
        if str(proposed or "").strip() and not _amounts_equivalent(proposed, current_value):
            return False
    if (
        str(extracted.organization_code or "").strip()
        and _organization_code_key(extracted.organization_code) != _organization_code_key(current.organization_code)
    ):
        return False
    return True


def _exact_current_broker_key(row: ScheduleABrokerRow) -> tuple[str, ...]:
    return (
        _broker_name_key(row.name),
        _broker_address_key(row),
        _key(row.city),
        _key(row.state),
        _key(row.zip_code),
        str(_decimal_amount(row.commission_total)),
        str(_decimal_amount(row.fee_total)),
        _purpose_key(row.purpose),
        _organization_code_key(row.organization_code),
    )


def _broker_name_key(value: object) -> str:
    aliases = {
        "INS": "INSURANCE",
        "INSUR": "INSURANCE",
        "SVCS": "SERVICES",
        "SVC": "SERVICES",
    }
    words = re.findall(r"[A-Z0-9]+", str(value or "").upper())
    return "".join(aliases.get(word, word) for word in words)


def _broker_alias_core_key(value: object) -> str:
    text = re.split(r"\bD\s*/?\s*B\s*/?\s*A\b", str(value or ""), maxsplit=1, flags=re.I)[0]
    text = re.sub(r"\b(?:INC(?:ORPORATED)?|LLC|LTD|CORP(?:ORATION)?)\.?\s*$", "", text, flags=re.I)
    text = re.sub(r"\bNORTHEAST\b", "NE", text, flags=re.I)
    text = re.sub(r"\bAND\b", "", text, flags=re.I)
    return _broker_name_key(text)


def _same_complete_location(first: ScheduleABrokerRow, second: ScheduleABrokerRow) -> bool:
    return bool(_broker_address_key(first) and _zip_key(first.zip_code)
        and _broker_address_key(first) == _broker_address_key(second)
        and _zip_key(first.zip_code) == _zip_key(second.zip_code)
        and not _location_conflicts(first, second))


def _location_name_compatible(first: object, second: object) -> bool:
    if _broker_alias_core_key(first) and _broker_alias_core_key(first) == _broker_alias_core_key(second):
        return True
    names = [re.findall(r'[A-Z0-9]+', str(value or '').upper()) for value in (first, second)]
    if min(map(len, names)) >= 2 and names[0][:-1] == names[1][:-1]:
        a, b = names[0][-1], names[1][-1]
        suffixes = {'LLC', 'LLP', 'LTD', 'LIMITED', 'INC', 'INCORPORATED', 'CORP', 'CORPORATION'}
        if a != b and any(full in suffixes and len(part) >= 2 and full.startswith(part)
                          for part, full in ((a, b), (b, a))):
            return True
    # FTW's wire-sized names can end mid-word. This is usable only with a
    # complete unique location, never as a name-only/address-change fallback.
    keys = [_broker_name_key(value) for value in (first, second)]
    shorter, longer = sorted(keys, key=len)
    return bool(len(shorter) >= 20 and min(len(str(first or '')), len(str(second or ''))) >= 30
                and longer.startswith(shorter))


def _broker_compensation_matches(extracted: ScheduleABrokerRow, current: ScheduleABrokerRow) -> bool:
    compared = False
    nonzero = False
    for attribute in ("commission_total", "fee_total"):
        proposed = getattr(extracted, attribute)
        current_value = getattr(current, attribute)
        if not str(proposed or "").strip() or not str(current_value or "").strip():
            continue
        compared = True
        proposed_amount = _decimal_amount(proposed)
        current_amount = _decimal_amount(current_value)
        if proposed_amount is None or current_amount is None or abs(proposed_amount - current_amount) > Decimal("1"):
            return False
        nonzero = nonzero or proposed_amount != 0 or current_amount != 0
    return compared and nonzero


def _broker_business_score(extracted: ScheduleABrokerRow, current: ScheduleABrokerRow) -> int:
    """Score duplicate identities using the business values that define each payment row."""
    score = 0
    for attribute in ("commission_total", "fee_total"):
        proposed = getattr(extracted, attribute)
        current_value = getattr(current, attribute)
        if not str(proposed or "").strip() or not str(current_value or "").strip():
            continue
        if _amounts_equivalent(proposed, current_value):
            amount = _decimal_amount(proposed)
            score += 4 if amount not in {None, Decimal("0")} else 1
        else:
            score -= 4

    proposed_purpose = _purpose_key(extracted.purpose)
    current_purpose = _purpose_key(current.purpose)
    if proposed_purpose:
        if current_purpose and proposed_purpose == current_purpose:
            score += 3
        elif not current_purpose:
            score -= 2
        else:
            score -= 3

    proposed_code = _organization_code_key(extracted.organization_code)
    current_code = _organization_code_key(current.organization_code)
    if proposed_code and current_code:
        score += 1 if proposed_code == current_code else -3
    return score


def _purpose_key(value: object) -> str:
    aliases = {
        "COMP": "COMPENSATION",
        "COMM": "COMMISSION",
    }
    words = re.findall(r"[A-Z0-9]+", str(value or "").upper())
    return "".join(aliases.get(word, word) for word in words)


def _organization_code_key(value: object) -> str:
    key = _key(value)
    return key.lstrip("0") or ("0" if key else "")


def _amounts_equivalent(first: object, second: object) -> bool:
    first_amount = _decimal_amount(first)
    second_amount = _decimal_amount(second)
    if first_amount is None or second_amount is None:
        return _key(first) == _key(second)
    return abs(first_amount - second_amount) <= Decimal("1")


def _decimal_amount(value: object) -> Decimal | None:
    text = re.sub(r"[^0-9.-]", "", str(value or ""))
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _key(value: object) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def _broker_address_key(row: ScheduleABrokerRow) -> str:
    """Normalize a street address across one-line and two-line FTW layouts."""
    text = " ".join(
        part for part in (str(row.address_line_1 or "").strip(), str(row.address_line_2 or "").strip()) if part
    ).upper()
    aliases = {
        "STREET": "ST",
        "SUITE": "STE",
        "ROAD": "RD",
        "AVENUE": "AVE",
        "BOULEVARD": "BLVD",
        "PARKWAY": "PKWY",
        "DRIVE": "DR",
    }
    words = re.findall(r"[A-Z0-9]+", text)
    return "".join(aliases.get(word, word) for word in words)


def _tag_index(tag: str) -> int | None:
    bases = (
        "ProvinceOrState", "AddressLine1", "AddressLine2", "FeesPdText",
        "CommPdAmt", "FeesPdAmt", "ForeignAddy", "PostalCode", "ZipCode",
        "Country", "State", "City", "Code", "Name",
    )
    for base in bases:
        if tag.startswith(base) and re.fullmatch(r"\d{1,2}", tag[len(base):]):
            index = int(tag[len(base):])
            return index if index > 0 else None
    return None
