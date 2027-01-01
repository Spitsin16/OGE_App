import json

import httpx
import pytest
from pydantic import SecretStr

from backend.app.utils import speechkit

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def speechkit_settings(monkeypatch):
    monkeypatch.setattr(speechkit.settings, "yandex_api_key", SecretStr("mock-api-key"))
    monkeypatch.setattr(speechkit.settings, "yandex_folder_id", "mock-folder")


async def test_speechkit_request_and_multiline_recognition(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path))
        assert request.headers["authorization"].startswith("Api-Key ")
        if request.url.path.endswith("recognizeFileAsync"):
            body = json.loads(request.content)
            assert body["content"] == "YWJj"
            assert (
                body["recognitionModel"]["audioFormat"]["containerAudio"][
                    "containerAudioType"
                ]
                == "WAV"
            )
            return httpx.Response(200, json={"id": "op-123"})
        if request.url.path.endswith("/operations/op-123"):
            return httpx.Response(200, json={"done": True})
        if request.url.path.endswith("getRecognition"):
            assert request.url.params["operation_id"] == "op-123"
            return httpx.Response(
                200,
                text='{"result":{"final":{"alternatives":[{"text":"hello"}]}}}\n{"result":{"final":{"alternatives":[{"text":"world"}]}}}\n',
            )
        raise AssertionError(request.url.path)

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        speechkit.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    assert await speechkit.start_recognition(b"abc") == "op-123"
    assert await speechkit.get_recognition("op-123") == ("completed", "hello world")
    assert len(seen) == 3


async def test_speechkit_waiting_operation(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"done": False})

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        speechkit.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    assert await speechkit.get_recognition("op-wait") == ("pending", None)


async def test_speechkit_failed_operation_is_not_treated_as_pending(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"done": False, "error": {"code": 13}})

    transport = httpx.MockTransport(handler)
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        speechkit.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(transport=transport, **kwargs),
    )
    assert await speechkit.get_recognition("op-failed") == ("failed", None)
