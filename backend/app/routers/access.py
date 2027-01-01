from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.database import get_db
from backend.app.dependencies import get_current_user
from backend.app.models.user import User
from backend.app.schemas.access import AccessResponse
from backend.app.service.access import AccessService

router = APIRouter(prefix="/access", tags=["Access"])


@router.get("/me", response_model=AccessResponse)
async def get_my_access(
    db: Annotated[AsyncSession, Depends(get_db)],
    current_user: Annotated[User, Depends(get_current_user)],
):
    return await AccessService(db).get_access(current_user.id)
