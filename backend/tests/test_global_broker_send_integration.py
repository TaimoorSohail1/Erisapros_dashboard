"""Real prepare -> selected send -> vendor readback without a broker approval."""
from copy import deepcopy
import unittest
import json
from app.models import ExtractedField, ScheduleABrokerRow, FTWilliamsScheduleAMatchRequest, FTWilliamsSendUpdateRequest
import test_new_schedule_broker_integration as integration
import test_ftw_update_preservation_integration as scalar_integration


class AutomaticBrokerSendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await integration.NewScheduleBrokerIntegrationTests.asyncSetUp(self)
        self.row = ScheduleABrokerRow(name='MERCER LLC', commission_total='100', fee_total='5',
                                     decision='REVIEW_REQUIRED')
        await self.repo.update_filing(self.filing.id, {'schedule_a_broker_rows': [self.row]})
        for key, value in [('schedule_a_part_i_1d_contract_policy_number', 'POLICY-02'),
                           ('schedule_a_part_i_1b_insurance_carrier_ein', '98-7654321')]:
            self.fields[key].value = self.fields[key].proposed_value = value
        await self.repo.replace_fields(self.filing.id, list(self.fields.values()))
        self.vendor.brokers['2'] = {'Broker': [
            {'NameXX':'MERCER LLC', 'CommPdAmtXX':'90', 'FeesPdAmtXX':'5', 'CodeXX':'3',
             'FeesPdTextXX':'COMMISSIONS AND FEES', 'NewVendorFieldXX':'preserve'},
            {'NameXX':'PRESERVE LLC', 'CommPdAmtXX':'10', 'FeesPdAmtXX':'0', 'CodeXX':'3', 'FeesPdTextXX':'COMMISSIONS'}]}
        self.vendor.schedules['2'].update(InsBrokerCommTotAmt='100', InsBrokerFeesTotAmt='5')
        await self.service.prepare_review(self.filing.id, send_queries=True)
        self.review = await self.service.select_schedule_a_match(self.filing.id,
            FTWilliamsScheduleAMatchRequest(ftw_seq_no='2'))

    async def asyncTearDown(self):
        await integration.NewScheduleBrokerIntegrationTests.asyncTearDown(self)

    async def test_truncated_legal_suffix_updates_unique_location_and_is_idempotent(self):
        self.vendor.brokers['2']['Broker'][0].update(
            NameXX='NFP CORPORATE SERVICES (NY) LLC', AddressLine1XX='PO BOX 9101',
            CityXX='PLAINVIEW', StateXX='NY', ZipCodeXX='11803', CommPdAmtXX='', FeesPdAmtXX='')
        source = self.row.model_copy(deep=True, update={
            'name':'NFP Corporate Services (NY) LL', 'address_line_1':'PO Box 9101',
            'city':'Plainview', 'state':'NY', 'zip_code':'11803',
            'commission_total':'4249.32', 'fee_total':'1198.65'})
        preserved = deepcopy(self.vendor.brokers['2']['Broker'][1:])
        await self.repo.update_filing(self.filing.id, {'schedule_a_broker_rows':[source]})
        fresh = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertTrue(fresh.broker_updates_pending, fresh.schedule_a_broker_roster.merge_actions)
        result = await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertTrue(result.update_verification_success, result.error_message)
        saved = self.vendor.brokers['2']['Broker']
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[0]['CommPdAmtXX'], '4249')
        self.assertEqual(saved[0]['FeesPdAmtXX'], '1199')
        self.assertEqual(saved[0]['NewVendorFieldXX'], 'preserve')
        self.assertEqual(saved[1:], preserved)
        await self.service.prepare_review(self.filing.id, send_queries=True)
        count = len(self.vendor.sent)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertEqual(len(self.vendor.sent), count)

    async def test_descriptive_purpose_does_not_block_explicit_payment_buckets(self):
        self.row.purpose='Agent or Broker of Record'
        await self.repo.update_filing(self.filing.id,{'schedule_a_broker_rows':[self.row]})
        await self.service.prepare_review(self.filing.id,send_queries=True)
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[],include_broker_updates=True))
        self.assertTrue(result.update_verification_success,result.error_message)
        saved={row['NameXX']:row for row in self.vendor.brokers['2']['Broker']}
        self.assertEqual(saved['MERCER LLC']['CommPdAmtXX'],'100')
        self.assertEqual(saved['MERCER LLC']['FeesPdAmtXX'],'5')
        self.assertEqual(saved['PRESERVE LLC']['CommPdAmtXX'],'10')

    async def test_repeated_identity_roles_send_combined_payments_once_and_preserve_other_rows(self):
        base = {'name':'EXAMPLE BROKER INC', 'address_line_1':'PO BOX 786677',
            'city':'PHILADELPHIA', 'state':'PA', 'zip_code':'19178', 'organization_code':'3'}
        rows = [ScheduleABrokerRow(**base, commission_total='1065', fee_total='94', purpose='COMMISSIONS AND FEES'),
                ScheduleABrokerRow(**base, commission_total='0', fee_total='266', purpose='FEES')]
        first = {'NameXX':base['name'], 'AddressLine1XX':base['address_line_1'],
            'CityXX':'PHILADELPHIA','StateXX':'PA','ZipCodeXX':'19178',
            'CodeXX':'3','FeesPdTextXX':'COMMISSIONS','CommPdAmtXX':'','FeesPdAmtXX':'',
            'NewVendorFieldXX':'preserve'}
        role5 = dict(first, CodeXX='5', FeesPdTextXX='FEES', CommPdAmtXX='7', FeesPdAmtXX='9',
                     NewVendorFieldXX='preserve-role-5')
        self.vendor.brokers['2']['Broker'] = [first, role5, deepcopy(self.vendor.brokers['2']['Broker'][1])]
        preserved = deepcopy(self.vendor.brokers['2']['Broker'][1:])
        parent, sibling = deepcopy(self.vendor.parent), deepcopy(self.vendor.schedules['1'])
        await self.repo.update_filing(self.filing.id,{'schedule_a_broker_rows':rows})
        fresh=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertTrue(fresh.broker_updates_pending, fresh.schedule_a_broker_roster.merge_actions)
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[],include_broker_updates=True))
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertTrue(result.broker_update_verified)
        saved=self.vendor.brokers['2']['Broker']
        self.assertEqual((saved[0]['CommPdAmtXX'],saved[0]['FeesPdAmtXX']),('1065','360'))
        self.assertEqual(saved[0]['NewVendorFieldXX'],'preserve')
        self.assertEqual(saved[1:],preserved)
        self.assertEqual(self.vendor.parent,parent)
        self.assertEqual(self.vendor.schedules['1'],sibling)
        again=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertFalse(again.broker_updates_pending)
        writes=len(self.vendor.sent)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[],include_broker_updates=True))
        self.assertEqual(len(self.vendor.sent),writes)

    async def test_flat_city_and_brand_placeholder_stay_verified_after_first_write(self):
        rows=[ScheduleABrokerRow(name='NFP Corporate Services NY - New York, NY',
            address_line_1='200 Park Avenue, Suite 3202 New York',state='NY',zip_code='10166',
            commission_total='733.57',fee_total='0'),
            ScheduleABrokerRow(name='NFP Corporate Services NY - New York, NY',address_line_1='PO Box 786677',
                city='Philadelphia',state='PA',zip_code='19178-6677',commission_total='477.77',fee_total='0')]
        self.vendor.brokers['2']={'Broker':[
            {'NameXX':'NFP','NewVendorFieldXX':'preserved'},
            {'NameXX':'NFP CORPORATE SERVICES NY - NEW YOR','AddressLine1XX':'PO BOX 786677',
             'CityXX':'PHILADELPHIA','StateXX':'PA','ZipCodeXX':'19178-6677','CommPdAmtXX':'478',
             'FeesPdAmtXX':'0','CodeXX':'3','FeesPdTextXX':'COMMISSIONS'}]}
        await self.repo.update_filing(self.filing.id,{'schedule_a_broker_rows':rows})
        await self.service.prepare_review(self.filing.id,send_queries=True)
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[],include_broker_updates=True))
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertTrue(result.broker_update_verified)
        saved=self.vendor.brokers['2']['Broker']
        self.assertEqual(saved[0]['CityXX'],'NEW YORK')
        self.assertEqual(saved[0]['CommPdAmtXX'],'734')
        self.assertEqual(saved[1]['CommPdAmtXX'],'478')
        self.assertEqual(saved[0]['NewVendorFieldXX'],'preserved')
        count=len(self.vendor.sent)
        review=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertFalse(review.broker_updates_pending)
        self.assertTrue(review.broker_update_verified)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[],include_broker_updates=True))
        self.assertEqual(len(self.vendor.sent),count)

    async def test_send_without_broker_approval_preserves_roster_and_has_verified_receipt(self):
        before_parent = deepcopy(self.vendor.parent)
        before_sibling = deepcopy(self.vendor.schedules['1'])
        self.assertEqual(self.review.schedule_a_broker_roster.write_strategy, 'MERGE')
        self.assertTrue(self.review.broker_updates_pending)
        result = await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertTrue(result.update_verification_success, result.error_message)
        saved = {r['NameXX']: r for r in self.vendor.brokers['2']['Broker']}
        self.assertEqual(saved['MERCER LLC']['CommPdAmtXX'], '100')
        self.assertEqual(saved['MERCER LLC']['NewVendorFieldXX'], 'preserve')
        self.assertEqual(saved['PRESERVE LLC']['CommPdAmtXX'], '10')
        self.assertEqual(self.vendor.schedules['2']['InsBrokerCommTotAmt'], '110')
        self.assertEqual(self.vendor.parent, before_parent)
        self.assertEqual(self.vendor.schedules['1'], before_sibling)
        self.assertIsNotNone(result.update_receipt)
        refreshed = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertFalse(refreshed.broker_updates_pending)
        self.assertTrue(refreshed.broker_update_verified)
        count = len(self.vendor.sent)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertEqual(len(self.vendor.sent), count)

    async def test_unique_recipient_address_change_sends_without_approval_and_is_idempotent(self):
        self.vendor.brokers['2']['Broker'][0].update(
            NameXX='ALLIANT INSURANCE SERVICES INC', AddressLine1XX='916 MAIN ST',
            CityXX='VANCOUVER', StateXX='WA', ZipCodeXX='98660', CommPdAmtXX='0', FeesPdAmtXX='0')
        source = self.row.model_copy(deep=True, update={
            'name': 'ALLIANT INS SERVICES INC', 'address_line_1': '701 B ST FLR 6',
            'city': 'SAN DIEGO', 'state': 'CA', 'zip_code': '92101',
            'commission_total': '4796.98', 'fee_total': '0'})
        original = source.model_dump(mode='json')
        preserved = deepcopy(self.vendor.brokers['2']['Broker'][1:])
        await self.repo.update_filing(self.filing.id, {'schedule_a_broker_rows': [source]})
        fresh = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertTrue(fresh.broker_updates_pending, fresh.schedule_a_broker_roster.merge_actions)
        result = await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertTrue(result.update_verification_success, result.error_message)
        self.assertTrue(result.broker_update_verified)
        saved = self.vendor.brokers['2']['Broker']
        self.assertEqual(saved[0]['CommPdAmtXX'], '4797')  # Existing FTW whole-dollar contract.
        self.assertEqual(saved[0]['CityXX'], 'SAN DIEGO')
        self.assertEqual(saved[0]['StateXX'], 'CA')
        self.assertEqual(saved[0]['NewVendorFieldXX'], 'preserve')
        self.assertEqual(saved[1:], preserved)
        stored = await self.repo.get_filing(self.filing.id)
        self.assertEqual(stored.schedule_a_broker_rows[0].model_dump(mode='json'), original)
        refreshed = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertFalse(refreshed.broker_updates_pending)
        count = len(self.vendor.sent)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertEqual(len(self.vendor.sent), count)

    async def test_separate_payments_for_one_recipient_are_combined_before_send_and_readback(self):
        self.vendor.brokers['2']['Broker'][0].update(
            NameXX='CENTRO BENEFITS RESEARCH LLC', AddressLine1XX='325 N KIRKWOOD ROAD',
            AddressLine2XX='SUITE 300', CityXX='KIRKWOOD', StateXX='MO', ZipCodeXX='63122')
        commission = self.row.model_copy(deep=True, update={
            'name': 'CENTRO BENEFITS RESEARCH LLC', 'address_line_1': '24500 CHAGRIN BLVD STE 365',
            'city': 'BEACHWOOD', 'state': 'OH', 'zip_code': '44122-5646',
            'commission_total': '7484', 'fee_total': '0'})
        fees = commission.model_copy(deep=True, update={'commission_total': '0', 'fee_total': '1497'})
        original = [row.model_dump(mode='json') for row in [commission, fees]]
        preserved = deepcopy(self.vendor.brokers['2']['Broker'][1:])
        await self.repo.update_filing(self.filing.id, {'schedule_a_broker_rows': [commission, fees]})
        fresh = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertTrue(fresh.broker_updates_pending, fresh.schedule_a_broker_roster.merge_actions)
        result = await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertTrue(result.update_verification_success, result.error_message)
        saved = self.vendor.brokers['2']['Broker']
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[0]['CommPdAmtXX'], '7484')
        self.assertEqual(saved[0]['FeesPdAmtXX'], '1497')
        self.assertEqual(saved[0]['CityXX'], 'BEACHWOOD')
        self.assertEqual(saved[0].get('AddressLine2XX'), '')
        self.assertEqual(saved[0]['NewVendorFieldXX'], 'preserve')
        self.assertEqual(saved[1:], preserved)
        stored = await self.repo.get_filing(self.filing.id)
        self.assertEqual([r.model_dump(mode='json') for r in stored.schedule_a_broker_rows], original)
        refreshed = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertFalse(refreshed.broker_updates_pending)
        self.assertTrue(refreshed.broker_update_verified)
        count = len(self.vendor.sent)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertEqual(len(self.vendor.sent), count)

    async def test_legacy_flat_source_has_one_structured_send_and_verified_receipt(self):
        await self.repo.update_filing(self.filing.id, {'schedule_a_broker_rows': [], 'schedule_a_broker_roster': None})
        await self.repo.add_fields([ExtractedField(filing_id=self.filing.id, source_field_name=suffix,
            normalized_field_name=suffix, mapped_rule_key='schedule_a_part_i_' + suffix,
            form_type='SCHEDULE_A', source_document_type='SCHEDULE_A', value=value, proposed_value=value)
            for suffix,value in [('3a_name_of_agent_broker_person','MERCER LLC'),
                                 ('3b_amount_of_commissions','100'),('3c_amount_of_fees','5')]])
        result = await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertTrue(result.update_verification_success, result.error_message)
        self.assertIsNotNone(result.update_receipt)

    async def test_new_recipient_payment_parts_create_one_row_and_do_not_duplicate_on_retry(self):
        source = self.row.model_copy(deep=True, update={
            'name': 'NEW BENEFITS LLC', 'address_line_1': '100 MAIN ST',
            'city': 'ATLANTA', 'state': 'GA', 'zip_code': '30339',
            'commission_total': '100.25', 'fee_total': '0'})
        fees = source.model_copy(deep=True, update={'commission_total': '0', 'fee_total': '25.25'})
        preserved = deepcopy(self.vendor.brokers['2']['Broker'])
        await self.repo.update_filing(self.filing.id, {'schedule_a_broker_rows': [source, fees]})
        await self.service.prepare_review(self.filing.id, send_queries=True)
        result = await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertTrue(result.update_verification_success, result.error_message)
        saved = self.vendor.brokers['2']['Broker']
        self.assertEqual(saved[:2], preserved)
        self.assertEqual(len(saved), 3)
        self.assertEqual(saved[2]['CommPdAmtXX'], '100')
        self.assertEqual(saved[2]['FeesPdAmtXX'], '25')
        refreshed = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertFalse(refreshed.broker_updates_pending)
        count = len(self.vendor.sent)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertEqual(len(self.vendor.sent), count)
        refreshed = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertTrue(refreshed.broker_update_verified)
        self.assertFalse(refreshed.broker_updates_pending)

    async def test_automatic_merge_accepts_address_line_reflow_and_preserves_other_vendor_rows(self):
        self.vendor.brokers['2']['Broker'][0].update(AddressLine1XX='123 MAIN STREET',AddressLine2XX='SUITE 100',
            CityXX='BOSTON',StateXX='MA',ZipCodeXX='02110')
        self.vendor.brokers['2']['Broker'][1].update(AddressLine2XX='BILLING DEPARTMENT',OtherVendorFieldXX='untouched')
        preserved=deepcopy(self.vendor.brokers['2']['Broker'][1:])
        source=self.row.model_copy(deep=True,update={'address_line_1':'123 MAIN STREET SUITE 100',
            'address_line_2':'','city':'BOSTON','state':'MA','zip_code':'02110'})
        await self.repo.update_filing(self.filing.id,{'schedule_a_broker_rows':[source]})
        fresh=await self.service.prepare_review(self.filing.id,send_queries=True)
        selected_record=next(record for record in fresh.schedule_a_records if str(record['ftw_seq_no'])=='2')
        self.assertEqual(selected_record['query_subparts']['Broker'][0]['AddressLine2XX'],'SUITE 100')
        self.assertIsNone(self.service._missing_schedule_a_records_for_safe_send(fresh))
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[],include_broker_updates=True))
        self.assertTrue(result.update_verification_success,result.error_message)
        saved=self.vendor.brokers['2']['Broker']
        selected=next(r for r in saved if r['NameXX']=='MERCER LLC')
        self.assertEqual(selected['AddressLine1XX'],'123 MAIN STREET SUITE 100')
        self.assertEqual(selected.get('AddressLine2XX'),'')
        self.assertEqual(selected['NewVendorFieldXX'],'preserve')
        self.assertEqual(saved[1:],preserved)
        self.assertTrue(result.broker_update_verified)

    async def test_automatic_merge_sends_partial_address_without_claiming_reviewer_approval(self):
        source=self.row.model_copy(deep=True,update={
            'address_line_1':'200 Park Avenue, Suite 3202 New York',
            'city':'','state':'','zip_code':''})
        original=source.model_dump(mode='json')
        await self.repo.update_filing(self.filing.id,{'schedule_a_broker_rows':[source]})
        preserved=deepcopy(self.vendor.brokers['2']['Broker'][1:])
        fresh=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertTrue(fresh.broker_updates_pending,fresh.schedule_a_broker_roster.merge_actions)
        self.assertEqual(fresh.schedule_a_broker_roster.merge_actions[0]['action'],'UPDATE')
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[],include_broker_updates=True))
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertTrue(result.broker_update_verified)
        rows=self.vendor.brokers['2']['Broker']
        selected=next(r for r in rows if r['NameXX']=='MERCER LLC')
        self.assertEqual(selected['CommPdAmtXX'],'100')
        self.assertEqual(selected['AddressLine1XX'],'200 PARK AVENUE')
        self.assertEqual(selected['AddressLine2XX'],'SUITE 3202 NEW YORK')
        self.assertFalse(any(selected.get(tag) for tag in ['CityXX','StateXX','ZipCodeXX']))
        self.assertEqual(selected['NewVendorFieldXX'],'preserve')
        self.assertEqual(rows[1:],preserved)
        stored=await self.repo.get_filing(self.filing.id)
        self.assertEqual(stored.schedule_a_broker_rows[0].model_dump(mode='json'),original)
        self.assertFalse(stored.schedule_a_broker_roster and stored.schedule_a_broker_roster.reviewer_confirmation)
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertFalse(refreshed.broker_updates_pending)
        count=len(self.vendor.sent)
        await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[],include_broker_updates=True))
        self.assertEqual(len(self.vendor.sent),count)

    async def test_new_schedule_accepts_usable_broker_with_only_a_partial_address(self):
        source=self.row.model_copy(deep=True,update={'name':'NEW OPTIONAL ADDRESS LLC',
            'address_line_1':'100 MAIN STREET','city':'','state':'NY','zip_code':''})
        await self.repo.update_filing(self.filing.id,{'schedule_a_broker_rows':[source]})
        policy=self.fields['schedule_a_part_i_1d_contract_policy_number']
        policy.value=policy.proposed_value='NEW-PARTIAL-111'
        await self.repo.replace_fields(self.filing.id,list(self.fields.values()))
        await self.service.prepare_review(self.filing.id,send_queries=True)
        fresh=await self.service.select_schedule_a_match(self.filing.id,FTWilliamsScheduleAMatchRequest(
            create_new=True,confirm_new_target=True,carrier='Example Insurance Company',
            carrier_ein='98-7654321',contract='NEW-PARTIAL-111'))
        self.assertTrue(fresh.broker_updates_pending,fresh.schedule_a_broker_roster.merge_actions)
        self.assertEqual(fresh.schedule_a_broker_roster.merge_actions[0]['action'],'ADD')
        before=deepcopy(self.vendor.schedules)
        result=await self.service.send_approved_update(self.filing.id,FTWilliamsSendUpdateRequest(
            selected_field_ids=[c.field_id for c in fresh.fields if c.update_included and c.changed
                and c.decision=='WILL_UPDATE'],include_broker_updates=True))
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertTrue(result.broker_update_verified)
        created=next(seq for seq in self.vendor.schedules if seq not in before)
        selected=self.vendor.brokers[created]['Broker'][0]
        self.assertEqual(selected['NameXX'],'NEW OPTIONAL ADDRESS LLC')
        self.assertEqual(selected['AddressLine1XX'],'100 MAIN STREET')
        self.assertEqual(selected['StateXX'],'NY')
        self.assertFalse(selected.get('CityXX') or selected.get('ZipCodeXX'))
        for seq in before:self.assertEqual(self.vendor.schedules[seq],before[seq])
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(refreshed.ftw_seq_no,created)
        self.assertFalse(refreshed.broker_updates_pending)

    async def test_wire_name_length_normalization_does_not_add_duplicate_brokers_on_repeat(self):
        row = ScheduleABrokerRow(name='A VERY LONG BROKER RECIPIENT LEGAL BUSINESS NAME LLC',
                                 commission_total='100', fee_total='0')
        await self.repo.update_filing(self.filing.id, {'schedule_a_broker_rows': [row]})
        result = await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[], include_broker_updates=True))
        self.assertTrue(result.update_verification_success, result.error_message)
        self.assertEqual(len(self.vendor.brokers['2']['Broker']), 3)
        refreshed = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertFalse(refreshed.broker_updates_pending)

    async def test_new_group_readback_keeps_its_own_sequence_without_inventing_vendor_benefit_flags(self):
        import hashlib
        from app.models import Filing,ScheduleASourceGroupContext
        from app.services.automation_validation import source_binding
        from app.services.schedule_a_group_workflow import parent_field_binding
        digest=hashlib.sha256(self.source).hexdigest()
        parent=await self.repo.create_filing(Filing(file_name='Parent.pdf',content_type='application/pdf',
            file_size=len(self.source),s3_key='parent-original',schedule_a_grouping_state='READY',
            package_documents=[{'document_type':'SCHEDULE_A','file_name':'Parent.pdf','s3_key':'parent-original',
                'source_sha256':digest,'filing_year':'2025'}]))
        shared=await self.repo.add_fields([field.model_copy(deep=True,update={'id':None,'filing_id':parent.id})
            for field in self.fields.values() if field.form_type=='FORM_5500'])
        await self.repo.update_filing(parent.id,{'schedule_a_group_ids':[self.filing.id]})
        context=ScheduleASourceGroupContext(group_key='life',original_source_key='parent-original',
            original_source_sha256=digest,original_file_name='Parent.pdf',pages=[1],view_sha256=digest,
            parent_source_binding=source_binding(parent),parent_field_binding=parent_field_binding(shared),
            benefit='LIFE INSURANCE',ready=True)
        await self.repo.update_filing(self.filing.id,{'schedule_a_parent_filing_id':parent.id,'schedule_a_source_group':context})
        policy=self.fields['schedule_a_part_i_1d_contract_policy_number']
        policy.value=policy.proposed_value='NEW-GROUP-333'
        await self.repo.replace_fields(self.filing.id,list(self.fields.values()))
        await self.service.prepare_review(self.filing.id,send_queries=True)
        new_review=await self.service.select_schedule_a_match(self.filing.id,FTWilliamsScheduleAMatchRequest(
            create_new=True,confirm_new_target=True,carrier='Example Insurance Company',
            carrier_ein='98-7654321',contract='NEW-GROUP-333'))
        before=deepcopy(self.vendor.schedules)
        result=await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=[c.field_id for c in new_review.fields
                if c.update_included and c.changed and c.decision=='WILL_UPDATE'],include_broker_updates=True))
        self.assertTrue(result.update_verification_success,result.error_message)
        self.assertTrue(result.broker_update_verified)
        created=next(seq for seq in self.vendor.schedules if seq not in before)
        self.assertEqual(result.ftw_seq_no,created)
        self.assertEqual(result.update_receipt.ftw_seq_no,created)
        for seq in before:self.assertEqual(self.vendor.schedules[seq],before[seq])
        self.assertNotIn('LifeInsurInd',self.vendor.schedules[created],'Matching context must not become fabricated wire data.')
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(refreshed.ftw_seq_no,created)
        self.assertFalse(refreshed.broker_updates_pending)

    async def test_restored_new_policy_uses_printed_base_without_appending_zero_reporting_unit(self):
        from app.models import FTWilliamsReview
        base='000010123450';raw=base+'00000'
        for key,value in [('schedule_a_part_i_1a_name_of_insurance_company','The Lincoln National Life Insurance Company'),
                          ('schedule_a_part_i_1b_insurance_carrier_ein','35-0472300'),
                          ('schedule_a_part_i_1d_contract_policy_number',raw)]:
            self.fields[key].value=self.fields[key].proposed_value=value
        policy=self.fields['schedule_a_part_i_1d_contract_policy_number']
        policy.source_document_type='SCHEDULE_A';policy.page=2
        policy.source_text=f'(d) Contract or identification number: {base} 00000'
        await self.repo.replace_fields(self.filing.id,list(self.fields.values()))
        await self.repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=self.filing.id,status='UPDATE_FAILED',
            update_attempted_count=1,schedule_a_restore_success=True,schedule_a_match={
                'create_new':True,'source':'AUTO_NEW_SCHEDULE_A','schedule_desc':'LINCOLN',
                'contract':raw,'carrier_ein':'35-0472300'}))
        fresh=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(fresh.schedule_a_match['contract'],base)
        self.assertIn(f'<InsContractNum>{base}</InsContractNum>',fresh.update_xml_schedule_a)
        before=deepcopy(self.vendor.schedules)
        result=await self.service.send_approved_update(self.filing.id,FTWilliamsSendUpdateRequest(
            selected_field_ids=[c.field_id for c in fresh.fields if c.update_included and c.changed
                and c.decision=='WILL_UPDATE'],include_broker_updates=True))
        self.assertTrue(result.update_verification_success,result.error_message)
        created=next(seq for seq in self.vendor.schedules if seq not in before)
        self.assertEqual(self.vendor.schedules[created]['InsContractNum'],base)
        for seq in before:self.assertEqual(self.vendor.schedules[seq],before[seq])
        refreshed=await self.service.prepare_review(self.filing.id,send_queries=True)
        self.assertEqual(refreshed.ftw_seq_no,created)
        stored=next(f for f in await self.repo.list_fields(self.filing.id)
            if f.mapped_rule_key=='schedule_a_part_i_1d_contract_policy_number')
        self.assertEqual(stored.value,raw)
        self.assertEqual(stored.proposed_value,base)
        self.assertEqual(stored.source_text,policy.source_text)

    async def test_policy_format_correction_preserves_completed_and_explicit_new_target_choices(self):
        from app.models import FTWilliamsReview
        for mode in ['COMPLETED','MANUAL','CONFIRMED']:
            with self.subTest(mode=mode):
                raw='00001012345000000'
                for key,value in [('schedule_a_part_i_1a_name_of_insurance_company','The Lincoln National Life Insurance Company'),
                                  ('schedule_a_part_i_1b_insurance_carrier_ein','35-0472300'),
                                  ('schedule_a_part_i_1d_contract_policy_number',raw)]:
                    self.fields[key].value=self.fields[key].proposed_value=value
                policy=self.fields['schedule_a_part_i_1d_contract_policy_number']
                policy.source_document_type='SCHEDULE_A';policy.page=2
                policy.source_text='(d) Contract or identification number: 000010123450 00000'
                await self.repo.replace_fields(self.filing.id,list(self.fields.values()))
                await self.repo.update_filing(self.filing.id,{'automation_status':'COMPLETED' if mode=='COMPLETED' else 'DISABLED'})
                await self.repo.upsert_ftwilliams_review(FTWilliamsReview(filing_id=self.filing.id,schedule_a_match={
                    'create_new':True,'source':'MANUAL' if mode=='MANUAL' else 'AUTO_NEW_SCHEDULE_A',
                    'new_target_confirmed':mode=='CONFIRMED','contract':raw,'carrier_ein':'35-0472300'}))
                await self.service.prepare_review(self.filing.id,send_queries=False)
                stored=next(f for f in await self.repo.list_fields(self.filing.id)
                    if f.mapped_rule_key=='schedule_a_part_i_1d_contract_policy_number')
                self.assertEqual(stored.proposed_value,raw)

    async def test_automation_sends_independent_fields_and_brokers_and_keeps_real_conflict_open(self):
        from app.config import get_settings
        from app.models import FTWilliamsQueryResponse, FTWilliamsStatusItem
        from app.services.ftwilliams_automation import FTWAutomationService
        query = self.vendor.run_query
        edit_checks = []
        async def checked_query(payload):
            if payload.operation.startswith('edit_checks_'):
                edit_checks.append(payload.operation)
                return FTWilliamsQueryResponse(operation=payload.operation, configured=True, sent=True, success=True,
                    request_xml='<masked-request />', http_status=200,
                    statuses=[FTWilliamsStatusItem(type='EditCheck', error_code='0')], raw_response='<Status><ErrorCode>0</ErrorCode></Status>')
            return await query(payload)
        self.vendor.run_query = checked_query
        self.vendor.schedules['2']['InsPrsnCoveredEoyCnt'] = ''
        self.vendor.schedules['2']['WlfrTotChargesPaidAmt'] = '900'
        review = await self.service.prepare_review(self.filing.id, send_queries=True)
        review.ftw_browser_customer_id = review.ftw_customer_id
        review.ftw_browser_plan_id = review.ftw_plan_id
        review.browser_mapping_confirmed = True
        await self.repo.upsert_ftwilliams_review(review)
        settings = get_settings().model_copy(update={
            'ftw_automation_enabled': True, 'ftw_automation_auto_send_enabled': True,
            'ftw_local_agent_enabled': False, 'ftwlink_schedule_a_single_record_only': False,
            'ftw_automation_allowed_targets_json': json.dumps([{'ftw_customer_id': review.ftw_customer_id,
                'ftw_plan_id': review.ftw_plan_id, 'year': review.year}])})
        result = await FTWAutomationService(repo=self.repo, review_service=self.service, settings=settings).run(
            self.filing.id, review=review)
        self.assertEqual(result.status, 'ACTION_NEEDED', result.reasons)
        self.assertEqual(self.vendor.schedules['2']['InsPrsnCoveredEoyCnt'], '12')
        self.assertEqual(self.vendor.schedules['2']['WlfrTotChargesPaidAmt'], '900')
        brokers = {r['NameXX']: r for r in self.vendor.brokers['2']['Broker']}
        self.assertEqual(brokers['MERCER LLC']['CommPdAmtXX'], '100')
        saved = await self.repo.get_ftwilliams_review(self.filing.id)
        self.assertEqual(saved.update_progress, 'PARTIAL')
        self.assertTrue(saved.update_verification_success)
        self.assertIn('edit_checks_5500', edit_checks)


class IndependentFormSendTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await scalar_integration.UpdatePreservationIntegrationTests.asyncSetUp(self)

    async def asyncTearDown(self):
        await scalar_integration.UpdatePreservationIntegrationTests.asyncTearDown(self)

    async def test_form_update_does_not_write_schedule_with_unresolved_destination(self):
        from app.services.automatic_update_policy import automatic_selection
        from app.models import FTWFieldDecision
        # A real unmatched source contract; no manual destination override.
        source = self.fields['schedule_a_part_i_1d_contract_policy_number']
        source.value = source.proposed_value = 'UNMATCHED-POLICY'
        await self.repo.replace_fields(self.filing.id, list(self.fields.values()))
        self.vendor.parent['TotActivePartcpCnt'] = ''
        before_schedules = deepcopy(self.vendor.schedules)
        review = await self.service.prepare_review(self.filing.id, send_queries=True)
        self.assertIsNone(review.schedule_a_match)
        selected, brokers = automatic_selection(review)
        field_id = self.fields['form_5500_part_ii_14_active_participants_at_end'].id
        self.assertIn(field_id, selected)
        self.assertFalse(brokers)
        result = await self.service.send_approved_update(self.filing.id,
            FTWilliamsSendUpdateRequest(selected_field_ids=selected, include_broker_updates=brokers))
        self.assertTrue(result.update_verification_success, result.error_message)
        self.assertEqual(self.vendor.parent['TotActivePartcpCnt'], '101')
        self.assertEqual(self.vendor.schedules, before_schedules)
        self.assertFalse(any('DOLScheduleAData' in xml for _, xml in self.vendor.sent))
        self.assertEqual(result.update_progress, 'PARTIAL')
        self.assertTrue(any(f.decision == FTWFieldDecision.WILL_UPDATE and f.form_type == 'SCHEDULE_A'
                            for f in result.fields))
