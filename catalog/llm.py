"""Адаптер LLM через Ai Tunnel (OpenAI-совместимый шлюз, chat/completions).

Настройка через окружение или файл .env в корне проекта:
  AITUNNEL_API_KEY   — ключ (обязателен)
  AITUNNEL_MODEL     — модель, по умолчанию gpt-4o
  AITUNNEL_BASE_URL  — по умолчанию https://api.aitunnel.ru/v1
"""

import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_BASE_URL = "https://api.aitunnel.ru/v1"
DEFAULT_MODEL = "gpt-4o"
ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class LlmError(ValueError):
    """Ошибка модели или шлюза, понятная исследователю."""


def load_env(path=None):
    """Дополнить окружение значениями из .env. Уже заданные переменные не перезаписываются."""
    try:
        lines = Path(path or ENV_FILE).read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def parse_json_reply(text):
    """Достать JSON-объект из ответа модели, в том числе из блока ```json."""
    text = text.strip()
    fenced = re.match(r"(?s)^```(?:json)?\s*(.*?)\s*```$", text)
    if fenced:
        text = fenced.group(1)
    try:
        value = json.loads(text)
    except json.JSONDecodeError as error:
        raise LlmError("Модель вернула не JSON: " + text[:140]) from error
    if not isinstance(value, dict):
        raise LlmError("Модель вернула JSON не в виде объекта.")
    return value


def ask_json(messages, model=None):
    """Отправить сообщения модели и вернуть ответ как словарь."""
    load_env()
    key = os.environ.get("AITUNNEL_API_KEY")
    if not key:
        raise LlmError("Не задан AITUNNEL_API_KEY: укажите ключ в окружении или в файле .env.")
    base = os.environ.get("AITUNNEL_BASE_URL", DEFAULT_BASE_URL).rstrip("/")
    payload = {"model": model or os.environ.get("AITUNNEL_MODEL", DEFAULT_MODEL),
               "messages": messages, "temperature": 0.2,
               "response_format": {"type": "json_object"}}
    request = Request(base + "/chat/completions", data=json.dumps(payload).encode(),
                      headers={"Content-Type": "application/json", "Authorization": "Bearer " + key,
                               "User-Agent": "ImmersiveCaseCatalog/0.1"})
    try:
        with urlopen(request, timeout=120) as response:
            body = json.loads(response.read(4_000_001).decode("utf-8", errors="replace"))
    except HTTPError as error:
        label = {401: "Ошибка авторизации", 402: "Не хватает средств на балансе", 403: "Отказ в доступе",
                 404: "Модель или адрес не найдены", 429: "Лимит запросов"}
        raise LlmError(f"{label.get(error.code, 'Ошибка сервиса')} (HTTP {error.code})") from error
    except (OSError, URLError, json.JSONDecodeError) as error:
        raise LlmError(f"Сетевая ошибка или неверный ответ шлюза: {error}") from error
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as error:
        raise LlmError("Неожиданный формат ответа шлюза: " + str(body)[:140]) from error
    return parse_json_reply(content or "")
