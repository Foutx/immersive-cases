"""Публичный веб-поиск Exa и перевод темы для международной выдачи."""

import html
import json
import os
import re
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


class SearchError(ValueError):
    """Ошибка провайдера, которую можно сохранить вместе с запросом."""


@dataclass(frozen=True)
class Hit:
    url: str
    title: str
    snippet: str


def fetch(request):
    try:
        with urlopen(request, timeout=30) as response:
            raw = response.read(4_000_001)
    except HTTPError as error:
        label = {401: "Ошибка авторизации", 403: "Отказ в доступе", 429: "Лимит запросов"}
        raise SearchError(f"{label.get(error.code, 'Ошибка сервиса')} (HTTP {error.code})") from error
    except (OSError, URLError) as error:
        raise SearchError(f"Сетевая ошибка: {error}") from error
    if len(raw) > 4_000_000:
        raise SearchError("Ответ поискового сервиса слишком большой.")
    return raw.decode("utf-8", errors="replace")


def translate(topic):
    if not re.search("[А-Яа-яЁё]", topic):
        return topic
    if len(topic.encode("utf-8")) > 500:
        raise SearchError("Для длинной темы передайте перевод через --english.")
    query = urlencode({"q": topic, "langpair": "ru|en"})
    payload = json.loads(fetch("https://api.mymemory.translated.net/get?" + query))
    translated = payload.get("responseData", {}).get("translatedText")
    if str(payload.get("responseStatus")) != "200" or not translated:
        raise SearchError("Перевод недоступен. Можно передать --english.")
    return html.unescape(translated).strip()


def parse_results(raw):
    if raw.lstrip().startswith("{"):
        messages = [raw]
    else:
        messages = [line[5:].strip() for line in raw.splitlines() if line.startswith("data:")]
    for message in messages:
        payload = json.loads(message)
        if payload.get("id") != 1:
            continue
        if "error" in payload:
            raise SearchError(str(payload["error"].get("message", "Ошибка MCP"))[:300])
        result = payload.get("result", {})
        blocks = [part["text"] for part in result.get("content", []) if part.get("type") == "text"]
        body = "\n".join(blocks).strip()
        if result.get("isError"):
            raise SearchError(body[:300] or "Поисковый сервис вернул ошибку.")
        hits = []
        for match in re.finditer(r"(?ms)^Title: ([^\n]+)\nURL: (https?://[^\s]+)\n(.*?)(?=^Title: |\Z)", body):
            title, url, detail = match.groups()
            if urlsplit(url).hostname:
                snippet = detail.partition("Highlights:\n")[2] or detail
                hits.append(Hit(url, title.strip(), " ".join(snippet.split())[:650]))
        if hits or not body or re.match(r"(?i)^no (search )?results\b", body):
            return hits
        raise SearchError("Нераспознанный формат выдачи: " + body[:140])
    raise SearchError("Отсутствует ответ MCP на запрос.")


LIMIT_HINT = ("Лимит бесплатного поиска Exa исчерпан. Создайте бесплатный ключ на https://dashboard.exa.ai/api-keys "
              "и добавьте в файл .env строку EXA_API_KEY=ваш_ключ. Либо подождите и повторите позже.")


def is_rate_limit(error):
    return "rate limit" in str(error).lower()


def search(query, purpose):
    from .llm import load_env
    load_env()
    objective = ("Find official artist, venue and exhibition pages describing this physical visitor experience."
                 if purpose == "project" else
                 "Find direct watchable visitor videos of this experience on YouTube, Vimeo or social platforms.")
    payload = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "name": "web_search_exa", "arguments": {"query": query, "objective": objective, "numResults": 5}}}
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "User-Agent": "ImmersiveCaseCatalog/0.1"}
    if os.environ.get("EXA_API_KEY"):
        headers["x-api-key"] = os.environ["EXA_API_KEY"]
    request = Request("https://mcp.exa.ai/mcp?tools=web_search_exa",
                      data=json.dumps(payload).encode(), headers=headers)
    try:
        return parse_results(fetch(request))
    except SearchError as error:
        if is_rate_limit(error):
            raise SearchError(LIMIT_HINT) from error
        raise
