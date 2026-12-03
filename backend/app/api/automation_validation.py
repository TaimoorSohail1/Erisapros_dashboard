from fastapi import APIRouter, Depends, HTTPException

from app.auth import require_field_rule_admin
from app.models import AutomationValidationCreateRequest
from app.repositories import get_repository
from app.services.automation_validation import AutomationValidationService

router = APIRouter(prefix="/automation-validation-runs", tags=["automation validation"],
                   dependencies=[Depends(require_field_rule_admin)])


@router.post("")
async def create_run(payload: AutomationValidationCreateRequest, claims: dict = Depends(require_field_rule_admin)):
    try:
        return await AutomationValidationService().create_run(payload.run_id, payload.filing_ids,
            created_by=str(claims.get("sub") or claims.get("email") or "admin"))
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/{run_id}")
async def get_run(run_id: str):
    run = await get_repository().get_validation_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Validation run not found.")
    return run


@router.post("/{run_id}/filings/{filing_id}/evaluate")
async def evaluate_filing(run_id: str, filing_id: str):
    try:
        return await AutomationValidationService().evaluate(run_id, filing_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
