import httpx

from backend.app.config import settings


async def ask_yandex(prompt: str, response_schema: dict | None = None) -> str:
    if not settings.yandex_api_key or not settings.yandex_folder_id:
        raise ValueError("Yandex AI settings are missing")

    url = "https://ai.api.cloud.yandex.net/v1/chat/completions"
    headers = {
        "Authorization": f"Api-Key {settings.yandex_api_key.get_secret_value()}",
        "OpenAI-Project": settings.yandex_folder_id,
        "x-data-logging-enabled": "false",
    }
    data = {
        "model": f"gpt://{settings.yandex_folder_id}/{settings.yandex_model}",
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 4096,
        "reasoning_effort": "none",
    }
    if response_schema is not None:
        data["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": "letter_check_result",
                "strict": True,
                "schema": response_schema,
            },
        }

    async with httpx.AsyncClient(timeout=60.0) as client:
        response = await client.post(url, headers=headers, json=data)
        response.raise_for_status()
    result = response.json()
    choice = result["choices"][0]
    if choice.get("finish_reason") != "stop":
        raise ValueError("Yandex returned an incomplete response")
    content = choice["message"]["content"]
    if not isinstance(content, str):
        raise ValueError("Yandex returned an invalid response")
    return content
