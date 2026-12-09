"""Independent Form 5500 attachment-count maintenance, never an extraction decision."""
from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import json
import xml.etree.ElementTree as ET
from uuid import uuid4

from app.models import AuditLog, FilingStatus, FormType, FTWAttachmentCountStatus, FTWilliamsQueryRequest
from app.services.ftwilliams_contract import normalize_ftw_update_value


class CountUnavailable(ValueError):
    pass


def attachment_count_xml(identity: dict, count: int) -> str:
    root = ET.Element('ftwLink')
    ET.SubElement(root, 'KeyID').text = '***'
    node = ET.SubElement(ET.SubElement(root, 'DataBatch'), 'DOL5500Data')
    values = {'TransactionType': '1', 'EditCheck': '0', 'Year': identity['year']}
    if identity.get('ftw_customer_id') and identity.get('ftw_plan_id'):
        values.update(FTWCustomerID=identity['ftw_customer_id'], FTWPlanID=identity['ftw_plan_id'])
    else:
        values.update(CustomerID=identity['customer_id'], PlanID=identity['plan_id'])
    values.update(NumSchAAttachedCnt=str(count), SchAAttachedInd='1' if count else '0')
    for tag, value in values.items():
        if tag in {'NumSchAAttachedCnt', 'SchAAttachedInd'}:
            value = normalize_ftw_update_value(FormType.FORM_5500, tag, value)
        ET.SubElement(node, tag).text = value
    return ET.tostring(root, encoding='unicode')


class AttachmentCountService:
    def __init__(self, repo, review_service, settings):
        self.repo, self.review_service, self.settings = repo, review_service, settings
        self.vendor = review_service.ftwilliams

    @staticmethod
    def plan_key(review):
        from app.services.ftwilliams_automation import FTWAutomationService
        return FTWAutomationService._plan_lease_key(review)

    @staticmethod
    def _identity(review):
        identity = {'year': str(review.year or '')}
        if review.ftw_customer_id and review.ftw_plan_id:
            identity.update(ftw_customer_id=review.ftw_customer_id, ftw_plan_id=review.ftw_plan_id)
        elif review.customer_id and review.plan_id:
            identity.update(customer_id=review.customer_id, plan_id=review.plan_id)
        else:
            raise CountUnavailable('The destination plan has not been confirmed.')
        if not identity['year'].isdigit() or len(identity['year']) != 4:
            raise CountUnavailable('The destination year has not been confirmed.')
        return identity

    @staticmethod
    def _check_response_target(response, identity):
        for status in response.statuses:
            for key in ('ftw_customer_id', 'ftw_plan_id', 'customer_id', 'plan_id'):
                actual = getattr(status, key, None)
                if identity.get(key) and actual and str(actual) != str(identity[key]):
                    raise CountUnavailable('FT Williams returned a different destination.')
            if status.plan_year and str(status.plan_year) != identity['year']:
                raise CountUnavailable('FT Williams returned a different filing year.')

    async def _query(self, identity, operation, **extra):
        response = await self.vendor.run_query(FTWilliamsQueryRequest(operation=operation, send=True, **identity, **extra))
        self._check_response_target(response, identity)
        return response

    async def _inventory(self, identity, renew=None):
        if renew:
            await renew()
        parent = await self._query(identity, 'query_5500')
        if not parent.success or len(parent.statuses) != 1 or not parent.statuses[0].query_results:
            raise CountUnavailable('The current-year Form 5500 could not be read completely.')
        header = dict(parent.statuses[0].query_results)
        response = await self._query(identity, 'query_schedule_a')
        if response.statuses and all(str(s.error_code) == '59' for s in response.statuses):
            records = {}
        else:
            if not response.success or not response.statuses or any(str(s.error_code) != '0' or not s.query_results for s in response.statuses):
                raise CountUnavailable('The complete current-year Schedule A inventory is unavailable.')
            records = {}
            for status in response.statuses:
                seq = str(status.ftw_seq_no or '')
                if not seq.isdigit() or int(seq) < 1:
                    raise CountUnavailable('A Schedule A sequence is missing or invalid.')
                if status.query_result_record_count > 1:
                    if len(response.statuses) != 1:
                        raise CountUnavailable('The Schedule A inventory contains mixed combined records.')
                    expected = status.query_result_record_count
                    upper = max(int(seq), expected)
                    if upper > 1000:
                        raise CountUnavailable('The Schedule A inventory exceeds the verified enumeration range.')
                    # The all-schedules response reports its full cardinality. Read
                    # individual slots so gaps, repeated policies and brokers do not
                    # flatten into one schedule or silently undercount after slot 20.
                    for start in range(1, upper + 1, 10):
                        if renew:
                            await renew()
                        slots = await asyncio.gather(*(self._query(identity, 'query_schedule_a', ftw_seq_no=str(i))
                                                      for i in range(start, min(start + 10, upper + 1))))
                        for i, slot in enumerate(slots, start):
                            if slot.statuses and all(str(s.error_code) == '59' for s in slot.statuses):
                                continue
                            if not slot.success or len(slot.statuses) != 1:
                                raise CountUnavailable('An individual Schedule A could not be read.')
                            item = slot.statuses[0]
                            if (str(item.error_code) != '0' or item.query_result_record_count != 1 or not item.query_results
                                    or (item.ftw_seq_no and str(item.ftw_seq_no) != str(i))):
                                raise CountUnavailable('An individual Schedule A response is incomplete.')
                            records[str(i)] = {'values': item.query_results, 'subparts': item.query_subparts}
                    if len(records) != expected:
                        raise CountUnavailable('The individual Schedule As do not match the complete inventory count.')
                    break
                record = {'values': status.query_results, 'subparts': status.query_subparts}
                if seq in records and records[seq] != record:
                    raise CountUnavailable('Two inventory results disagree for the same Schedule A.')
                records[seq] = record
        fingerprint = hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest()
        return header, records, fingerprint

    @staticmethod
    def _matches(header, count):
        text = str(header.get('NumSchAAttachedCnt', '')).strip()
        return text.isdigit() and int(text) == count and str(header.get('SchAAttachedInd', '0')) == ('1' if count else '0')

    async def sync(self, filing_id, *, owned_plan_key=None, owned_plan_lease_id=None):
        if not self.settings.ftw_attachment_count_sync_enabled:
            return None
        filing = await self.repo.get_filing(filing_id)
        review = await self.repo.get_ftwilliams_review(filing_id)
        inactive = {FilingStatus.DELETED, FilingStatus.SUPERSEDED, FilingStatus.REJECTED}
        if not filing or not review or filing.status in inactive:
            return None
        # Respect evaluation-only runs, split-source validity and import ownership.
        if await self.repo.validation_hold_for_filing(filing_id):
            return None
        from app.services.automation_validation import assert_filing_mutations_allowed
        from app.services.import_outbox import assert_import_not_refreshing
        from app.services.ftw_qa_guard import is_qa_scoped
        from app.services.ftwilliams_automation import FTWAutomationPolicy
        state = FTWAttachmentCountStatus(state='UNAVAILABLE')
        lease_id, acquired = owned_plan_lease_id or str(uuid4()), False
        key = self.plan_key(review)
        async def authorize_source():
            await assert_import_not_refreshing(self.repo, filing_id)
            await assert_filing_mutations_allowed(filing_id, self.repo)
            source = await self.repo.get_filing(filing_id)
            if not source or source.status in inactive:
                raise CountUnavailable('This filing is no longer active; no count update was sent.')
            if is_qa_scoped(source, self.settings):
                raise CountUnavailable('Count maintenance is excluded from scoped QA sources.')

        try:
            await authorize_source()
            if (not review.current_query_success or review.current_query_complete is not True
                    or not review.current_year_exists or review.bring_forward_required or review.active_failure):
                raise CountUnavailable('The current-year destination must be confirmed before maintaining its count.')
            target_error = FTWAutomationPolicy(self.settings)._test_target_error(review)
            if target_error:
                raise CountUnavailable(target_error)
            identity = self._identity(review)
            if not key or (owned_plan_key and (owned_plan_key != key or not owned_plan_lease_id)):
                raise CountUnavailable('The confirmed destination changed before count maintenance.')
            if not owned_plan_key:
                acquired = await self.repo.try_acquire_ftw_plan_lease(key, lease_id, self.settings.ftw_automation_lease_seconds)
                if not acquired:
                    state.state, state.reason = 'PENDING', 'Another update owns this plan year; count maintenance will retry later.'
                    return await self._save(filing_id, state)
            async def renew():
                if not await self.repo.renew_ftw_plan_lease(key, lease_id, self.settings.ftw_automation_lease_seconds):
                    raise CountUnavailable('The plan-year lock expired; refresh the inventory before retrying.')

            for attempt in range(2):
                header, records, fingerprint = await self._inventory(identity, renew)
                count = len(records)
                state.current_count, state.expected_count, state.inventory_sha256 = header.get('NumSchAAttachedCnt'), count, fingerprint
                if self._matches(header, count):
                    state.state, state.verified_at, state.reason = 'VERIFIED', datetime.utcnow(), 'The saved attachment count matches the current-year Schedule A inventory.'
                    return await self._save(filing_id, state)
                if str(header.get('LockedStatus', '')).casefold() not in {'unlocked', '0', 'no', 'n', 'false'}:
                    raise CountUnavailable('FT Williams has not confirmed this Form 5500 is editable.')
                # Recheck source/destination authorization immediately before the
                # count-only write. Neither scalar nor broker payload is included.
                await authorize_source()
                current = await self.repo.get_ftwilliams_review(filing_id)
                if not current or self._identity(current) != identity or self.plan_key(current) != key:
                    raise CountUnavailable('The confirmed destination changed before count maintenance.')
                await renew()
                state.state, state.attempted, state.reason = 'PENDING', True, 'Verifying the saved attachment count.'
                await self._save(filing_id, state)
                await self.repo.add_audit(AuditLog(filing_id=filing_id,event='FTW_ATTACHMENT_COUNT_SEND_STARTED',
                    message='Maintaining Form 5500 line 10b(3) from the current-year Schedule A inventory.',
                    details={'previous_count':state.current_count,'expected_count':count,'inventory_sha256':fingerprint,'target':identity}))
                try:
                    await self.vendor.send_xml('update_5500', attachment_count_xml(identity, count))
                except Exception:
                    # An unknown acknowledgement is not proof of failure; query
                    # first and never blindly repeat the same write.
                    pass
                after, after_records, after_hash = await self._inventory(identity, renew)
                other = lambda values: {k:v for k,v in values.items() if k not in {'NumSchAAttachedCnt','SchAAttachedInd'}}
                if other(after) != other(header):
                    raise CountUnavailable('Other Form 5500 values changed during count verification; refresh before retrying.')
                if after_hash != fingerprint:
                    if attempt == 0:
                        continue
                    raise CountUnavailable('The Schedule A inventory changed during count verification.')
                if self._matches(after, len(after_records)):
                    state.state, state.current_count, state.verified_at, state.reason = 'VERIFIED', after.get('NumSchAAttachedCnt'), datetime.utcnow(), 'Attachment count updated and verified in FT Williams.'
                    return await self._save(filing_id, state)
                state.state, state.reason = 'PENDING', 'The attachment count was not confirmed by FT Williams; other verified updates are retained.'
                return await self._save(filing_id, state)
        except Exception as exc:
            state.state = 'PENDING' if state.attempted else 'UNAVAILABLE'
            state.reason = str(exc) if isinstance(exc, CountUnavailable) else 'Attachment count could not be checked; other updates are unchanged.'
            return await self._save(filing_id, state)
        finally:
            if acquired:
                await self.repo.release_ftw_plan_lease(key, lease_id)

    async def _save(self, filing_id, state):
        await self.repo.save_ftw_attachment_count(filing_id, state.model_dump())
        if state.state == 'VERIFIED' and state.attempted:
            await self.repo.add_audit(AuditLog(filing_id=filing_id,event='FTW_ATTACHMENT_COUNT_VERIFIED',
                message='Form 5500 Schedule A attachment count verified.',details=state.model_dump(mode='json')))
        return state
