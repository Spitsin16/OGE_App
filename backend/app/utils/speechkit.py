import base64
import json
from urllib.parse import quote

import httpx

from backend.app.config import settings


def _headers() -> dict[str, str]:
    if not settings.yandex_api_key or not settings.yandex_folder_id:
        raise ValueError("Yandex AI settings are missing")
    return {
        "Authorization": f"Api-Key {settings.yandex_api_key.get_secret_value()}",
        "x-folder-id": settings.yandex_folder_id,
        "x-data-logging-enabled": "false",
    }


async def start_recognition(wav: bytes, audio_type: str = "WAV") -> str:
    body = {
        "content": base64.b64encode(wav).decode("ascii"),
        "recognitionModel": {
            "model": "general",
            "audioFormat": {"containerAudio": {"containerAudioType": audio_type}},
            "languageRestriction": {
                "restrictionType": "WHITELIST",
                "languageCode": ["en-US"],
            },
            "textNormalization": {"textNormalization": "TEXT_NORMALIZATION_DISABLED"},
        },
    }
    async with httpx.AsyncClient(timeout=40.0) as client:
        response = await client.post(
            "https://stt.api.cloud.yandex.net/stt/v3/recognizeFileAsync",
            headers=_headers(),
            json=body,
        )
        response.raise_for_status()
    operation = response.json()
    operation_id = operation.get("id")
    if not isinstance(operation_id, str) or not operation_id or len(operation_id) > 128:
        raise ValueError("SpeechKit returned an invalid operation")
    return operation_id


def _parse_events(body: str) -> list[dict]:
    try:
        value = json.loads(body)
        events = value if isinstance(value, list) else [value]
    except json.JSONDecodeError:
        events = [json.loads(line) for line in body.splitlines() if line.strip()]
    if not events or any(not isinstance(event, dict) for event in events):
        raise ValueError("SpeechKit returned an invalid result")
    return events


async def get_recognition(operation_id: str) -> tuple[str, str | None]:
    encoded = quote(operation_id, safe="")
    async with httpx.AsyncClient(timeout=40.0) as client:
        response = await client.get(
            f"https://operation.api.cloud.yandex.net/operations/{encoded}",
            headers=_headers(),
        )
        response.raise_for_status()
        operation = response.json()
        if not isinstance(operation, dict):
            raise TypeError("SpeechKit returned an invalid operation status")
        if operation.get("error"):
            return "failed", None
        done = operation.get("done", False)
        if not isinstance(done, bool):
            raise TypeError("SpeechKit returned an invalid operation status")
        if not done:
            return "pending", None
        response = await client.get(
            "https://stt.api.cloud.yandex.net/stt/v3/getRecognition",
            headers=_headers(),
            params={"operation_id": operation_id},
        )
        response.raise_for_status()
    segments = []
    for event in _parse_events(response.text):
        result = event.get("result", event)
        if not isinstance(result, dict):
            raise TypeError("SpeechKit returned an invalid recognition event")
        alternatives = result.get("final", {}).get("alternatives", [])
        if alternatives:
            value = alternatives[0].get("text")
            if not isinstance(value, str):
                raise ValueError("SpeechKit returned an invalid transcript")
            segments.append(value)
    return "completed", " ".join(segments)


async def poll_recognition(operation_id: str) -> tuple[str, str | None]:
    try:
        return await get_recognition(operation_id)
    except httpx.HTTPStatusError as error:
        if error.response.status_code in (404, 410):
            return "failed", None
        if error.response.status_code == 429:
            return "pending", None
        raise
