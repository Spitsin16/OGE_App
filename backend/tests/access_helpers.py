from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.subscription import Subscription
from backend.app.service.subscription import SubscriptionService


async def grant_premium(db_session: AsyncSession, user_id: int) -> Subscription:
    return await SubscriptionService(db_session).activate_month(
        user_id, f"test-{uuid4()}"
    )
