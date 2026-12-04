"""Оценка результата прогона: OK / WARN / FAIL и причины.

Статусы:
  OK       — записи собраны, замечаний нет.
  WARN     — записи собраны, но срез обрезан, часть записей отброшена, число записей
             резко упало против прошлого прогона или есть повторы идентификаторов.
  FAIL     — данных нет или они недостоверны: ошибка сбора, ответ с ошибкой HTTP,
             страница антибота вместо данных, источник отдал элементы, но ни один
             не разобрался, базовый запрос дал ноль записей.
  BLOCKED  — источник не подключён (см. notes в реестре).

Оценка не доказывает полноту данных: она ловит сломанный прогон. При FAIL данными
среза пользоваться нельзя — разберитесь с причиной и перезапустите.
"""

from __future__ import annotations

from pathlib import Path

from .runner import RunStats, SourceSpec, raw_path, read_snapshot

DROP_RATIO = 0.5           # WARN, если записей меньше половины от прошлого прогона
DROP_MIN_PREVIOUS = 10     # …и в прошлом прогоне было не меньше этого
HOLLOW_RATIO = 0.8         # WARN, если столько записей почти без полей — вероятно, изменилась разметка
HOLLOW_MIN_RECORDS = 3     # …и записей в срезе не меньше этого

# Признаки страниц антибота и капч в теле ответа (сравниваются в нижнем регистре)
ANTIBOT_MARKERS = tuple(m.encode("utf-8") for m in (
    "captcha", "access denied", "request unsuccessful", "incapsula",
    "challenge-platform", "attention required! | cloudflare", "__jsl_clearance",
    "acw_sc__v2", "$_ts=window", "too many requests", "доступ ограничен",
))


def _antibot_hits(out_root: Path, snapshot: str | None, responses: list[dict]) -> list[str]:
    """Признаки антибота в первых ответах прогона (сырые ответы лежат на складе)."""
    hits = []
    for meta in responses[:3]:
        raw = meta.get("raw")
        if not raw:
            continue
        path = raw_path(out_root, snapshot, raw)
        if not path.exists() or path.stat().st_size > 2_000_000:
            continue
        body = path.read_bytes().lower()
        found = [m.decode("utf-8", errors="replace") for m in ANTIBOT_MARKERS if m in body]
        if found:
            hits.append(f"{raw.rsplit('/', 1)[-1]}: {', '.join(found)}")
    return hits


def _is_hollow(rec: dict) -> bool:
    """Запись без организации, показания и почти без специфичных полей — признак сломанного разбора."""
    filled = sum(1 for value in (rec.get("extra") or {}).values() if value not in (None, "", [], {}))
    return not rec.get("org") and not rec.get("indication") and filled <= 1


def evaluate(spec: SourceSpec, stats: RunStats, out_root: Path, baseline: bool,
             previous: int | None) -> None:
    """Дополняет stats.status, errors и warnings по правилам модуля."""
    if stats.status == "BLOCKED":
        return  # источник не подключён — оценивать нечего
    errs, warns = stats.errors, stats.warnings

    for meta in stats.responses:
        if meta.get("status", 200) >= 400:
            errs.append(f"HTTP {meta['status']} от {meta.get('url', '?')[:120]}")
    for hit in _antibot_hits(out_root, stats.snapshot, stats.responses):
        errs.append(f"ответ похож на страницу антибота или капчи — {hit}")

    if stats.records == 0:
        if errs:
            pass  # причина уже названа
        elif stats.baseline_snapshot:
            pass  # первый прогон накопительного списка: новости появятся со следующим обновлением файла
        elif stats.windowed or stats.undated or stats.site_windowed:
            # записи были, но ни одной с событием за неделю — новых за неделю нет
            if stats.undated:
                warns.append(f"{stats.undated} записей без даты не попали в недельное окно")
        elif not stats.responses and stats.seen is None:
            errs.append("источник не сделал ни одного запроса и не сообщил, что отдал")
        elif stats.invalid:
            errs.append(f"ни одна из {stats.invalid} записей не прошла контракт")
        elif stats.seen:
            if spec.local_filter:
                # выгрузка неполная, сфера узкая: пусто — ожидаемый результат, а не поломка
                warns.append(f"в выгрузке нет записей по этой сфере (всего в ней {stats.seen})")
            elif baseline:
                errs.append(f"источник отдал {stats.seen} элементов, но ни один не попал в срез")
            else:
                warns.append(f"из {stats.seen} найденных элементов ни один не попал в срез — проверьте запрос и разметку")
        elif baseline:
            errs.append("базовый запрос не дал ни одного элемента")
    else:
        if stats.invalid:
            warns.append(f"{stats.invalid} записей не прошли контракт и отброшены")

    if stats.limit_reached:
        warns.append("срез обрезан лимитом — поднимите --limit или уточните запрос")
    if any(meta.get("bytes", 0) < 256 for meta in stats.responses):
        warns.append("один из ответов пуст или короче 256 байт")
    if (previous and previous >= DROP_MIN_PREVIOUS and stats.records < previous * DROP_RATIO
            and not (stats.windowed or stats.undated or stats.baseline_snapshot)):  # отсеяло окно — данные не пропали
        warns.append(f"записей меньше половины от прошлого прогона ({stats.records} против {previous})")

    records = read_snapshot(out_root, stats)
    ids = [r.get("record_id") for r in records]
    if ids and len(ids) != len(set(ids)):
        dup = sorted({i for i in ids if ids.count(i) > 1})
        warns.append(f"повторяющиеся идентификаторы: {', '.join(map(str, dup[:5]))}")
    if records and not any(r.get("dates") for r in records):
        warns.append("ни в одной записи нет даты — возможно, изменилась разметка")
    hollow = [r for r in records if _is_hollow(r)]
    if len(records) >= HOLLOW_MIN_RECORDS and len(hollow) >= HOLLOW_RATIO * len(records):
        warns.append(f"{len(hollow)} из {len(records)} записей почти без полей (нет организации, показания "
                     "и сведений источника) — возможно, изменилась разметка")

    stats.status = "FAIL" if errs else "WARN" if warns else "OK"
