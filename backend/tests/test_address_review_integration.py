"""Source text -> real review comparison -> outgoing Form 5500 address values."""
import unittest

import test_ftw_update_preservation_integration as integration
from app.models import DocumentType, FormType
from app.services.extractor import parse_plan_worksheet_text
from app.services.mapping import map_extraction_to_rules
from app.services.xml_builder import update_values_for_form


class AddressReviewIntegrationTests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = integration.UpdatePreservationIntegrationTests.asyncSetUp
    asyncTearDown = integration.UpdatePreservationIntegrationTests.asyncTearDown

    async def compare_address(self, source, current=None):
        self.vendor.parent.update(current or {
            'SDAddressLine1': '212 DOLSON AVENUE', 'SDCity': 'MIDDLETOWN',
            'SDState': 'NY', 'SDZipCode': '10940',
        })
        extracted = parse_plan_worksheet_text(
            'Plan sponsor address\n' + source + '\nPlan sponsor phone number\n555-555-0100')
        mapped = map_extraction_to_rules(self.filing.id, extracted, form_type=FormType.FORM_5500,
                                         source_document_type=DocumentType.PLAN_WORKSHEET)
        fields = await self.repo.add_fields(mapped['fields'])
        field = next(f for f in fields if f.mapped_rule_key == 'form_5500_part_i_1f_plan_sponsor_address')
        review = await self.service.prepare_review(self.filing.id, send_queries=True)
        row = next(f for f in review.fields if f.field_id == field.id)
        return field, row

    async def test_punctuation_spacing_and_case_skip_without_repacking_address(self):
        field, row = await self.compare_address('212 dolson avenue,   Middletown, ny 10940')
        self.assertEqual(row.decision, 'NO_CHANGE')
        self.assertFalse(row.changed or row.update_included or row.validation_blocking)
        values = update_values_for_form([field], FormType.FORM_5500, current_values=self.vendor.parent)
        self.assertFalse(any(k.startswith('SDAddress') or k in {'SDCity', 'SDState', 'SDZipCode'} for k in values))

    async def test_reported_four_digit_zip_is_literal_in_source_and_remains_a_conflict(self):
        field, row = await self.compare_address('212 DOLSON AVENUE MIDDLETOWN NY 1094')
        self.assertEqual(field.value, '212 DOLSON AVENUE MIDDLETOWN NY 1094')
        self.assertEqual(row.decision, 'CONFLICT')
        self.assertTrue(row.changed)

    async def test_a_different_unit_is_not_discarded(self):
        _, row = await self.compare_address('212 DOLSON AVENUE SUITE 2 MIDDLETOWN NY 10940')
        self.assertEqual(row.decision, 'CONFLICT')
        self.assertTrue(row.changed)
