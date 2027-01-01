import asyncio
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.models.subscription import Subscription
from backend.app.models.user import User
from backend.app.service.audit_lifecycle import count_completed_positions
from backend.app.service.subscription import SubscriptionService
from backend.tests.test_audit_trial import prepare_audit

pytestmark = pytest.mark.anyio
JAN_31 = datetime(2026, 1, 31, 18, 30, tzinfo=UTC)


async def add_user(db, email="subscriber@example.com"):
    user = User(email=email, password_hash="test")
    db.add(user)
    await db.commit()
    return user.id


@pytest.mark.parametrize(
    ("age", "completed", "closed_after"),
    [
        (1, 1, 1),  # Early purchase.
        (4, 21, 4),  # Extension was due, so the payment closes it.
        (4, 22, 3),  # The audit ended before the purchase.
        (6, 0, 5),  # First visit after both deadlines.
    ],
)
async def test_payment_preserves_audit_progress_and_deadlines(
    client, db_session, age, completed, closed_after
):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=age), completed=completed
    )
    user_id = user["user"]["id"]
    now = audit.started_at + timedelta(days=age)
    service = SubscriptionService(db_session)
    period = await service.activate_month(user_id, "payment", now=now)
    assert period.starts_at == now
    await service.revoke(user_id, "payment", now=now + timedelta(hours=1))
    await db_session.refresh(audit)
    assert audit.status == "completed"
    assert audit.completed_at == audit.started_at + timedelta(days=closed_after)
    assert await count_completed_positions(db_session, audit.id) == completed


@pytest.mark.parametrize(
    ("year", "day", "february_day"),
    [(2026, 31, 28), (2028, 31, 29), (2028, 30, 29), (2028, 27, 27)],
)
async def test_prepaid_months_return_to_original_billing_day(
    db_session, year, day, february_day
):
    user_id = await add_user(db_session)
    service = SubscriptionService(db_session)
    start = JAN_31.replace(year=year, day=day)
    first = await service.activate_month(user_id, "first", now=start)
    second = await service.activate_month(user_id, "second", now=start)
    third = await service.activate_month(user_id, "third", now=second.ends_at)
    assert first.starts_at == start
    assert first.ends_at == second.starts_at == start.replace(month=2, day=february_day)
    assert second.ends_at == third.starts_at == start.replace(month=3)
    assert third.ends_at == start.replace(month=4, day=min(day, 30))
    assert third.anchor_day == day


async def test_new_purchase_after_a_gap_resets_anchor_in_utc(db_session):
    user_id = await add_user(db_session)
    service = SubscriptionService(db_session)
    await service.activate_month(user_id, "first", now=JAN_31)
    local_time = datetime(2027, 1, 1, 1, tzinfo=timezone(timedelta(hours=3)))
    period = await service.activate_month(user_id, "next", now=local_time)
    assert period.starts_at == datetime(2026, 12, 31, 22, tzinfo=UTC)
    assert period.ends_at == datetime(2027, 1, 31, 22, tzinfo=UTC)
    assert period.anchor_day == 31
    after_gap = period.ends_at + timedelta(days=2)
    last = await service.activate_month(user_id, "after-gap", now=after_gap)
    assert last.starts_at == after_gap
    assert last.ends_at == after_gap.replace(month=3)
    assert last.anchor_day == 2


async def test_revocation_is_final_for_one_payment_only(db_session):
    user_id = await add_user(db_session)
    service = SubscriptionService(db_session)
    first = await service.activate_month(user_id, "first", now=JAN_31)
    second = await service.activate_month(user_id, "second", now=JAN_31)
    original_dates = second.starts_at, second.ends_at
    revoked_at = JAN_31 + timedelta(days=1)
    await service.revoke(user_id, "first", now=revoked_at)
    await service.revoke(user_id, "first", now=revoked_at + timedelta(days=1))
    replay = await service.activate_month(user_id, "first", now=second.ends_at)
    assert replay.id == first.id and replay.revoked_at == revoked_at
    await db_session.refresh(second)
    assert second.revoked_at is None
    assert (second.starts_at, second.ends_at) == original_dates
    assert await db_session.scalar(select(func.count(Subscription.id))) == 2


async def test_cancelled_future_month_can_be_replaced_by_a_new_payment(db_session):
    user_id = await add_user(db_session)
    service = SubscriptionService(db_session)
    current = await service.activate_month(user_id, "current", now=JAN_31)
    cancelled = await service.activate_month(user_id, "cancelled", now=JAN_31)
    await service.revoke(user_id, "cancelled", now=JAN_31 + timedelta(days=1))
    replacement = await service.activate_month(
        user_id, "replacement", now=JAN_31 + timedelta(days=2)
    )
    assert replacement.id != cancelled.id
    assert replacement.starts_at == cancelled.starts_at == current.ends_at
    assert replacement.ends_at == cancelled.ends_at
    assert cancelled.revoked_at is not None
    assert await db_session.scalar(select(func.count(Subscription.id))) == 3


async def test_payment_cannot_be_revoked_by_another_user(db_session):
    owner = await add_user(db_session)
    other = await add_user(db_session, "other@example.com")
    service = SubscriptionService(db_session)
    first = await service.activate_month(owner, "first")
    with pytest.raises(LookupError):
        await service.revoke(other, "first")
    await db_session.refresh(first)
    assert first.revoked_at is None


async def test_concurrent_replays_and_new_payments_do_not_overlap(db_session):
    user_id = await add_user(db_session)
    sessions = async_sessionmaker(
        db_session.bind, expire_on_commit=False, autoflush=False
    )

    async def activate(payment):
        async with sessions() as db:
            return await SubscriptionService(db).activate_month(
                user_id, payment, now=JAN_31
            )

    first, duplicate, other = await asyncio.gather(
        activate("same"), activate("same"), activate("different")
    )
    assert first.id == duplicate.id != other.id
    periods = sorted([first, other], key=lambda period: period.starts_at)
    assert periods[0].starts_at == JAN_31
    assert periods[0].ends_at == periods[1].starts_at
    assert periods[1].ends_at == JAN_31.replace(month=3)
    assert await db_session.scalar(select(func.count(Subscription.id))) == 2


async def test_same_payment_cannot_be_claimed_concurrently_by_two_users(db_session):
    first = await add_user(db_session)
    second = await add_user(db_session, "other@example.com")
    sessions = async_sessionmaker(
        db_session.bind, expire_on_commit=False, autoflush=False
    )

    async def activate(user_id):
        async with sessions() as db:
            return await SubscriptionService(db).activate_month(user_id, "shared")

    outcomes = await asyncio.gather(
        activate(first), activate(second), return_exceptions=True
    )
    for user_id, outcome in zip([first, second], outcomes, strict=True):
        if isinstance(outcome, Subscription):
            assert outcome.user_id == user_id
        else:
            assert isinstance(outcome, ValueError)
    assert sum(isinstance(item, Subscription) for item in outcomes) == 1
    assert await db_session.scalar(select(func.count(Subscription.id))) == 1


async def test_failed_grant_rolls_back_period_and_audit(
    client, db_session, monkeypatch
):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=1), completed=1
    )

    async def fail_after_flush():
        await db_session.flush()
        raise RuntimeError("Simulated commit failure")

    monkeypatch.setattr(db_session, "commit", fail_after_flush)
    with pytest.raises(RuntimeError, match="Simulated commit failure"):
        await SubscriptionService(db_session).activate_month(
            user["user"]["id"], "broken"
        )
    await db_session.refresh(audit)
    assert audit.status == "in_progress" and audit.completed_at is None
    assert await db_session.scalar(select(func.count(Subscription.id))) == 0


@pytest.mark.parametrize("payment_id", ["", "  ", "x" * 256])
async def test_invalid_payments_are_rejected(db_session, payment_id):
    user_id = await add_user(db_session)
    with pytest.raises(ValueError, match="Invalid payment ID"):
        await SubscriptionService(db_session).activate_month(user_id, payment_id)
    assert await db_session.scalar(select(func.count(Subscription.id))) == 0


async def test_missing_user_or_timezone_cannot_grant_access(db_session):
    user_id = await add_user(db_session)
    service = SubscriptionService(db_session)
    with pytest.raises(LookupError):
        await service.activate_month(-1, "unknown")
    with pytest.raises(ValueError, match="timezone-aware"):
        await service.activate_month(user_id, "naive", now=JAN_31.replace(tzinfo=None))
    assert await db_session.scalar(select(func.count(Subscription.id))) == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"ends_at": JAN_31},
        {"anchor_day": 32},
        {"payment_id": " "},
        {"payment_id": "first", "starts_at": JAN_31 + timedelta(days=1)},
        {"starts_at": JAN_31},
    ],
)
async def test_database_guards_period_integrity(db_session, overrides):
    user_id = await add_user(db_session)
    await SubscriptionService(db_session).activate_month(user_id, "first", now=JAN_31)
    values = {
        "user_id": user_id,
        "payment_id": "other",
        "starts_at": JAN_31 + timedelta(days=1),
        "ends_at": JAN_31 + timedelta(days=31),
        "anchor_day": 1,
    }
    db_session.add(Subscription(**(values | overrides)))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()
    assert await db_session.scalar(select(func.count(Subscription.id))) == 1
