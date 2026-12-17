from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.service.audit import AuditService

router = APIRouter(prefix="/audit", tags=["audit"])

@router.post("/create_audit")
async def create_audit(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = AuditService(db)

    return await service.create_audit(current_user.id)

@router.get("/check_tasks")
async def get_tasks(db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user)):
    service = AuditService(db)

    return await service.get_current_audit(current_user.id)