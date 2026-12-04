"""Механика прогона: спецификация источника, недельное окно, накопитель недели, ротация.

Раскладка данных (корень — data/ репозитория, иначе $RADAR_DATA_DIR):

  snapshots/<дата>/<source>/<запрос>[.<сфера>]/records.jsonl   — суточные срезы, живут KEEP_DAYS
  raw-store/<xx>/<хэш>.<ext> + index.json                       — сырые ответы, один экземпляр, живут KEEP_DAYS
  runs/<время>/report.json                                     — отчёты прогонов, живут KEEP_DAYS
  weekly/<год>-W<номер>/records.jsonl, report.md, report.json  — накопитель и отчёт календарной недели

Политика хранения (поручение владельца от 26.11.2026): собирается только последняя неделя,
исследования не хранятся дольше недели, в конце недели остаётся отчёт со всеми
исследованиями. Поэтому записи каждого прогона попадают в накопитель недели (без сырых
ответов), а суточные срезы и сырьё старше KEEP_DAYS удаляются при каждом прогоне.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator

from .contract import Record
from .http import Fetcher
from .store import RawStore
from .molecules import summarize_molecules

ACCESS_KINDS = ("api", "html", "file", "key", "browser", "blocked")
RUNNABLE = ("api", "html", "file", "key")  # можно запускать без подготовленного сырья
BROWSER = "browser"                         # сырьё доставляет браузер агента, скрипт только разбирает


def find_data_root() -> Path:
    """Каталог данных: $RADAR_DATA_DIR, иначе data/ в корне репозитория (ищем .git вверх)."""
    env = os.environ.get("RADAR_DATA_DIR")
    if env:
        return Path(env)
    for parent in Path(__file__).resolve().parents:
        if (parent / ".git").exists():
            return parent / "data"
    return Path.cwd() / "data"


@dataclass
class SourceSpec:
    """Описание одного источника данных."""

    id: str                      # короткий id, например jp_jrct
    title: str                   # человекочитаемое название
    country: str                 # jp / cn / ru
    kind: str                    # trials / approvals / patents / guidelines / statistics / purchases
    access: str                  # api / html / file / key / browser / blocked
    collect: Callable[[str, Fetcher, int], Iterator[Record]]
    default_query: str = ""      # запрос по умолчанию
    notes: str = ""              # блокеры и особенности доступа
    timeout: float = 30.0        # таймаут HTTP, секунд
    delay: float = 1.5           # пауза между запросами, секунд (для строгих сайтов больше)
    sphere_lang: str | None = None  # язык термина базовой сферы; None — источник идёт с default_query
    local_filter: bool = False      # базовые сферы отбирает локально по одной выгрузке
    user_query_local: bool = False  # и запрос пользователя тоже отбирает локально (зеркала реестров)
    sphere_mapped: tuple = ()       # id сфер, которые источник отбирает собственным способом
    user_query: bool = False        # принимает произвольный запрос пользователя
    window_mode: str = "date"        # date — окно по дате события; diff — новые относительно прошлого состояния
    key_env: str | None = None      # имя переменной окружения с ключом (для access='key')


def supports_sphere(spec: "SourceSpec", sphere_id: str) -> bool:
    """Умеет ли источник отбирать записи по базовой сфере."""
    return bool(spec.local_filter or spec.sphere_lang or sphere_id in spec.sphere_mapped)


@dataclass
class RunStats:
    source: str
    query: str
    sphere: str | None = None
    title: str = ""               # название источника из реестра
    status: str = "OK"            # OK / WARN / FAIL / BLOCKED
    records: int = 0
    seen: int | None = None       # сколько элементов источник отдал до фильтров и лимита
    invalid: int = 0              # записи, не прошедшие контракт
    windowed: int = 0             # записи старше недельного окна — в срез не попали
    undated: int = 0              # записи без даты — в недельное окно не попали
    week_added: int = 0           # записей добавлено в накопитель недели этим прогоном
    baseline_snapshot: bool = False  # первый прогон накопительного списка: записано состояние, новостей нет
    limit_reached: bool = False
    local_filter: bool = False   # источник отбирает сферы локально по одной выгрузке
    site_windowed: bool = False  # сайт отфильтровал неделю сам и не отдал ни одной записи — пусто за неделю
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    responses: list[dict] = field(default_factory=list)
    snapshot: str | None = None   # относительный путь к records.jsonl
    snapshot_dir: str | None = None  # относительный путь к каталогу среза

    def as_dict(self) -> dict:
        return asdict(self)


def load_dotenv(data_root: Path) -> None:
    """Читает .env из корня данных и корня репозитория в os.environ (существующие не трогает)."""
    seen = set()
    for env_file in (data_root.parent / ".env", data_root / ".env"):
        if env_file in seen or not env_file.exists():
            continue
        seen.add(env_file)
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            key, value = key.strip(), value.strip().strip("'\"")
            if key and key not in os.environ:
                os.environ[key] = value


def slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^\w\-]+", "-", text.strip().lower(), flags=re.UNICODE).strip("-")
    return slug[:max_len] or "query"


def snapshot_name(query: str, sphere: str | None) -> str:
    base = slugify(query) if query.strip() else "default"  # пустой запрос — режим по умолчанию
    return f"{base}.{slugify(sphere)}" if sphere else base


# --- недельное окно ---

def cutoff_day(window_days: int | None, today: date | None = None) -> date | None:
    """Самый ранний день, который ещё попадает в окно; None — окно выключено."""
    if not window_days:
        return None
    return (today or date.today()) - timedelta(days=window_days)


# Плановые сроки не являются событием: дата окончания исследования в 2032 году не делает
# исследование «новым». Событие — регистрация, публикация, одобрение, размещение, обновление.
NON_EVENT_SUFFIXES = ("_start", "_end", "deadline", "enrollment", "results_completed")


def event_days(dates: dict | None) -> list[str]:
    """Даты событий записи в YYYY-MM-DD (без плановых сроков)."""
    return [v for k, v in (dates or {}).items()
            if isinstance(v, str) and len(v) == 10 and v[4] == "-" and v[7] == "-"
            and not k.endswith(NON_EVENT_SUFFIXES)]


def in_window(record: Record, cutoff: date | None, new_ids: set[str] | None) -> bool | None:
    """Попадает ли запись в недельное окно. None — запись без даты события (решает вызывающий)."""
    if cutoff is None:
        return True
    if new_ids is not None:  # накопительный список: «новое» — то, чего не было в прошлом состоянии
        return str(record.record_id) not in new_ids
    days = event_days(record.dates)
    if not days:
        return None
    return max(days) >= cutoff.isoformat()


def week_key(day: date | None = None) -> str:
    iso = (day or date.today()).isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def week_start(day: date | None = None) -> date:
    d = day or date.today()
    return d - timedelta(days=d.weekday())  # понедельник


def _event_day(rec: dict) -> str | None:
    days = event_days(rec.get("dates"))
    return max(days) if days else None


def add_to_week(out_root: Path, records: list[dict], sphere: str | None, run_id: str,
                today: date | None = None) -> int:
    """Пополняет накопитель текущей недели записями с событием на этой неделе.

    Запись без сырого ответа (сырьё живёт не дольше недели); дубли по источнику и
    номеру пропускаются; более полная запись заменяет прежнюю. Возвращает число добавленных.
    """
    start = week_start(today).isoformat()
    folder = Path(out_root) / "weekly" / week_key(today)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "records.jsonl"
    existing: dict[tuple, dict] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                existing[(rec["source"], rec["record_id"])] = rec
    added = 0
    for rec in records:
        event = _event_day(rec)
        if not event or event < start:
            continue  # событие не на этой неделе — в отчёт недели не входит
        key = (rec["source"], rec["record_id"])
        old = existing.get(key)
        # сырьё живёт не дольше недели; сферы накапливаются списком и не теряются при обновлении
        clean = dict(rec, raw_ref=None, spheres=merge_spheres(old, sphere), run_id=run_id)
        clean.pop("sphere", None)
        if old is not None:
            if fullness(clean) <= fullness(old):
                old["spheres"] = clean["spheres"]  # запись не полнее, но её сферы дополнились
                continue
        added += old is None
        existing[key] = clean
    with path.open("w", encoding="utf-8") as fh:
        for rec in existing.values():
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return added


def merge_spheres(old: dict | None, sphere: str | None) -> list[str]:
    """Сферы записи: прежние плюс новая, без повторов."""
    previous = (old or {}).get("spheres") or []
    addition = [sphere] if sphere else []
    return list(dict.fromkeys(previous + addition))


def record_spheres(rec: dict) -> list[str]:
    """Сферы записи недели (прежние записи хранили одну сферу в поле sphere)."""
    return rec.get("spheres") or ([rec["sphere"]] if rec.get("sphere") else [])


def fullness(rec: dict) -> int:
    """Насколько запись заполнена: более полная заменяет прежнюю в накопителе недели."""
    return (sum(1 for k in ("org", "indication") if rec.get(k))
            + len(rec.get("dates") or {}) + len(rec.get("extra") or {}))


def week_records(out_root: Path, week: str) -> list[dict]:
    path = Path(out_root) / "weekly" / week / "records.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# --- прогон источника ---

def _state_file(out_root: Path, key: str) -> Path:
    return Path(out_root) / "state" / f"{key}.json"


def previous_ids(out_root: Path, key: str) -> set[str]:
    """Номера записей, уже виденных в накопительном списке (window_mode='diff').

    Хранится постоянным файлом state/, потому что суточные срезы удаляются ротацией."""
    path = _state_file(out_root, key)
    if not path.exists():
        return set()
    return set(json.loads(path.read_text(encoding="utf-8")))


def save_state(out_root: Path, key: str, ids: set[str]) -> None:
    path = _state_file(out_root, key)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sorted(ids), ensure_ascii=False), encoding="utf-8")


def run_source(spec: SourceSpec, query: str, sphere: str | None, scope: dict,
               out_root: Path, limit: int, window_days: int | None = 7,
               run_id: str = "") -> RunStats:
    """Прогон одного источника: сбор, недельное окно, валидация, срез, накопитель недели."""
    stats = RunStats(source=spec.id, query=query, sphere=sphere, title=spec.title,
                     local_filter=spec.local_filter)
    if spec.access == "blocked":
        stats.status = "BLOCKED"
        stats.notes.append(spec.notes)
        return stats
    if spec.access == "key" and spec.key_env and not os.environ.get(spec.key_env, "").strip():
        stats.status = "BLOCKED"
        stats.notes.append(f"нет ключа: положите его в .env как {spec.key_env} (образец — .env.example)")
        return stats
    if spec.access == BROWSER and not scope.get("from_dir"):
        stats.status = "FAIL"
        stats.errors.append("сырьё не доставлено: сайт закрыт для прямых запросов. Запустите браузерный "
                            "сценарий доставки (references/browser-delivery.md) и укажите его каталог через --from")
        return stats

    out_root = Path(out_root).resolve()
    today = date.today()
    run_day = today.isoformat()
    snapshot_dir = out_root / "snapshots" / run_day / spec.id / snapshot_name(query, sphere)
    out_file = snapshot_dir / "records.jsonl"
    stats.snapshot_dir = snapshot_dir.relative_to(out_root).as_posix()
    fetcher = Fetcher(snapshot_dir, delay=spec.delay, timeout=spec.timeout, store=RawStore(out_root))
    fetcher.source_id = spec.id
    fetcher.scope = dict(scope)
    cutoff = cutoff_day(window_days, today)
    # адаптеры, чей сайт умеет фильтровать по дате, отбирают записи за окно на самом сайте
    fetcher.scope["window_start"] = cutoff.isoformat() if cutoff else None
    # Накопительный список (window_mode='diff'): «новое» — то, чего не было в прошлом состоянии.
    # Лимит к нему не применяется: иначе невыдавшиеся записи в следующий раз выглядели бы новыми.
    state_key = snapshot_name(f"{spec.id} {query}", sphere)
    new_ids = previous_ids(out_root, state_key) if (cutoff and spec.window_mode == "diff") else None
    seen_ids: set[str] = set()
    cap = limit if new_ids is None else 10 ** 9

    written: list[dict] = []
    try:
        unpinned = 0  # записи, у которых адаптер не указал сырой ответ
        for record in spec.collect(query, fetcher, limit):
            if len(written) >= cap:
                stats.limit_reached = True
                break
            if new_ids is not None:
                seen_ids.add(str(record.record_id))
            if cutoff:
                verdict = in_window(record, cutoff, new_ids)
                if verdict is None:
                    stats.undated += 1
                    continue
                if not verdict:
                    stats.windowed += 1
                    continue
            record.finalize()
            record.source = spec.id  # источник записи знает ядро, адаптер не может ошибиться
            if not record.raw_ref and fetcher.last_raw_ref:
                record.raw_ref = fetcher.last_raw_ref
                unpinned += 1
            problems = record.validate()
            if problems:
                stats.invalid += 1
                continue
            written.append(json.loads(record.to_json()))
            stats.records = len(written)  # по ходу: падение источника не теряет уже собранное
    except Exception as exc:  # noqa: BLE001 — ошибка сбора фиксируется в отчёте
        stats.errors.append(f"{type(exc).__name__}: {exc}"[:500])
    if new_ids is not None and seen_ids and not stats.errors:
        if new_ids:
            save_state(out_root, state_key, seen_ids)
        else:
            # первый прогон: всё выглядит новым — это базовый срез, а не новости
            fetcher.note(f"базовый срез накопительного списка: {len(seen_ids)} позиций; новые появятся со следующего обновления файла")
            stats.notes.append(fetcher.notes[-1])
            stats.windowed = 0
            stats.records = 0
            stats.baseline_snapshot = True
            written.clear()
            stats.snapshot = None
            save_state(out_root, state_key, seen_ids)
    if unpinned:
        stats.warnings.append(f"{unpinned} записей без ссылки на сырой ответ — подставлен последний ответ прогона")
    stats.seen = fetcher.seen  # сколько элементов источник отдал до окна, фильтров и лимита
    # адаптер отфильтровал неделю на сайте (scope["window_start"]) и получил пустую выдачу:
    # это «за неделю новых нет», а не отказ базового запроса
    stats.site_windowed = bool(fetcher.scope.get("window_start")) and fetcher.seen == 0 and getattr(fetcher, "site_window", False)
    stats.notes = list(fetcher.notes)
    stats.responses = [
        {"status": r.status, "bytes": r.bytes, "raw": r.raw_path, "url": r.url, "sec": round(r.elapsed, 1)}
        for r in fetcher.responses
    ]
    if written:
        snapshot_dir.mkdir(parents=True, exist_ok=True)
        out_file.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in written), encoding="utf-8")
        stats.snapshot = out_file.relative_to(out_root).as_posix()
    else:
        out_file.unlink(missing_ok=True)
        (snapshot_dir / "notes.txt").unlink(missing_ok=True)
        if snapshot_dir.exists() and not any(snapshot_dir.iterdir()):
            snapshot_dir.rmdir()
        if window_days and (stats.windowed or stats.undated or stats.site_windowed) and not stats.errors:
            stats.notes.append(f"за последние {window_days} дней новых записей нет: "
                               f"{stats.windowed} старше окна, {stats.undated} без даты"
                               + (", на сайте за окно ничего не нашлось" if stats.site_windowed else ""))
    stats.week_added = add_to_week(out_root, written, sphere, run_id, today)
    return stats


def read_snapshot(out_root: Path, stats: "RunStats") -> list[dict]:
    """Читает записи среза прогона (для повторной проверки без нового запуска)."""
    if not stats.snapshot:
        return []
    path = Path(out_root) / stats.snapshot
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# Поля, которые обязана нести каждая запись среза (заполняются ядром или адаптером)
REQUIRED = ("source", "record_type", "record_id", "url", "title", "collected_at", "raw_ref")


def raw_path(out_root: Path, snapshot: str | None, raw_ref: str) -> Path:
    """Путь к сырому ответу: на складе (raw-store/…) или рядом со срезом (старый формат)."""
    if raw_ref.startswith("raw-store/"):
        return Path(out_root) / raw_ref
    return (Path(out_root) / snapshot).parent / raw_ref


def snapshot_problems(out_root: Path, snapshot: str | None) -> tuple[int, list[str]]:
    """Перечитывает срез без сети: (число записей, список нарушений контракта)."""
    if not snapshot:
        return 0, ["срез не записан"]
    path = Path(out_root) / snapshot
    if not path.exists():
        return 0, [f"файл среза не найден: {snapshot}"]
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    problems: list[str] = []
    ids: list[str] = []
    for index, rec in enumerate(records, 1):
        missing = [f for f in REQUIRED if not rec.get(f)]
        if missing:
            problems.append(f"запись {index}: нет полей {', '.join(missing)}")
        ref = rec.get("raw_ref")
        if ref and not raw_path(out_root, snapshot, ref).exists():
            problems.append(f"запись {index}: сырой ответ не найден ({ref})")
        for name, value in (rec.get("dates") or {}).items():
            if not (isinstance(value, str) and len(value) == 10 and value[4] == "-" and value[7] == "-"):
                problems.append(f"запись {index}: дата {name} не в YYYY-MM-DD ({value!r})")
        ids.append(str(rec.get("record_id")))
    repeated = sorted({i for i in ids if ids.count(i) > 1})
    if repeated:
        problems.append(f"повторяющиеся идентификаторы: {', '.join(repeated[:5])}")
    return len(records), problems


# --- отчёты прогонов ---

def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def is_run_id(value: object) -> bool:
    """Метка времени прогона вида 20261127T164044Z."""
    return isinstance(value, str) and re.fullmatch(r"\d{8}T\d{6}Z", value) is not None


def write_report(out_root: Path, run_id: str, report: dict) -> Path:
    runs = Path(out_root) / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    path = runs / run_id / "report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def previous_records(out_root: Path, source: str, query: str, sphere: str | None,
                     before_run: str) -> int | None:
    """Число записей того же источника, запроса и сферы в ближайшем прошлом прогоне."""
    runs = Path(out_root) / "runs"
    if not runs.exists():
        return None
    for run_dir in sorted(runs.iterdir(), reverse=True):
        if run_dir.name >= before_run:
            continue
        report_file = run_dir / "report.json"
        if not report_file.exists():
            continue
        try:
            report = json.loads(report_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for job in report.get("jobs", []):
            if (job.get("source"), job.get("query"), job.get("sphere")) == (source, query, sphere):
                if job.get("status") in ("OK", "WARN") and job.get("records"):
                    return job["records"]
    return None


# --- отчёт недели ---

@dataclass
class WeekBundle:
    """Записи календарной недели, разложенные для отчёта."""

    week: str
    monday: date
    sunday: date
    records: list[dict]
    by_source: dict[str, list[dict]]
    by_sphere: dict[str, int]
    new_ids: set[tuple[str, str]]   # добавленные или обновлённые после прошлого отчёта
    previous: str | None            # время прошлого отчёта (run_id); None — отчёт первый
    molecule_summary: dict = field(default_factory=dict)


def reports_root(out_root: Path) -> Path:
    """Папка Word-отчётов: reports/ рядом с данными (переопределяется $RADAR_REPORTS_DIR)."""
    env = os.environ.get("RADAR_REPORTS_DIR")
    if env:
        return Path(env)
    data_root = Path(out_root).resolve()
    return data_root.parent / "reports" if data_root.name == "data" else data_root / "reports"


def previous_report_run_id(week_folder: Path, before: str) -> str | None:
    """Время ближайшего прошлого отчёта недели: история отчётов хранится файлами."""
    if not week_folder.exists():
        return None
    done = [p.name.split("-")[0] for p in week_folder.glob("*.docx") if p.name[:8].isdigit()]
    earlier = [run for run in done if run < before]
    return max(earlier) if earlier else None


def collect_week(out_root: Path, week: str, run_id: str | None = None) -> WeekBundle:
    """Читает накопитель недели и находит новое с прошлого отчёта."""
    year, num = int(week[:4]), int(week[-2:])
    monday = date.fromisocalendar(year, num, 1)
    records = week_records(out_root, week)
    by_source: dict[str, list[dict]] = {}
    by_sphere: dict[str, int] = {}
    for rec in records:
        by_source.setdefault(rec["source"], []).append(rec)
        for sphere in record_spheres(rec):
            by_sphere[sphere] = by_sphere.get(sphere, 0) + 1
    previous = previous_report_run_id(reports_root(out_root) / week, run_id) if run_id else None
    # метка времени записи сравнима с прошлым отчётом, только если обе — метки прогонов
    fresh = {(rec["source"], rec["record_id"]) for rec in records
             if previous is None or (is_run_id(rec.get("run_id")) and rec["run_id"] > previous)}
    return WeekBundle(week, monday, monday + timedelta(days=6), records, by_source, by_sphere, fresh, previous,
                      summarize_molecules(records) if records else {})


def render_markdown(bundle: WeekBundle, titles: dict[str, str], sphere_names: dict[str, str]) -> str:
    lines = [f"# Радар: исследования недели {bundle.week} ({bundle.monday.isoformat()} — {bundle.sunday.isoformat()})", ""]
    if not bundle.records:
        lines += ["За эту неделю записей нет.", ""]
    lines += [f"Всего уникальных записей: {len(bundle.records)}. По источникам:", ""]
    lines += [f"- {titles.get(s, s)}: {len(items)}" for s, items in sorted(bundle.by_source.items())]
    if bundle.by_sphere:
        lines += ["", "По сферам (запись может входить в несколько):", ""]
        lines += [f"- {sphere_names.get(s, s)}: {n}" for s, n in sorted(bundle.by_sphere.items())]
    molecules = bundle.molecule_summary.get("molecules", [])
    review = bundle.molecule_summary.get("review", [])
    if molecules or review:
        lines += ["", f"## Сводка по молекулам ({len(molecules)})", ""]
        for group in molecules:
            refs = [f"[{item['source']} / {item['record_id']}]({item['url']})"
                    for item in group["records"]]
            lines.append(f"- **{group['name']}** · " + ", ".join(refs))
        if review:
            lines += ["", f"### Записи на проверку ({len(review)})", ""]
            for item in review:
                names = ", ".join(item["names"])
                reference = f"[{item['source']} / {item['record_id']}]({item['url']})"
                lines.append(f"- {reference} · {item['reason']}" + (f" · {names}" if names else ""))
    for source, items in sorted(bundle.by_source.items()):
        lines += ["", f"## {titles.get(source, source)}", ""]
        for rec in sorted(items, key=lambda r: (_event_day(r) or "", r["record_id"]), reverse=True):
            bits = [f"**{_event_day(rec) or 'дата не указана'}** — {rec['title']}"]
            details = [x for x in (rec.get("org"), rec.get("indication")) if x]
            spheres = [sphere_names.get(s, s) for s in record_spheres(rec)]
            line = bits[0] + (" · " + " · ".join(details) if details else "")
            line += f" · [{rec['record_id']}]({rec['url']})"
            if spheres:
                line += f" · сфера: {', '.join(spheres)}"
            lines.append(f"- {line}")
    return "\n".join(lines) + "\n"


def build_week_report(out_root: Path, week: str, titles: dict[str, str] | None = None,
                      sphere_names: dict[str, str] | None = None) -> tuple[Path, Path, int]:
    """Пересобирает рабочие Markdown- и JSON-файлы недели (для агента и проверки)."""
    titles, sphere_names = titles or {}, sphere_names or {}
    bundle = collect_week(out_root, week)
    folder = Path(out_root) / "weekly" / week
    folder.mkdir(parents=True, exist_ok=True)
    md = folder / "report.md"
    md.write_text(render_markdown(bundle, titles, sphere_names), encoding="utf-8")
    js = folder / "report.json"
    js.write_text(json.dumps({"week": week, "records": len(bundle.records), "items": bundle.records,
                              "molecule_summary": bundle.molecule_summary},
                             ensure_ascii=False), encoding="utf-8")
    return md, js, len(bundle.records)


def write_week_docx(out_root: Path, week: str, run_id: str, titles: dict[str, str],
                    sphere_names: dict[str, str]) -> Path:
    """Добавляет Word-отчёт в историю: новый файл на прогон, прежние не трогает."""
    from .weekdocx import FILE_SUFFIX, write_week_docx as render

    bundle = collect_week(out_root, week, run_id)
    folder = reports_root(out_root) / week
    path = folder / f"{run_id}{FILE_SUFFIX}"
    for attempt in range(2, 1000):  # два прогона в одну секунду не должны затирать отчёт друг друга
        if not path.exists():
            break
        path = folder / f"{run_id}-{attempt}{FILE_SUFFIX}"
    render(path, bundle, run_id, titles, sphere_names)
    return path


# --- ротация ---

def _size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.exists() else 0


def prune(out_root: Path, keep_days: int = 7) -> dict:
    """Удаляет суточные срезы, отчёты прогонов и сырьё старше keep_days.

    Недельные накопители не трогает: они и есть результат. Возвращает отчёт об удалённом.
    """
    import shutil

    out_root = Path(out_root)
    before = _size(out_root)
    today = date.today()
    limit_day = (today - timedelta(days=keep_days)).isoformat()
    limit_run = datetime.strptime(limit_day, "%Y-%m-%d").strftime("%Y%m%d")
    result = {"snapshots": 0, "runs": 0, "other": 0, "raw": 0}

    def expired(path: Path) -> bool:
        return datetime.fromtimestamp(path.stat().st_mtime).date() < (today - timedelta(days=keep_days))

    snapshots = out_root / "snapshots"
    if snapshots.exists():
        for day in snapshots.iterdir():
            if day.is_dir() and day.name < limit_day:
                shutil.rmtree(day, ignore_errors=True)
                result["snapshots"] += 1
    runs = out_root / "runs"
    if runs.exists():
        for run in runs.iterdir():
            if run.is_dir() and run.name[:8].isdigit() and run.name[:8] < limit_run:
                shutil.rmtree(run, ignore_errors=True)
                result["runs"] += 1
    for name in ("cache", "logs"):  # раскладка прежних версий: их заменили склад и накопитель недели
        if (out_root / name).exists():
            shutil.rmtree(out_root / name, ignore_errors=True)
    for name in ("browser", "probe"):
        folder = out_root / name
        if not folder.exists():
            continue
        for child in list(folder.iterdir()):
            if not expired(child):
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink()
            result["other"] += 1
    referenced: set[str] = set()
    for records in (out_root / "snapshots").glob("*/*/*/records.jsonl"):
        for line in records.read_text(encoding="utf-8").splitlines():
            if line.strip():
                ref = json.loads(line).get("raw_ref")
                if ref:
                    referenced.add(ref)
    store = RawStore(out_root)
    result["raw"] = store.collect_garbage(referenced)
    result["freed"] = max(0, before - _size(out_root))
    return result
