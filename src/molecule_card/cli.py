"""Командная строка: python -m src.molecule_card.cli card <досье.json>... [--out КАТАЛОГ]."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .card import NOT_STATED, build_card, write_xlsx


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="molecule_card", description="Карточка препарата и ранжирование исследований молекулы")
    commands = parser.add_subparsers(dest="command", required=True)
    card = commands.add_parser("card", help="собрать карточку препарата в xlsx по досье молекулы")
    card.add_argument("dossiers", nargs="+", type=Path, help="досье молекул в JSON")
    card.add_argument("--out", type=Path, default=Path("reports/cards"), help="каталог для карточек")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)
    failed = False
    for path in args.dossiers:
        try:
            result = build_card(json.loads(path.read_text(encoding="utf-8")))
            out = args.out / (path.stem + ".xlsx")
            write_xlsx(result, out)
        except (ValueError, KeyError, OSError) as error:
            print("{}: ошибка — {}".format(path.name, error), file=sys.stderr)
            failed = True
            continue
        lead = result["studies"][0]["id"] if result["studies"] else NOT_STATED
        print("{}: старт продаж {}; опорное исследование {}; рекомендация — {}; {}".format(
            path.stem, result["launch"] or NOT_STATED, lead, result["verdict"]["text"], out))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
