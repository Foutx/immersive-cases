"""Интерфейс исследовательского каталога."""

import argparse
import sqlite3
from urllib.parse import urlsplit

from . import auto, cards, discovery, enrich, llm, players, video_search, web
from .storage import DEFAULT_DATABASE, open_catalog


def text(value):
    value = value.strip()
    if not value:
        raise argparse.ArgumentTypeError("Введите непустой текст.")
    return value


def link(value):
    value = text(value)
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname or any(c.isspace() for c in value):
        raise argparse.ArgumentTypeError("Укажите ссылку http:// или https://.")
    return value


def nonnegative_integer(value):
    number = int(value)
    if not 0 <= number <= 2**63 - 1:
        raise argparse.ArgumentTypeError("Укажите неотрицательное целое число в диапазоне SQLite.")
    return number


def parser_for_catalog():
    parser = argparse.ArgumentParser(prog="catalog", description="Каталог иммерсивных кейсов")
    parser.add_argument("--db", default=DEFAULT_DATABASE, help="Путь к базе SQLite")
    commands = parser.add_subparsers(dest="command", required=True)
    discover = commands.add_parser("discover", help="Найти проекты и ролики по описанию действия")
    discover.add_argument("topic", type=text)
    discover.add_argument("--english", type=text, help="Готовый перевод для международного поиска")
    discover.add_argument("--limit", type=int, default=5, help="Максимум поисковых запросов (1–12)")
    auto_cmd = commands.add_parser("auto", help="Найти проекты и сразу создать карточки с черновиком от ИИ")
    auto_cmd.add_argument("topic", type=text)
    auto_cmd.add_argument("--english", type=text, help="Готовый перевод темы")
    auto_cmd.add_argument("--limit", type=int, default=5, help="Максимум поисковых запросов (1–12)")
    auto_cmd.add_argument("--top", type=int, default=1, help="Сколько лучших проектов превратить в карточки (1–5)")
    auto_cmd.add_argument("--min-relevance", type=float, default=6.0, help="Порог совпадения по оценке ИИ, 0–10")
    auto_cmd.add_argument("--model", type=text, help="Модель Ai Tunnel")
    serve = commands.add_parser("serve", help="Открыть сайт каталога в браузере")
    serve.add_argument("--port", type=int, default=8765, help="Порт (по умолчанию 8765)")
    serve.add_argument("--no-open", action="store_true", help="Не открывать браузер автоматически")
    results = commands.add_parser("results", help="Открыть поисковый запуск")
    results.add_argument("run", type=nonnegative_integer)
    attach = commands.add_parser("attach", help="Перенести выбранные находки в карточку")
    target = attach.add_mutually_exclusive_group(required=True)
    target.add_argument("--id", type=nonnegative_integer, help="Существующая карточка")
    target.add_argument("--title", type=text, help="Название нового кейса")
    for option in ("--source", "--video"):
        attach.add_argument(option, type=nonnegative_integer, nargs="+", default=[], help="ID находок")
    enrich_cmd = commands.add_parser("enrich", help="Черновик карточки от ИИ по ссылкам на источники")
    enrich_cmd.add_argument("--model", type=text, help="Модель Ai Tunnel (по умолчанию из AITUNNEL_MODEL)")
    enrich_cmd.add_argument("--overwrite", action="store_true", help="Перезаписать уже заполненные поля")
    enrich_cmd.add_argument("--text-file", type=text, help="Файл с текстом страницы, если сайт не открывается")
    find_video = commands.add_parser("find-video", help="Найти встроенные ролики на страницах источников карточки")
    find_video.add_argument("--no-search", action="store_true", help="Только плееры на страницах, без целевого поиска")
    find_video.add_argument("--model", type=text, help="Модель Ai Tunnel")
    remove = commands.add_parser("remove-video", help="Убрать ошибочное видео из карточки")
    delete = commands.add_parser("delete", help="Удалить карточку со всеми материалами")
    delete.add_argument("--yes", action="store_true", help="Подтвердить удаление")
    create = commands.add_parser("create", help="Создать кандидата")
    create.add_argument("--title", required=True, type=text, help="Название кейса")
    create.add_argument("--lead", required=True, type=text, help="Исходная зацепка")

    update = commands.add_parser("update", help="Дополнить или исправить карточку")
    for field, label in cards.FIELDS.items():
        update.add_argument("--" + field.replace("_", "-"), type=text, help=label)
    source = commands.add_parser("add-source", help="Сохранить подтверждающий источник")
    source.add_argument("--evidence", type=text, help="Что подтверждает источник")
    video = commands.add_parser("add-video", help="Сохранить ролик или уточнить таймкод")
    video.add_argument("--start", type=nonnegative_integer, help="Начало эпизода в секундах")
    video.add_argument("--end", type=nonnegative_integer, help="Конец эпизода в секундах")
    attempt = commands.add_parser("log-search", help="Записать попытку поиска")
    attempt.add_argument("--lead", type=text, required=True, help="Поисковая зацепка")
    attempt.add_argument("--method", type=text, required=True, help="Как искали")
    result = attempt.add_mutually_exclusive_group(required=True)
    result.add_argument("--video", type=link, help="Найденная ссылка")
    result.add_argument("--no-result", action="store_true", help="Ничего не найдено")
    for command in (video, attempt):
        command.add_argument("--match-evidence", type=text, help="Подтвердить просмотр и указать признаки совпадения")
    for command in (source, video, remove):
        command.add_argument("url", type=link, help="Ссылка на материал")
    show = commands.add_parser("show", help="Открыть карточку и материалы")
    accept = commands.add_parser("accept", help="Принять заполненный кейс в подборку")
    accept.add_argument("--reason", required=True, type=text, help="Обоснование куратора")
    commands.add_parser("count", help="Показать число принятых кейсов")
    for command in (show, update, source, video, attempt, accept, enrich_cmd, find_video, remove, delete):
        command.add_argument("--id", type=nonnegative_integer, required=True, help="ID карточки")
    return parser


def format_card(case, sources, videos, attempts=(), decision=None):
    lines = [f"Кейс №{case['id']}"]
    if decision:
        status = "Принят" if decision["decision"] == "accepted" else "На доработке"
        lines.append(f"{status} — {decision['rationale']} ({decision['decided_at']} UTC)")
    else:
        lines.append("Кандидат")
    for field, label in cards.FIELDS.items():
        if case[field]:
            lines.append(f"{label}: {case[field]}")
    lines.append(f"Источники ({len(sources)})")
    for row in sources:
        lines.append(f"  {row['url']}" + (f" — {row['evidence']}" if row["evidence"] else ""))
    lines.append(f"Видео ({len(videos)})")
    for row in videos:
        episode = ""
        if row["start_seconds"] is not None:
            episode = f" с {row['start_seconds']} с"
            if row["end_seconds"] is not None:
                episode += f" до {row['end_seconds']} с"
        lines.append(f"  {row['url']}{episode}")
        if row["match_evidence"]:
            lines.append(f"    Проверено {row['checked_at']} UTC — {row['match_evidence']}")
    lines.append(f"Попытки поиска ({len(attempts)})")
    for attempt in attempts:
        result = attempt["result_note"] or ("Ролик найден" if attempt["outcome"] == "found" else "Без результата")
        lines.append(f"  {attempt['attempted_at']} UTC — {attempt['method']} — {attempt['lead']} — {result}")
    return "\n".join(lines)


def main():
    parser = parser_for_catalog()
    args = parser.parse_args()
    if args.command == "serve":
        return web.serve(args.db, args.port, not args.no_open)
    try:
        with open_catalog(args.db) as db:
            if args.command == "discover":
                run = discovery.discover(db, args.topic, args.english, args.limit)
                message = discovery.report(db, run)
            elif args.command == "auto":
                if not 1 <= args.top <= 5:
                    raise ValueError("--top должен быть от 1 до 5.")
                message = auto.summary(auto.run_auto(db, args.topic, args.english, args.limit, args.top,
                                                     args.min_relevance, args.model))
            elif args.command == "results":
                message = discovery.report(db, args.run)
            elif args.command == "attach":
                case_id = discovery.attach(db, args.source, args.video, args.id, args.title)
                message = f"Материалы сохранены в карточке №{case_id}."
            elif args.command == "create":
                case_id = cards.create_case(db, args.title, args.lead)
                message = f"Создана карточка №{case_id}."
            elif args.command == "show":
                message = format_card(
                    *cards.read_card(db, args.id), cards.search_history(db, args.id),
                    cards.latest_decision(db, args.id),
                )
                for origin in discovery.origins(db, args.id):
                    message += f"\nПоиск №{origin['run']} — {origin['query']} — {origin['url']}"
            elif args.command == "enrich":
                manual = open(args.text_file, encoding="utf-8").read() if args.text_file else None
                result = enrich.enrich(db, args.id, overwrite=args.overwrite, model=args.model, manual_text=manual)
                message = enrich.summary(result, args.id)
            elif args.command == "find-video":
                found = video_search.run(db, args.id, model=args.model, use_search=not args.no_search)
                message = video_search.summary(found, args.id)
            elif args.command == "delete":
                if not args.yes:
                    raise ValueError("Удаление необратимо. Добавьте --yes, чтобы подтвердить.")
                cards.delete_case(db, args.id)
                message = f"Карточка №{args.id} удалена."
            elif args.command == "remove-video":
                cards.remove_video(db, args.id, args.url)
                message = f"Видео убрано из карточки №{args.id}."
            elif args.command == "accept":
                accepted = cards.accept_case(db, args.id, args.reason)
                message = f"Кейс №{args.id} принят." if accepted else f"Кейс №{args.id} уже принят."
            elif args.command == "count":
                message = f"Принято кейсов: {cards.accepted_count(db)}"
            else:
                if args.command == "update":
                    changes = {k: vars(args)[k] for k in cards.FIELDS if vars(args)[k] is not None}
                    cards.update_case(db, args.id, changes)
                elif args.command == "add-source":
                    cards.save_source(db, args.id, args.url, args.evidence)
                elif args.command == "add-video":
                    cards.save_video(db, args.id, args.url, args.start, args.end, args.match_evidence)
                elif args.command == "log-search":
                    cards.record_attempt(db, args.id, args.lead, args.method, args.video, args.match_evidence)
                message = f"Карточка №{args.id} сохранена."
    except (ValueError, llm.LlmError, sqlite3.Error, OSError) as error:
        parser.exit(1, f"Ошибка: {error}\n")
    print(message)


if __name__ == "__main__":
    main()
