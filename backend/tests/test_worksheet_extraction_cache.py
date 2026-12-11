from io import BytesIO
import unittest
import zipfile
from unittest.mock import AsyncMock
from xml.sax.saxutils import escape
from app.models import Filing
from app.repositories import MemoryRepository
from app.services.extractor import ExtractionService
from app.services.shared_worksheet_decisions import SharedWorksheetDecisions


def worksheet(phone='202-555-0100'):
    out=BytesIO()
    with zipfile.ZipFile(out,'w') as archive:
        archive.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'+
            ''.join('<w:p><w:r><w:t>'+escape(line)+'</w:t></w:r></w:p>' for line in [
                'Plan sponsor name','EXAMPLE LLC','Plan sponsor address','123 Main St Boston MA 02110',
                'Plan sponsor phone number',phone,'EIN','12-3456789','Business code','123456'])+'</w:body></w:document>')
    return out.getvalue()


class WorksheetExtractionCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_source_is_reused_but_changed_source_or_client_is_reparsed(self):
        repo=MemoryRepository();cache=SharedWorksheetDecisions(repo);extractor=ExtractionService()
        extractor.extract_document=AsyncMock(wraps=extractor.extract_document)
        filing=await repo.create_filing(Filing(file_name='a.pdf',content_type='application/pdf',file_size=1,s3_key='a',
            workspace_id='workspace',dashboard_client_group_key='client-a'))
        body=worksheet()
        first=await cache.extract_worksheet(filing,body,'Worksheet 2025.docx','rules-v1',extractor)
        second=await cache.extract_worksheet(filing,body,'Worksheet 2025.docx','rules-v1',extractor)
        self.assertTrue(second.raw['worksheet_cache']['hit'])
        self.assertEqual(extractor.extract_document.await_count,1)
        second.fields[0].value='MUTATED RETURN VALUE'
        third=await cache.extract_worksheet(filing,body,'Worksheet 2025.docx','rules-v1',extractor)
        self.assertNotEqual(third.fields[0].value,'MUTATED RETURN VALUE')
        changed=await cache.extract_worksheet(filing,worksheet('202-555-0199'),'Worksheet 2025.docx','rules-v1',extractor)
        self.assertFalse(changed.raw['worksheet_cache']['hit'])
        self.assertEqual(extractor.extract_document.await_count,2)
        other=filing.model_copy(update={'dashboard_client_group_key':'client-b'})
        await cache.extract_worksheet(other,body,'Worksheet 2025.docx','rules-v1',extractor)
        self.assertEqual(extractor.extract_document.await_count,3)
