import jwt
import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.anyio


async def test_logout_revokes_refresh_but_access_token_remains_valid_until_expiry(
    client: AsyncClient,
) -> None:
    registration = await client.post(
        "/auth/register",
        json={"email": "logout-coverage@example.com", "password": "strong-password"},
    )
    assert registration.status_code == 201
    tokens = registration.json()
    logout = await client.post("/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    refresh = await client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    me = await client.get("/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    assert logout.status_code == 204
    assert refresh.status_code == 401
    assert me.status_code == 200


async def test_me_rejects_access_token_with_forged_signature(client: AsyncClient) -> None:
    token = jwt.encode({"sub": "1", "type": "access"}, "attacker-controlled-key-that-is-long-enough", algorithm="HS256")
    response = await client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 401


async def test_me_rejects_refresh_token_as_access_token(client: AsyncClient) -> None:
    registration = await client.post(
        "/auth/register",
        json={"email": "token-coverage@example.com", "password": "strong-password"},
    )
    assert registration.status_code == 201
    refresh = registration.json()["refresh_token"]
    response = await client.get("/auth/me", headers={"Authorization": f"Bearer {refresh}"})
    assert response.status_code == 401
