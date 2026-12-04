"""A printed ordinal before Floor/FL is a unit, not a missing locality."""
import hashlib
from unittest.mock import patch
import pytest
from app.services.broker_address_policy import split_flat_source_address


@pytest.mark.parametrize('source,expected',[
    ('340 MADISON AVENUE 21ST FLOOR NEW YORK NY 10173',('340 MADISON AVENUE','21ST FLOOR','NEW YORK','NY','10173')),
    ('100 FRONT STREET 20TH FLOOR WORCESTER MA 01608',('100 FRONT STREET','20TH FLOOR','WORCESTER','MA','01608')),
    ('701 B STREET 6TH FL SAN DIEGO CA 92101',('701 B STREET','6TH FL','SAN DIEGO','CA','92101')),
])
def test_literal_ordinal_floor_keeps_street_unit_city_and_postal_roles(source,expected):
    assert split_flat_source_address(source)==expected


def test_unknown_street_city_boundary_does_not_become_verified():
    assert split_flat_source_address('50 ROAD AMERICA STREET NEW YORK NY 10005') is None
    assert split_flat_source_address('340 MADISON AVENUE 21ST FLOOR NY 10173') is None


@pytest.mark.asyncio
async def test_verified_portal_roster_does_not_acquire_a_false_partial_address_hold():
    from test_guardian_portal_payments import PAGES,pdf
    from app.models import Filing
    from app.repositories import MemoryRepository
    from app.services.schedule_a_source_verification import verify_stored_schedule_a_source
    source=[(p,t.replace('50 EXAMPLE ROAD BOSTON MA 02110','340 MADISON AVENUE 21ST FLOOR NEW YORK NY 10173')) for p,t in PAGES]
    content=pdf(source);repo=MemoryRepository()
    filing=await repo.create_filing(Filing(file_name='guardian.pdf',content_type='application/pdf',file_size=len(content),s3_key='source',
        package_documents=[{'file_name':'guardian.pdf','document_type':'SCHEDULE_A','s3_key':'source',
                            'source_sha256':hashlib.sha256(content).hexdigest()}]))
    with patch('app.services.storage.StorageService.load_pdf',return_value=content):
        saved,_=await verify_stored_schedule_a_source(repo,filing,[])
    assert saved.schedule_a_broker_roster.mode=='REPLACE'
    row=next(r for r in saved.schedule_a_broker_rows if r.name=='ALPHA ADVISORY INC')
    assert (row.address_line_1,row.address_line_2,row.city,row.state,row.zip_code)==(
        '340 MADISON AVENUE','21ST FLOOR','NEW YORK','NY','10173')
    assert not any(v.validator=='broker_partial_address' and v.status=='ERROR' for v in row.validation_results)
