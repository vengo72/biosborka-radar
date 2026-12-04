"""Командный интерфейс радара: list / run / check / weekly / prune.

  radar.py list [--spheres]                      — известные домены и их состояние
  radar.py run --base [--sphere ID …]             — базовые сферы по всем источникам
  radar.py run --query "текст" [--source ID …]   — запрос пользователя (без недельного окна)
  radar.py run --all [--source ID …]              — каждый источник со своим запросом по умолчанию
  radar.py run --source ID --from DIR            — разбор сырья, которое доставил браузер (сайты с антиботом)
  radar.py check [RUN_ID]                        — повторная проверка прогона без новых запросов
  radar.py weekly [--week 2026-W48]              — отчёт календарной недели со всеми исследованиями (Word)
  radar.py prune                                 — удалить данные старше срока хранения

Политика хранения: собирается только последняя неделя (--window, по умолчанию 7 дней;
для --query окно выключено). Суточные срезы и сырые ответы живут KEEP_DAYS дней и
удаляются при каждом прогоне. Записи с событием на текущей неделе копятся в
data/weekly/<год>-W<номер/>. Каждый прогон добавляет Word-отчёт недели со списками
исследований в reports/<год>-W<номер>/<время прогона>-исследования-недели.docx —
история отчётов сохраняется, прежние файлы не перезаписываются.

Общие ключи run: --limit N (по умолчанию 25), --no-details (не брать карточки),
--keep-days N (срок хранения, по умолчанию 7), --no-prune (не чистить данные),
--out DIR (каталог данных; иначе data/ репозитория или $RADAR_DATA_DIR).

Код выхода: 0 — если нет FAIL, 1 — если есть FAIL. Данными прогона с FAIL
пользоваться нельзя.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from .check import evaluate
from .profile import KEEP_DAYS, SPHERES, WINDOW_DAYS, get_sphere, sphere_ids
from .registry import SOURCES
from .runner import (BROWSER, RUNNABLE, SourceSpec, build_week_report, find_data_root, new_run_id,
                     previous_records, prune, run_source, snapshot_problems, supports_sphere,
                     week_key, write_report, write_week_docx)


@dataclass
class Job:
    """Один запрос к одному источнику."""

    spec: SourceSpec
    query: str
    sphere: str | None = None       # id базовой сферы
    text: str | None = None         # запрос пользователя
    baseline: bool = True           # сфера или запрос по умолчанию: обязаны давать данные
    details: bool = True
    from_dir: Path | None = None    # каталог сырых файлов, которые доставил браузер агента

    @property
    def scope(self) -> dict:
        scope = {"details": self.details}
        if self.from_dir:
            scope["from_dir"] = str(self.from_dir)
        if self.sphere:
            scope["sphere"] = self.sphere
            scope["terms"] = get_sphere(self.sphere)["terms"]
        if self.text:
            scope["text"] = self.text
        return scope


def _pick(args) -> list[SourceSpec]:
    if getattr(args, "source", None):
        unknown = [s for s in args.source if s not in SOURCES]
        if unknown:
            raise SystemExit(f"неизвестные источники: {', '.join(unknown)} (см. radar.py list)")
        return [SOURCES[s] for s in args.source]
    if getattr(args, "from_dir", None):
        return [spec for spec in SOURCES.values() if spec.access == BROWSER]  # разбираем доставленное
    return [spec for spec in SOURCES.values() if spec.access in RUNNABLE]


def plan_jobs(args, details: bool) -> list[Job]:
    """Что выполнять в прогоне: пары «источник × запрос»."""
    specs = _pick(args)
    jobs: list[Job] = []
    extra = {"details": details}
    if getattr(args, "from_dir", None):
        # сырьё уже доставлено браузером: запрос к сайту применён при доставке, разбирать — скрипту
        delivered = Path(args.from_dir)
        if not delivered.is_dir():
            raise SystemExit(f"--from: каталог не найден: {delivered}")
        sphere = args.sphere[0] if getattr(args, "sphere", None) else None  # сфера доставки, если указана
        if getattr(args, "base", False):
            # один вызов браузера доставил сырьё по базовым сферам: в каталоге доставки подпапка на сферу
            wanted = args.sphere or sphere_ids()
            unknown = [s for s in wanted if not get_sphere(s)]
            if unknown:
                raise SystemExit(f"неизвестные сферы: {', '.join(unknown)} (см. radar.py list --spheres)")
            return [Job(spec, item, item, from_dir=delivered / item, **extra)
                    for item in wanted for spec in specs]
        return [Job(spec, delivered.name, sphere, from_dir=delivered, **extra) for spec in specs]
    if args.query is not None:
        text = args.query.strip()
        if not text:
            raise SystemExit("--query: пустой запрос")
        for spec in specs:
            if not spec.user_query:
                continue
            # зеркала реестров не ищут по словам — запрос пользователя отбирают локально
            jobs.append(Job(spec, spec.default_query if spec.user_query_local else text, text=text,
                            baseline=False, **extra))
    elif args.base:
        spheres = args.sphere or sphere_ids()
        unknown = [s for s in spheres if not get_sphere(s)]
        if unknown:
            raise SystemExit(f"неизвестные сферы: {', '.join(unknown)} (см. radar.py list --spheres)")
        for sphere in spheres:
            for spec in specs:
                if spec.local_filter:
                    jobs.append(Job(spec, spec.default_query, sphere, **extra))
                elif spec.sphere_lang:
                    jobs.append(Job(spec, get_sphere(sphere)["terms"][spec.sphere_lang], sphere, **extra))
                elif supports_sphere(spec, sphere):
                    jobs.append(Job(spec, sphere, sphere, **extra))  # адаптер отбирает сам по scope["sphere"]
        # источники, не отбирающие ни по одной сфере, входят в базовый прогон один раз
        for spec in specs:
            if spec.default_query and not any(job.spec is spec for job in jobs):
                jobs.append(Job(spec, spec.default_query, **extra))
    else:
        for spec in specs:
            jobs.append(Job(spec, spec.default_query, **extra))
    return jobs


def window_for(args) -> int | None:
    """Недельное окно прогона: --window; иначе 7 дней везде, кроме запроса пользователя."""
    if getattr(args, "window", None) is not None:
        return args.window or None
    return None if args.query is not None and not getattr(args, "from_dir", None) else WINDOW_DAYS


def cmd_list(args) -> int:
    if args.spheres:
        print(f"{'id':<16} {'сфера':<30} термины")
        for s in SPHERES:
            terms = "; ".join(f"{lang}: {term}" for lang, term in s["terms"].items())
            print(f"{s['id']:<16} {s['ru']:<30} {terms}")
        return 0
    print(f"{'id':<16} {'страна':<6} {'тип':<11} {'доступ':<8} {'сферы':<5} {'запрос':<16} название")
    for spec in SOURCES.values():
        any_sphere = any(supports_sphere(spec, s) for s in sphere_ids())
        print(f"{spec.id:<16} {spec.country:<6} {spec.kind:<11} {spec.access:<8} "
              f"{'да' if any_sphere else '—':<5} {spec.default_query[:16]:<16} {spec.title}")
    print("\nСостояние и блокеры каждого домена — в notes реестра parsers/registry.py.")
    return 0


def _print_job(stats: dict) -> None:
    what = (f"выгрузка {stats['query'][:40]!r}, отбор по сфере" if stats.get("local_filter") and stats.get("sphere")
            else f"запрос: {stats['query'][:60]!r}")
    print(f"{stats['status']:<7} {stats['source']:<16} {stats['records']:>4} зап."
          + (f" из {stats['seen']}" if stats.get("seen") is not None else "")
          + (f"  [{stats['sphere']}]" if stats.get("sphere") else "")
          + f"  {what}")
    dropped = (stats.get("windowed") or 0) + (stats.get("undated") or 0)
    if dropped:
        print(f"    за пределами недели: {dropped} (в срез не попали)")
    for kind, key in (("ошибка", "errors"), ("замечание", "warnings")):
        for text in stats.get(key) or []:
            print(f"    {kind}: {text}")
    for note in stats.get("notes") or []:
        if "склад" not in note:  # повторное использование сырья — штатно, есть в отчёте прогона
            print(f"    заметка: {note}")


def finish_run(out_root: Path, run_id: str, keep_days: int, do_prune: bool) -> None:
    """Отчёты текущей недели (рабочий Markdown и Word в истории) и уборка старых данных."""
    titles = {s.id: s.title for s in SOURCES.values()}
    names = {s["id"]: s["ru"] for s in SPHERES}
    md, _, count = build_week_report(out_root, week_key(), titles, names)
    docx = write_week_docx(out_root, week_key(), run_id, titles, names)
    print(f"Отчёт недели {week_key()}: {count} записей. Word (история отчётов): {docx}")
    if do_prune:
        removed = prune(out_root, keep_days)
        print(f"Уборка (хранение {keep_days} дн.): срезов {removed['snapshots']}, отчётов прогонов "
              f"{removed['runs']}, файлов сырья {removed['raw']}, прочего {removed['other']}; "
              f"освобождено {removed['freed'] / 1048576:.1f} МБ")


def cmd_run(args, out_root: Path) -> int:
    jobs = plan_jobs(args, details=not args.no_details)
    run_id = new_run_id()
    window = window_for(args)
    results = []
    for job in jobs:
        previous = previous_records(out_root, job.spec.id, job.query, job.sphere, before_run=run_id)
        stats = run_source(job.spec, job.query, job.sphere, job.scope, out_root, args.limit,
                           window_days=window, run_id=run_id)
        evaluate(job.spec, stats, out_root, baseline=job.baseline and job.spec.access != "blocked",
                 previous=previous)
        results.append(stats)
        _print_job(stats.as_dict())
        if stats.week_added:
            print(f"    в отчёт недели добавлено: {stats.week_added}")
        # сырьё доставки скопировано на склад — каталог браузера больше не нужен
        if job.from_dir and stats.records and not stats.errors:
            shutil.rmtree(job.from_dir, ignore_errors=True)
    summary = {status: sum(1 for s in results if s.status == status)
               for status in ("OK", "WARN", "FAIL", "BLOCKED")}
    report = {
        "run_id": run_id, "mode": args.mode, "limit": args.limit, "window_days": window, "summary": summary,
        "jobs": [stats.as_dict() for stats in results],
    }
    path = write_report(out_root, run_id, report)
    print(f"\nИтог: OK {summary['OK']}, WARN {summary['WARN']}, FAIL {summary['FAIL']}, "
          f"BLOCKED {summary['BLOCKED']}. Окно: {'выключено' if window is None else str(window) + ' дн.'}. "
          f"Отчёт: {path}")
    finish_run(out_root, run_id, args.keep_days, not args.no_prune)
    return 1 if summary["FAIL"] else 0


def cmd_check(args, out_root: Path) -> int:
    """Повторно читает отчёт прогона и его срезы, не обращаясь к источникам."""
    runs = out_root / "runs"
    report_file = runs / args.run_id / "report.json" if args.run_id else None
    if report_file is None:
        candidates = sorted(runs.glob("*/report.json")) if runs.exists() else []
        if not candidates:
            print("отчётов прогонов нет")
            return 1
        report_file = candidates[-1]
    report = json.loads(report_file.read_text(encoding="utf-8"))
    print(f"Прогон {report['run_id']}, режим {report.get('mode')}")

    broken = 0
    for stats in report.get("jobs", []):
        _print_job(stats)
        if not stats.get("records"):
            print("    срез: записей нет — пустой результат")
            continue
        count, problems = snapshot_problems(out_root, stats.get("snapshot"))
        for problem in problems[:20]:
            print(f"    срез: {problem}")
        print(f"    срез: {count} записей, нарушений {len(problems)}")
        broken += len(problems)
    failed = report.get("summary", {}).get("FAIL", 0)
    print(f"\nПроверка срезов: нарушений {broken}; прогонов с FAIL: {failed}.")
    return 0 if not broken and not failed else 1


def cmd_weekly(args, out_root: Path) -> int:
    week = args.week or week_key()
    titles, names = {s.id: s.title for s in SOURCES.values()}, {s["id"]: s["ru"] for s in SPHERES}
    md, js, count = build_week_report(out_root, week, titles, names)
    docx = write_week_docx(out_root, week, new_run_id(), titles, names)
    print(f"Неделя {week}: {count} записей. Word: {docx} (рабочий Markdown: {md})")
    return 0


def cmd_prune(args, out_root: Path) -> int:
    removed = prune(out_root, args.keep_days)
    print(f"Удалено срезов {removed['snapshots']}, отчётов прогонов {removed['runs']}, "
          f"файлов сырья {removed['raw']}, прочего {removed['other']}; "
          f"освобождено {removed['freed'] / 1048576:.1f} МБ")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="radar.py", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    p_list = sub.add_parser("list", help="известные домены и сферы")
    p_list.add_argument("--spheres", action="store_true", help="базовые сферы и термины")
    p_run = sub.add_parser("run", help="прогон источников")
    mode = p_run.add_mutually_exclusive_group()
    mode.add_argument("--base", action="store_true", help="базовые сферы")
    mode.add_argument("--query", help="запрос пользователя")
    mode.add_argument("--all", action="store_true", help="запросы по умолчанию всех источников")
    p_run.add_argument("--source", action="append", help="id источника (можно повторять)")
    p_run.add_argument("--sphere", action="append", help="id сферы для --base или для --from (можно повторять)")
    p_run.add_argument("--limit", type=int, default=25, help="максимум записей на запрос (по умолчанию 25)")
    p_run.add_argument("--no-details", action="store_true", help="не брать карточки записей")
    p_run.add_argument("--window", type=int, default=None, metavar="N",
                       help=f"недельное окно в днях (по умолчанию {WINDOW_DAYS}; 0 — без ограничения)")
    p_run.add_argument("--keep-days", type=int, default=KEEP_DAYS, metavar="N",
                       help=f"срок хранения срезов и сырья в днях (по умолчанию {KEEP_DAYS})")
    p_run.add_argument("--no-prune", action="store_true", help="не удалять данные старше срока хранения")
    p_run.add_argument("--from", dest="from_dir", metavar="DIR",
                       help="каталог сырых файлов, доставленных браузером (для сайтов с антиботом)")
    p_run.add_argument("--out", help="каталог данных")
    p_check = sub.add_parser("check", help="повторная проверка прогона")
    p_check.add_argument("run_id", nargs="?", help="id прогона; без него — последний")
    p_check.add_argument("--out", help="каталог данных")
    p_week = sub.add_parser("weekly", help="отчёт календарной недели со всеми исследованиями")
    p_week.add_argument("--week", help="неделя в виде 2026-W48; без него — текущая")
    p_week.add_argument("--out", help="каталог данных")
    p_prune = sub.add_parser("prune", help="удалить данные старше срока хранения")
    p_prune.add_argument("--keep-days", type=int, default=KEEP_DAYS, metavar="N",
                         help=f"срок хранения в днях (по умолчанию {KEEP_DAYS})")
    p_prune.add_argument("--out", help="каталог данных")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "list":
        return cmd_list(args)
    out_root = Path(args.out) if args.out else find_data_root()
    if args.command == "weekly":
        return cmd_weekly(args, out_root)
    if args.command == "prune":
        return cmd_prune(args, out_root)
    if args.command == "run":
        if not (args.base or args.query is not None or args.all or args.source or args.from_dir):
            raise SystemExit("задайте --base, --query, --all, --source или --from")  # случайный полный прогон
        args.mode = ("delivered" if args.from_dir else "query" if args.query is not None
                     else "base" if args.base else "all")
        return cmd_run(args, out_root)
    return cmd_check(args, out_root)


if __name__ == "__main__":
    sys.exit(main())
