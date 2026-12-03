import asyncio
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import app.repositories as repositories
from app.auth import require_field_rule_admin
from app.main import app
from app.models import Filing


def test_validation_routes_require_administrator_and_keep_scope_frozen():
    previous = repositories._repository
    repo = repositories.MemoryRepository()
    repositories._repository = repo
    filing = asyncio.run(repo.create_filing(Filing(file_name='test.pdf', content_type='application/pdf',
        file_size=1, s3_key='immutable-source')))
    client = TestClient(app)
    try:
        async def denied():
            raise HTTPException(status_code=403, detail='Administrator access is required.')

        app.dependency_overrides[require_field_rule_admin] = denied
        payload = {'run_id': 'selected-50', 'filing_ids': [filing.id]}
        for method, path, body in [('post', '/api/automation-validation-runs', payload),
                                   ('get', '/api/automation-validation-runs/selected-50', None),
                                   ('post', f'/api/automation-validation-runs/selected-50/filings/{filing.id}/evaluate', None)]:
            assert client.request(method, path, json=body).status_code == 403
        assert not repo.automation_validation_runs

        app.dependency_overrides[require_field_rule_admin] = lambda: {'sub': 'authorized-admin'}
        created = client.post('/api/automation-validation-runs', json=payload)
        assert created.status_code == 200
        assert created.json()['created_by'] == 'authorized-admin'
        assert created.json()['suppress_writes'] is True
        assert client.get('/automation-validation-runs/selected-50').json()['filing_ids'] == [filing.id]
        assert client.post('/api/automation-validation-runs', json={**payload, 'filing_ids': ['different']}).status_code == 409
        assert client.post('/api/automation-validation-runs', json={**payload, 'run_id': 'unsafe.path'}).status_code == 422
        with patch('app.api.automation_validation.AutomationValidationService') as service:
            service.return_value.evaluate = AsyncMock(side_effect=ValueError('Source package changed.'))
            response = client.post(f'/api/automation-validation-runs/selected-50/filings/{filing.id}/evaluate')
            assert response.status_code == 409
        assert asyncio.run(repo.validation_hold_for_filing(filing.id)) == 'selected-50'
    finally:
        app.dependency_overrides.pop(require_field_rule_admin, None)
        repositories._repository = previous
