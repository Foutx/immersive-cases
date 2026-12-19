"""Выгрузка заполненных карточек в один HTML без доступа к редактору."""
import argparse
import base64
import json
from pathlib import Path
from urllib.parse import urlsplit

from . import cards
from .storage import open_catalog

UI = Path(__file__).parent / "ui"
FIELDS = ("title", "creator", "venue", "city", "country", "mechanic", "insight",
          "application_conditions")


def valid_link(url):
    try:
        parts = urlsplit(url)
        return bool(parts.scheme in ("https", "http") and parts.hostname)
    except ValueError:
        return False


def collect(db, accepted_only=False):
    selection = json.loads((UI / "selection.json").read_text(encoding="utf-8"))
    order = {title: i for i, title in enumerate(selection)}
    rows = []
    for (cid,) in db.execute("SELECT id FROM cases ORDER BY id DESC"):
        decision = cards.latest_decision(db, cid)
        if (decision or accepted_only) and (not decision or decision["decision"] != "accepted"):
            continue
        case, sources, videos = cards.read_card(db, cid)
        images = []
        for url, preview in db.execute(
            "SELECT url, preview FROM photos WHERE case_id=? ORDER BY id", (cid,)
        ):
            if preview:
                images.append("data:image/jpeg;base64," + base64.b64encode(preview).decode())
            elif valid_link(url):
                images.append(url)
        sources = [s["url"] for s in sources if valid_link(s["url"])]
        videos = [v["url"] for v in videos if valid_link(v["url"])]
        if cards.acceptance_gaps(case, sources, videos, images):
            continue
        item = {key: case[key] or "" for key in FIELDS}
        item.update(type=selection.get(case["title"], "Другие механики"),
                    images=images, sources=sources, videos=videos)
        rows.append(item)
    return sorted(rows, key=lambda row: order.get(row["title"], len(order)))


def counted(n, one, few, many):
    form = many if 11 <= n % 100 <= 14 else (
        one if n % 10 == 1 else few if 2 <= n % 10 <= 4 else many
    )
    return f"{n} {form}"


def render(rows):
    countries = {row["country"] for row in rows}
    stats = (counted(len(rows), "проект", "проекта", "проектов") + " · " +
             counted(len(countries), "страна", "страны", "стран"))
    template = (UI / "viewer.html").read_text(encoding="utf-8")
    data = json.dumps(rows, ensure_ascii=False).replace("<", "\\u003c")
    return template.replace("STATS_HERE", stats).replace("DATA_HERE", data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--accepted-only", action="store_true", help="Только принятые куратором")
    parser.add_argument("--output", type=Path, default=Path("Immersive_Cases.html"))
    args = parser.parse_args()
    if args.output.suffix.lower() != ".html":
        parser.error("Укажите файл с расширением .html")
    with open_catalog() as db:
        rows = collect(db, args.accepted_only)
    if not rows:
        parser.error("Нет готовых карточек для выгрузки")
    args.output.write_text(render(rows), encoding="utf-8")
    print(f"{args.output.resolve()} · {len(rows)}")
