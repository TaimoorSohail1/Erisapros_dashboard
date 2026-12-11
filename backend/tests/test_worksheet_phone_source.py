import hashlib,unittest
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile
from app.models import Filing
from app.repositories import MemoryRepository
from app.services.field_rules import DEFAULT_FIELD_RULES
from app.services.worksheet_phone_source import recover_missing_phone,RULE


class WorksheetPhoneSourceTests(unittest.IsolatedAsyncioTestCase):
    async def scenario(self):
        buffer=BytesIO()
        with ZipFile(buffer,'w') as archive:
            archive.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                '<w:p><w:r><w:t>Plan sponsor phone number</w:t></w:r></w:p>'
                '<w:p><w:r><w:t>(202) 555-0147</w:t></w:r></w:p></w:body></w:document>')
        body=buffer.getvalue()
        repo=MemoryRepository()
        filing=await repo.create_filing(Filing(file_name='schedule.pdf',s3_key='schedule',content_type='application/pdf',file_size=1,
            package_documents=[{'file_name':'Plan Worksheet.docx','s3_key':'worksheet','document_type':'PLAN_WORKSHEET',
                'source_sha256':hashlib.sha256(body).hexdigest()}]))
        return repo,filing,body

    async def test_older_import_gains_optional_phone_once_without_replacing_existing_data(self):
        repo,filing,body=await self.scenario()
        with patch('app.services.storage.StorageService.load_pdf',return_value=body):
            filing,fields=await recover_missing_phone(repo,filing,[],DEFAULT_FIELD_RULES)
            self.assertEqual(len(fields),1)
            self.assertEqual(fields[0].mapped_rule_key,RULE)
            self.assertEqual(fields[0].value,'(202) 555-0147')
            await recover_missing_phone(repo,filing,fields,DEFAULT_FIELD_RULES)
        self.assertEqual(len(await repo.list_fields(filing.id)),1)

    async def test_changed_hash_or_concurrent_source_replacement_cannot_add_a_field(self):
        for race in [False,True]:
            repo,filing,body=await self.scenario()
            def load(*args):
                if race:repo.filings[filing.id].package_documents[0]['source_sha256']='f'*64
                return body if race else b'changed bytes'
            with patch('app.services.storage.StorageService.load_pdf',side_effect=load):
                await recover_missing_phone(repo,filing,[],DEFAULT_FIELD_RULES)
            self.assertEqual(await repo.list_fields(filing.id),[])

    async def test_a_published_disabled_or_ignored_phone_rule_is_respected(self):
        repo,filing,body=await self.scenario()
        with patch('app.services.storage.StorageService.load_pdf',side_effect=AssertionError('No read expected')):
            await recover_missing_phone(repo,filing,[],[])
            ignored=[r.model_copy(update={'priority':'IGNORE'}) for r in DEFAULT_FIELD_RULES if r.key==RULE]
            await recover_missing_phone(repo,filing,[],ignored)
        self.assertEqual(await repo.list_fields(filing.id),[])
