"""Поиск радара для приложения: область за период или одна молекула с досье.

Данные известных сайтов берутся только адаптерами скилла source-parsers. При поиске
по области записи за период собираются с реестров, из исследований и одобрений
извлекаются кандидаты, каждый проверяется по ГРЛС и патентам, а для молекул с готовым
досье считается карточка препарата. Отчёт лежит в data/runs/<id>/report.json.

Статусы — из методики проекта: вердикт карточки по 12 условиям и отбор по реестрам.
Шкалы «высокий / средний / низкий приоритет» здесь нет.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
for path in (ROOT / ".agents/skills/source-parsers/scripts", ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from openpyxl import Workbook

from parsers.molecules import _normalize
from parsers.registry import SOURCES
from parsers.runner import BROWSER, event_days, load_dotenv, run_source, slugify
from parsers.profile import SPHERES
from src.molecule_card.card import MIN_ASSESSED_CRITERIA, RECOMMEND_MIN, build_card, write_xlsx
from src.molecule_card.excel_style import LABEL, PALE, TEAL, band, style_table
from radar_dossier import add_preliminary_cards, ranking_rows

DOSSIERS = ROOT / "knowledge/dossiers"
CATALOG = ROOT / "knowledge/radar-molecules.json"
# Досье есть у трёх молекул; первое имя в кортеже — русское МНН, им проверяется ГРЛС.
DOSSIER_NAMES = {
    "abiraterone": ("абиратерон", "abiraterone", "abiraterone acetate", "абиратерона ацетат", "zytiga"),
    "enzalutamide": ("энзалутамид", "enzalutamide"),
    "olaparib": ("олапариб", "olaparib"),
}
REGISTRATION_LIMIT = 25   # кандидатов для проверки по ГРЛС, по числу исследований
PATENT_LIMIT = 10         # кандидатов без регистрации в РФ для патентного поиска
STUDY_LIMIT = 30          # записей ClinicalTrials.gov за прогон
KEEP_DAYS = 7             # сырьё прогонов живёт столько дней; отчёты остаются (поручение от 26.11.2026)
ACTIVE_PATENT = {"active", "действует", "действующий", "в силе"}
REGISTRATION_LABELS = {
    "registered": "Зарегистрирован в РФ",
    "not_found": "В ГРЛС не найден (искали по русскому МНН из словаря)",
    "not_confirmed": "Регистрация не подтверждена: русское МНН неизвестно, искали по имеющемуся названию",
    "skipped": "Регистрация не проверялась",
    "error": "Проверка регистрации не удалась",
}
# Отбор по реестрам для молекулы без досье: (что видно, место в сортировке).
SCREENING = {
    "cleared": ("Не найден в ГРЛС, действующих патентов не найдено", 0),
    "active_patents": ("Не найден в ГРЛС, есть действующие патенты — проверить тип", 1),
    "patent_review": ("Не найден в ГРЛС, патенты требуют проверки", 2),
    "unconfirmed": ("Регистрация в РФ не подтверждена: нужно русское МНН", 3),
    "registered": ("Зарегистрирован в РФ", 4),
    "error": ("Проверка не удалась", 5),
    "skipped": ("Не проверялся", 6),
}
STATE_LABELS = {
    "ok": "обработан", "partial": "частичная выдача", "failed": "ошибка источника", "blocked": "недоступен",
    "needs_key": "нужен API-ключ", "needs_browser": "нужна выгрузка из браузера",
    "needs_number": "нужен номер патента", "skipped": "не запускался",
}
PROSTATE = {"en": "prostate cancer", "ru": "рак предстательной железы", "zh": "前列腺癌", "ja": "前立腺がん"}
# ГРЛС ищет по названию препарата, поэтому в поиск по области не входит: им проверяется каждый кандидат.
REGISTRY_ONLY_BY_NAME = {"ru_grls"}
# Папка, куда сценарий скилла browser/<источник>.deliver.js кладёт сырьё для поиска по области.
# Реестры исследований ищут по слову болезни — папка называется этим словом; каталог CDE ищет
# только по названию препарата, поэтому для области берутся самые свежие регистрации (папка без слова поиска).
DELIVERY_FOLDER = {"cn_cde": "latest"}


class Progress:
    """Ход сбора для интерфейса. Потокобезопасный: источники собираются параллельно."""

    def __init__(self):
        self._lock = threading.Lock()
        self._stage = "Подготовка"
        self._items = []

    def stage(self, text):
        with self._lock:
            self._stage = text

    def source(self, status):
        with self._lock:
            self._items.append(dict(status))

    def snapshot(self):
        with self._lock:
            return {"stage": self._stage, "sources": [dict(item) for item in self._items]}


def _read_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Укажите обе даты периода.")
    return date.fromisoformat(value)


def has_key(spec):
    """Ключ доступа к источнику задан: в .env рядом с программой или в переменной окружения."""
    load_dotenv(ROOT / "data")
    return bool(spec.key_env and os.getenv(spec.key_env, "").strip())


def _source_status(source, state, records=0, errors=(), notes=()):
    spec = SOURCES[source]
    return {"id": source, "source": spec.title, "country": spec.country, "state": state, "label": STATE_LABELS.get(state, state),
            "records": records, "errors": list(errors), "notes": list(notes)}


def _collect(root, source, term, scope, limit):
    """Один источник: записи среза и его статус. Ошибка источника не прерывает прогон."""
    spec = replace(SOURCES[source], timeout=min(SOURCES[source].timeout, 20))
    # У каждого источника свой склад сырья — и при параллельном сборе тоже.
    root = root / source
    try:
        stats = run_source(spec, term, None, scope, root, limit, window_days=None)
    except Exception as error:
        return [], _source_status(source, "failed", errors=[f"{type(error).__name__}: {error}"])
    rows = []
    if stats.snapshot:
        rows = [json.loads(line) for line in (root / stats.snapshot).read_text(encoding="utf-8").splitlines()]
    state = "failed" if stats.errors or stats.status in {"FAIL", "BLOCKED"} else (
        "partial" if stats.invalid or stats.limit_reached or (stats.seen is not None and stats.seen > len(rows))
        else "ok"
    )
    return rows, _source_status(source, state, len(rows), stats.errors, stats.notes)


def _scan(root, data_root, study_term, start, end, *, translations=None, progress=None):
    """Реестры исследований, одобрений и закупок по термину за период."""
    selected = {source: spec for source, spec in SOURCES.items()
                if spec.kind != "patents" and source not in REGISTRY_ONLY_BY_NAME}
    statuses, found, jobs = {}, {}, {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for source, spec in selected.items():
            term = study_term
            if translations:
                # Японские и американские API ищут по английским данным, китайские и российские — по своим.
                language = spec.sphere_lang or {"cn": "zh", "ru": "ru"}.get(spec.country, "en")
                term = translations.get(language, term)
            scope = {"text": term, "details": True}
            if source == "us_clinicaltrials":
                scope.update(date_from=start.isoformat(), date_to=end.isoformat(), interventional_only=True)
            if spec.access == "blocked":
                statuses[source] = _source_status(source, "blocked", notes=[spec.notes])
                continue
            if spec.access == "key" and not has_key(spec):
                statuses[source] = _source_status(source, "needs_key", notes=[spec.key_env])
                continue
            if spec.access == BROWSER:
                delivery = data_root / "browser-input" / source / DELIVERY_FOLDER.get(source, slugify(term))
                if not delivery.is_dir():
                    statuses[source] = _source_status(
                        source, "needs_browser",
                        notes=["Сырьё ждёт в папке " + str(delivery) + " — доставьте сценарием скилла browser/"
                               + source + ".deliver.js"])
                    continue
                scope["from_dir"] = str(delivery)
            query = spec.default_query if spec.user_query_local else term
            jobs[source] = pool.submit(_collect, root, source, query, scope,
                                       STUDY_LIMIT if source == "us_clinicaltrials" else 10)
        for source, job in jobs.items():
            found[source], statuses[source] = job.result()
            if progress:
                progress.source(statuses[source])
    return [row for rows in found.values() for row in rows], [statuses[source] for source in selected]


def _merged_state(states):
    """Итог источника по нескольким запросам: при удачных запросах разнобой — частичная выдача,
    иначе самый препятствующий результат (сбой важнее отсутствующего ключа, ключ — отсутствующего номера)."""
    states = set(states)
    if len(states) == 1:
        return next(iter(states))
    if states & {"ok", "partial"}:
        return "partial"
    return next(state for state in ("failed", "needs_browser", "needs_key", "blocked", "needs_number") if state in states)


def _merge(statuses, source):
    """Итог по источнику из нескольких запросов: лучший результат, сумма записей."""
    return _source_status(source, _merged_state(item["state"] for item in statuses),
                          sum(item["records"] for item in statuses),
                          [error for item in statuses for error in item["errors"]],
                          [note for item in statuses for note in item["notes"]])


def _patent_rows(rows, official_rows):
    """Патенты без повторов; записи ФИПС добавляют официальному статусу вес, а не вторую строку."""
    official = {}
    for row in official_rows:
        number = str(row["extra"].get("patent_no") or row["record_id"])
        official[number] = row["extra"].get("status_ru") or row["extra"].get("status")
    patents, seen = [], set()
    for row in rows:
        if row["record_type"] != "patent":
            continue
        number = str(row["extra"].get("patent_no") or row["record_id"])
        if number in seen:
            continue
        seen.add(number)
        extra = row["extra"]
        patents.append({
            "number": number, "title": row["title"], "title_en": extra.get("title_en"), "url": row["url"],
            "source": row["source"], "number_confirmed": bool(extra.get("patent_no")),
            "status": extra.get("status"), "status_ru": official.get(number, extra.get("status_ru")),
            "validity_end": row["dates"].get("validity_end"), "territory": extra.get("territory"),
        })
    return patents


def _patents_for(root, names):
    """Патентные записи по названиям кандидата и охват патентных источников.

    ЕАПВ ищет по подстроке в русском и латинском названии, поэтому опрашивается каждым
    именем. По номерам российских патентов ФИПС даёт официальный статус.
    """
    names = list(dict.fromkeys(names))
    eapo, rows = [], []
    for index, name in enumerate(names, 1):
        found, status = _collect(root / f"eapo-{index}", "ru_eapo", name, {"details": True}, 15)
        rows += found
        eapo.append(status)
    numbers = sorted({str(row["extra"].get("patent_no")) for row in rows
                      if row["extra"].get("territory") == "RU"
                      and re.fullmatch(r"[0-9]{5,10}", str(row["extra"].get("patent_no") or ""))})
    if has_key(SOURCES["ru_rospatent"]):
        found, rospatent = _collect(root / "rospatent", "ru_rospatent", names[0], {"details": True}, 15)
        rows += found
    else:
        rospatent = _source_status("ru_rospatent", "needs_key", notes=["ROSPATENT_API_KEY"])
    if numbers:
        official, fips = _collect(root / "fips", "ru_fips", ",".join(numbers[:15]), {"details": True}, 15)
    else:
        fips = _source_status("ru_fips", "needs_number",
                              notes=["Российских номеров в выдаче не было — статус по ФИПС не проверялся"])
        official = []
    google = _source_status("ru_google_patents", "blocked", notes=[SOURCES["ru_google_patents"].notes])
    return _patent_rows(rows, official), [_merge(eapo, "ru_eapo"), rospatent, google, fips]


# --- Названия кандидатов -----------------------------------------------------

NON_CANDIDATES = ("placebo", "matching placebo", "standard of care", "usual care", "best supportive care",
                  "soc", "vehicle", "saline", "no intervention", "observation only", "rescue medication",
                  "rescue medications", "probe cocktail", "ddi probe cocktail", "плацебо", "安慰剂", "プラセボ",
                  # процедуры и обследования, с которыми реестры перечисляют вмешательства
                  "adt", "biomarker", "biopsy", "biospecimen", "blood", "chemotherapy", "device", "diagnostic",
                  "discussion", "education", "educational", "electronic health record", "exercise", "exablate",
                  "genetic counseling", "genetic testing", "hormone therapy", "imaging", "immunotherapy",
                  "interview", "interviews", "laser", "medical device", "navigation", "observational", "patient navigation",
                  "pet", "physical", "physician", "prescreen", "procedure", "questionnaire", "radiation",
                  "recreational", "rescreening", "single port", "surgery", "surgical", "survey", "therasphere",
                  "ultrasound", "watchful waiting")
# Соль в названии препарата не меняет молекулу: Pemetrexed Disodium и Pemetrexed — один кандидат.
SALT_WORDS = {"acetate", "besylate", "bromide", "citrate", "decanoate", "dihydrochloride", "dimaleate",
              "dimesylate", "disodium", "embonate", "fumarate", "hcl", "hydrobromide", "hydrochloride",
              "maleate", "malate", "mesilate", "mesylate", "monohydrochloride", "palmitate", "pamoate",
              "potassium", "s-malate", "sodium", "succinate", "sulfate", "tartrate", "tosilate", "tosylate"}
_ARM_MARK = re.compile(
    r"""(?<![\w-])(?:
        \d+(?:[.,]\d+)?\s*(?:mg|mcg|μg|g|kg|ml|units?|%|tablets?|capsules?) |
        doses?|dl\d+|cohort|part|arm|group|level|rp2d|mtd|obd|bed|mad |
        escalation|optimization|expansion|open[- ]?label|blinded|randomized|monotherapy |
        qd|bid|tid|qw|q\d+w|mg|mcg|kg
    )\b""",
    re.I | re.X,
)


def _candidate_name(raw):
    """Название кандидата из названия вмешательства или None, если это не препарат.

    Убирает подписи групп дозировки («Dose 1 QD», «DL1», «Open Label», «25 mg»), соль в конце
    названия («Pemetrexed Disodium» → «Pemetrexed») и лекарственную форму рядом с кодом в китайских
    и японских реестрах («注射用JNJ-98768111»). Отбрасывает не-препараты: плацебо, стандартную
    терапию, процедуры и обследования.
    """
    if not isinstance(raw, str):
        return None
    name = " ".join(raw.replace("\x00", " ").split())
    if not 2 <= len(name) <= 120 or not re.fullmatch(r"[\w \-+/.()]+", name):
        return None
    name = " ".join(re.sub(r"\([^)]*\)", " ", name).split())
    match = _ARM_MARK.search(name)
    if match:
        name = name[:match.start()]
    name = name.strip(" -+/,.")
    if re.search(r"[\u3000-\u9fff]", name):
        # Китайский или японский реестр пишет лекарственную форму рядом с кодом препарата.
        code = re.search(r"[A-Za-z]{1,6}-[A-Za-z]?\d{2,}[A-Za-z0-9]*", name)
        name = code[0] if code else name.strip("注射用液剂片丸颗粒散")
    words = name.split()
    while len(words) > 1 and words[-1].lower() in SALT_WORDS:
        words.pop()
    name = " ".join(words)
    key = _normalize(name)
    if len(key) < 2 or name.isdigit() or not re.fullmatch(r"[\w][\w \-+/.]*", name):
        return None
    if any(key == word or key.startswith(word + " ") for word in NON_CANDIDATES):
        return None
    return name


def _typed_interventions(text):
    """Названия DRUG/BIOLOGICAL из строки вмешательств jRCT («DRUG: X Administered IV DRUG: Y ...»)."""
    names = []
    for match in re.finditer(r"(?:DRUG|BIOLOGICAL):\s*(.+?)(?=\s+(?:DRUG|DEVICE|DIAGNOSTIC_TEST|PROCEDURE|"
                             r"BEHAVIORAL|RADIATION|OTHER|BIOLOGICAL):|$)", text):
        piece = re.split(r"\s+Administered|\s+Phase\b|\s+at select sites|\s+Interventions:|\s+\(", match[1])[0]
        names += re.split(r"[;,]| and ", piece)
    return names


def _molecule_names(row):
    """По каким названиям запись реестра относится к молекуле."""
    extra = row.get("extra") or {}
    if row["record_type"] == "trial":
        typed = extra.get("drug_interventions")
        if isinstance(typed, list) and typed:
            return [value for value in typed if isinstance(value, str)]
        if isinstance(extra.get("intervention"), str) and re.search(r"\b(?:DRUG|BIOLOGICAL):", extra["intervention"]):
            return _typed_interventions(extra["intervention"])
        if isinstance(typed, list):
            # Реестр с типами вмешательств: пустой список значит, что препарата в исследовании нет
            # (скрининг, опросы, устройства), и общий перечень вмешательств его не заменит.
            return []
        values = extra.get("drug") or []
        if isinstance(values, str):
            values = [values]
        if not values and isinstance(extra.get("intervention"), str):
            return _typed_interventions(extra["intervention"])
        if not values:
            values = extra.get("interventions") or extra.get("intervention") or []
        return [value for value in ([values] if isinstance(values, str) else values) if isinstance(value, str)]
    if row["record_type"] == "approval":
        value = extra.get("active_ingredient") or extra.get("ingredient") or extra.get("inn")
        return [part.strip() for part in re.split(r"[;,]", value) if part.strip()] if isinstance(value, str) else []
    return []


def _catalog_russian_names():
    """Русские названия молекул из словаря проекта: нормализованное любое имя → русские имена."""
    if not CATALOG.is_file():
        return {}
    russian = {}
    for entry in json.loads(CATALOG.read_text(encoding="utf-8-sig"))["molecules"]:
        names = [entry["name"], *(alias["name"] for alias in entry["aliases"])]
        cyrillic = [name for name in names if re.search(r"[А-Яа-я]", name)]
        for name in names:
            russian.setdefault(_normalize(name), []).extend(cyrillic)
    return russian


def _display_name(variants):
    """Из написаний одного названия берём самое частое, при равенстве — с заглавной буквы."""
    return max(variants.items(), key=lambda item: (item[1], item[0][:1].isupper(), item[0]))[0]


def _linked_names(row, display):
    """Названия кандидатов (как они показаны в таблице), которым относится запись исследования."""
    keys = {_normalize(name) for name in map(_candidate_name, _molecule_names(row)) if name}
    return sorted(display[key] for key in keys if key in display)


def _area_candidates(records):
    """Кандидаты из записей периода: вмешательства исследований и действующие вещества одобрений."""
    catalog = _catalog_russian_names()
    dossier_keys = {_normalize(name): molecule for molecule, names in DOSSIER_NAMES.items() for name in names}
    groups = {}
    for row in records:
        for raw in _molecule_names(row):
            name = _candidate_name(raw)
            if not name:
                continue
            key = _normalize(name)
            group = groups.setdefault(key, {"variants": Counter(), "studies": {}, "approvals": {}})
            group["variants"][name] += 1
            kind = "studies" if row["record_type"] == "trial" else "approvals"
            group[kind][(row["source"], row["record_id"])] = row
    candidates = []
    for key, group in groups.items():
        molecule = dossier_keys.get(key)
        candidates.append({
            "key": key, "name": _display_name(group["variants"]), "candidate_id": molecule,
            "russian_names": list(dict.fromkeys([DOSSIER_NAMES[molecule][0]] if molecule else catalog.get(key, []))),
            "code_name": bool(re.search(r"\d", key)),
            "studies": list(group["studies"].values()), "approvals": list(group["approvals"].values()),
        })
    return sorted(candidates, key=lambda item: (-len(item["studies"]), -len(item["approvals"]), item["key"]))


_LATIN = {"a": "а", "b": "б", "d": "д", "e": "е", "f": "ф", "g": "г", "i": "и", "j": "й", "k": "к", "l": "л",
          "m": "м", "n": "н", "o": "о", "p": "п", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в", "w": "в",
          "x": "кс", "z": "з"}
_PAIRS = {"ch": "х", "kh": "х", "ph": "ф", "th": "т"}


def _russian_spelling(word):
    """Похожее русское МНН для латинского слова — по буквам, как звучит."""
    out, index = [], 0
    while index < len(word):
        two = word[index:index + 2].lower()
        if two in _PAIRS:
            out.append(_PAIRS[two])
            index += 2
            continue
        letter = two[0]
        if letter == "c":
            out.append("ц" if two[1:] in ("e", "i", "y") else "к")
        elif letter == "e":
            out.append("э" if index == 0 else "е")
        elif letter == "s" and 0 < index < len(word) - 1 and word[index - 1].lower() in "aeiouy" \
                and two[1] in "aeiouy":
            out.append("з")   # между гласными: prednisone → преднизон
        elif letter == "h":
            out.append("х")
        elif letter == "y":
            out.append("и")
        elif letter == "q":
            out.append("к")
        else:
            out.append(_LATIN.get(letter, letter))
        index += 1
    spelled = "".join(out)
    return spelled[:-1] if spelled.endswith("е") else spelled


def _russian_guesses(name):
    """Русское написание латинского названия — догадка, а не справочник.

    ГРЛС ищет только по русскому написанию, поэтому без догадки молекула с латинским
    МНН остаётся «не подтверждена». Верно́й догадка считается только тогда, когда ГРЛС
    находит запись ровно с таким МНН; по догадке нельзя заключить «не зарегистрирован».
    """
    words = name.split()
    # Описательное название («Androgen receptor signaling inhibitor») не переводим — запрос будет пустым.
    generic = {word.lower() for word in words} & {
        "receptor", "inhibitor", "inhibitors", "activator", "agonist", "antagonist", "modulator", "signaling",
        "signalling", "vaccine", "therapy", "treatment"}
    if len(name) < 6 or generic or not all(re.fullmatch(r"[A-Za-z]{3,}", word) for word in words):
        return []
    return [" ".join(_russian_spelling(word) for word in words)]


def _registration_terms(candidate):
    """По каким названиям искать в ГРЛС: русское МНН из словаря или догадка; без русского — само название.

    Латинское МНН дополнительно не запрашивается: ГРЛС по нему ничего не находит.
    """
    russian = candidate["russian_names"][:1] or _russian_guesses(candidate["name"])
    return list(dict.fromkeys(russian or [candidate["name"]]))


def _registration(root, candidate, cache):
    """Проверка регистрации в РФ по ГРЛС для одного кандидата."""
    terms = _registration_terms(candidate)
    statuses, records = [], []
    for position, term in enumerate(terms, 1):
        if term not in cache:
            cache[term] = _collect(root / f"query-{position}", "ru_grls", term, {"details": False}, 10)
        rows, status = cache[term]
        statuses.append(status)
        records += [row for row in rows if row["record_type"] == "approval"]
    russian = {_normalize(term) for term in terms if re.search(r"[А-Яа-я]", term)}
    latin = {_normalize(term) for term in terms if term not in russian}
    found = []
    for row in records:
        extra = row["extra"]
        inn = _normalize(str(extra.get("inn") or ""))
        trade = _normalize(str(extra.get("trade_name") or row.get("title") or ""))
        # Русское МНН подтверждается только равенством с МНН записи, латинское — точным именем продукта.
        if inn in russian or trade in latin:
            found.append({"title": extra.get("trade_name") or row["title"], "url": row["url"], "inn": extra.get("inn")})
    if found:
        state = "registered"
    elif any(status["state"] == "failed" for status in statuses):
        state = "error"
    elif candidate["russian_names"]:
        state = "not_found"          # искали по русскому МНН из словаря проекта
    else:
        # Кодовое название или догадка о написании: отсутствие записи в ГРЛС ничего не доказывает —
        # препарат регистрируется под МНН или торговым именем, а не под кодом.
        state = "not_confirmed"
    return {"status": state, "label": REGISTRATION_LABELS[state], "sources": statuses, "searched": terms,
            "records": found}


def collect_dossier_registrations(report, root):
    """Дополняет уже подтверждённые совпадения ГРЛС подробными полями адаптера."""
    jobs = []
    for candidate in report.get("candidates") or []:
        market = candidate.get("market") or {}
        if market.get("status") != "registered" or candidate.get("card"):
            continue
        matching = {(record.get("url"), _normalize(record.get("inn") or "")) for record in market.get("records") or []}
        inns = sorted({inn for url, inn in matching if url and inn})
        if len(inns) == 1:
            jobs.append((candidate["name"], inns[0], matching))

    def collect(index, job):
        name, inn, matching = job
        records, status = _collect(root / f"details-{index}", "ru_grls", inn, {"details": True}, 3)
        details = [] if status["state"] not in {"ok", "partial"} else [
            {key: record["extra"].get(key) for key in ("dosage_forms", "production_stages", "substance_manufacturer",
                                                      "vital_essential")} | {"url": record["url"]}
            for record in records if (record.get("url"), _normalize(record["extra"].get("inn") or "")) in matching
        ]
        return name, {"state": status["state"], "records": details}

    with ThreadPoolExecutor(max_workers=2) as pool:
        return dict(pool.map(collect, range(len(jobs)), jobs))


def _active(patents, names):
    """Действующие патенты, в названии которых стоит название молекулы.

    Русские названия в патентах склоняются («абиратерона ацетата»), поэтому для
    кириллического имени допускается окончание до шести букв.
    """
    parts = [re.escape(name) + (r"[а-яё]{0,6}" if re.search(r"[а-я]", name) else "")
             for name in dict.fromkeys(_normalize(name) for name in names)]
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(parts) + r")(?!\w)")
    active = []
    for patent in patents:
        status = _normalize(str(patent.get("status_ru") or patent.get("status") or ""))
        titles = [_normalize(str(patent.get(key) or "")) for key in ("title", "title_en")]
        if patent["number_confirmed"] and status in ACTIVE_PATENT and any(pattern.search(title) for title in titles):
            active.append(patent)
    return active


def screening_status(candidate):
    """Отбор по реестрам для одного кандидата. Для молекулы с досье вердикт даёт карточка."""
    state = (candidate.get("market") or {}).get("status", "skipped")
    if state == "not_confirmed":
        return "unconfirmed"
    if state != "not_found":
        return state
    if not candidate.get("checked_patents"):
        return "patent_review"
    if candidate.get("active_patents"):
        return "active_patents"
    covered = any(item["id"] == "ru_eapo" and item["state"] == "ok" for item in candidate.get("patent_sources") or [])
    return "cleared" if covered else "patent_review"


def _in_window(row, start, end):
    return any(start.isoformat() <= day <= end.isoformat() for day in event_days(row["dates"]))


def _interventional(row):
    """Исследование с вмешательством. Наблюдательные работы (опросы, биобанки) радар кандидатов не берёт."""
    kind = (row.get("extra") or {}).get("study_type")
    return kind is None or str(kind).upper() == "INTERVENTIONAL"


def _record_summary(row):
    days = [day for day in event_days(row["dates"]) if day]
    return {"source": row["source"], "id": row["record_id"], "title": row["title"], "url": row["url"],
            "date": max(days, default=""), "phase": (row.get("extra") or {}).get("phase"), "kind": row["record_type"]}


def report_filename(*parts):
    """Имя файла отчёта из частей — без символов, запрещённых в Windows."""
    clean = [re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", str(part)).strip() for part in parts]
    return "_".join(part for part in clean if part)[:180] + ".xlsx"


def _copy_report(source, reports_dir, name):
    """Копия отчёта в папке отчётов; при повторе в тот же день добавляется время."""
    if not reports_dir:
        return name
    target_dir = Path(reports_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / name
    if target.exists():
        target = target_dir / f"{Path(name).stem} ({datetime.now():%H%M}).xlsx"
    shutil.copyfile(source, target)
    return target.name


def _save_report(root, result, data_root, excel_path, reports_dir):
    """Excel — в хранилище программы и в папку отчётов; отчёт — на диск."""
    if excel_path:
        result["excel_name"] = _copy_report(excel_path, reports_dir, result["excel_name"])
    root.mkdir(parents=True, exist_ok=True)
    (root / "report.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")


def _dossier_card(molecule, data_root, reports_dir, today):
    """Карточка препарата по досье: в отчёт идут те же данные, что уходят в Excel."""
    from src.molecule_card import scorecard
    from src.molecule_card.card import BLOCK_TITLES, MOLECULE_RULES

    dossier = json.loads((DOSSIERS / f"{molecule}.json").read_text(encoding="utf-8"))
    card = build_card(dossier, today=today)
    card.update(dossier_as_of=dossier.get("as_of"), note=dossier.get("note"))
    # Справочник правил — как листы «Исследования» и «Оценка молекулы» в Excel.
    card["block_titles"] = list(BLOCK_TITLES)
    card["reference"] = {
        "blocks": scorecard.BLOCKS, "weights": scorecard.WEIGHTS,
        "conditions": {code: name for block in scorecard.CONDITIONS.values() for code, name in block},
        "rules": scorecard.RULES,
        "molecule_rules": {code: list(rule) for code, rule in MOLECULE_RULES.items()},
    }
    card["file"] = f"{uuid.uuid4().hex}.xlsx"
    path = data_root / "cards" / card["file"]
    path.parent.mkdir(parents=True, exist_ok=True)
    write_xlsx(card, path)
    card["file_name"] = _copy_report(path, reports_dir,
                                     report_filename("Карточка", dossier["molecule"]["inn"], today.isoformat()))
    return card


def refresh_saved_dossier(card, molecule):
    """Пересчитать ранее сохранённую карточку из той же версии исходного досье."""
    if not card or "assessment" in card or not isinstance(molecule, str) or molecule not in DOSSIER_NAMES:
        return card
    revision = card.get("dossier_as_of")
    if not revision:
        return card
    try:
        today = date.fromisoformat(card.get("as_of") or revision)
        dossier = json.loads((DOSSIERS / f"{molecule}.json").read_text(encoding="utf-8"))
    except (OSError, TypeError, ValueError):
        return card
    if dossier.get("as_of") != revision or dossier["molecule"].get("inn") != (card.get("molecule") or {}).get("inn"):
        return card
    return {**card, **build_card(dossier, today=today)}


def dossiers():
    """Молекулы с готовым досье — для страницы приложения."""
    items = []
    for path in sorted(DOSSIERS.glob("*.json")):
        dossier = json.loads(path.read_text(encoding="utf-8"))
        items.append({"id": path.stem, **dossier["molecule"], "as_of": dossier.get("as_of")})
    return sorted(items, key=lambda item: item["inn"])


def areas():
    """Области для подсказки в форме: РПЖ и базовые сферы скилла."""
    return [PROSTATE["ru"].capitalize(), *(sphere["ru"] for sphere in SPHERES)]


def prune_runs(data_root, keep_days=KEEP_DAYS):
    """Сырьё старых прогонов удаляется, отчёт и проверенные ссылки остаются."""
    removed, cutoff = 0, datetime.now() - timedelta(days=keep_days)
    for run_dir in (data_root / "runs").glob("*"):
        if not run_dir.is_dir():
            continue
        report = run_dir / "report.json"
        finished = datetime.fromtimestamp((report if report.is_file() else run_dir).stat().st_mtime)
        if finished >= cutoff:
            continue
        if not report.is_file():
            shutil.rmtree(run_dir, ignore_errors=True)   # прогон без отчёта не завершился
            continue
        for path in run_dir.iterdir():
            if path.name in {"report.json", "evidence.json", "evidence.tmp"}:
                continue
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed += 1
    return removed


def write_area_excel(report, path):
    """Сводка поиска по области: шорт-лист, кандидаты, исследования, патенты, источники."""
    candidates = [{**candidate, "card": refresh_saved_dossier(candidate.get("card"), candidate.get("candidate_id"))}
                  for candidate in report.get("candidates") or []]
    report = add_preliminary_cards({**report, "candidates": candidates})
    ranking = ranking_rows(report)
    workbook = Workbook()
    workbook.remove(workbook.active)

    def sheet(title, columns, rows, widths, *, start=1):
        ws = workbook.create_sheet(title)
        for column, value in enumerate(columns, 1):
            ws.cell(start, column, value)
        for values in rows:
            ws.append([value.replace("\x00", "")[:32767] if isinstance(value, str) else value for value in values])
            for cell in ws[ws.max_row]:
                if cell.data_type == "f":   # текст, начинающийся с «=», не должен стать формулой
                    cell.data_type = "s"
        style_table(ws, widths, headers=(start,), start=start, freeze=f"B{start + 1}", filters=True)
        return ws

    rank_sheet = sheet("Рейтинг", ["Место в отборе", "Кандидат", "Решение по отбору", "Приоритет проверки (из 10)",
                                     "Балл разработки", "Критерии разработки",
                                     "Исследований", "Публикаций PubMed", "Регистрация в РФ",
                                     "Уровень результата", "Опубликованный клинический результат", "Основное название",
                                     "Фаза", "Безопасность", "Экономика", "Балл разработки при базовом сценарии"],
        ([row["place"], row["title"], row["text"], row["priority"]["total"], row["total"],
          f'{row["evaluated"]} из 12' if row["evaluated"] is not None else "—",
          len(candidate.get("studies") or []), row["publications"], (candidate.get("market") or {}).get("label"),
          result.get("label"), result.get("detail"), row["alias_of"],
          row["clinical"].get("phase", {}).get("phase"), row["clinical"].get("safety", {}).get("detail"),
          row["economic_status"], row["scenario_total"]]
         for row in ranking for candidate in [candidates[row["index"]]]
         for result in [row["clinical"].get("result", {})]),
        [13, 37, 40, 20, 15, 21, 14, 16, 43, 27, 60, 31, 11, 55, 33, 25], start=4)
    for row_number, row in enumerate(ranking, 5):
        for column, key in ((11, "result"), (13, "phase"), (14, "safety")):
            if (url := row["clinical"].get(key, {}).get("url")) and url.startswith(("http://", "https://")):
                rank_sheet.cell(row_number, column).hyperlink = url
    last_column = rank_sheet.max_column
    band(rank_sheet, 1, 1, last_column, "Рейтинг лекарственных кандидатов", color=TEAL, size=16)
    band(rank_sheet, 2, 1, last_column, report.get("area") or "Прогон радара", color=PALE, text_color=LABEL)
    band(rank_sheet, 3, 1, last_column,
         f'{report.get("start") or "—"} — {report.get("end") or "—"}. '
         "Место присваивается кандидатам, прошедшим отбор к разработке. "
         f"Для рекомендации нужно от +{RECOMMEND_MIN} баллов, от {MIN_ASSESSED_CRITERIA} оценённых критериев "
         "и допуск по ГРЛС и патентам.", color=PALE, text_color=LABEL)
    decisions = {id(candidates[item["index"]]): item["text"] for item in ranking}

    def row(candidate):
        market = candidate.get("market") or {}
        patents = candidate.get("active_patents") or []
        studies = candidate.get("studies") or []
        searched = ", ".join(market.get("searched") or [])
        registration = market.get("label") or "Не проверялась"
        if searched:
            registration += f" (искали: {searched})"
        return [candidate["name"], SCREENING.get(candidate.get("screening"), ("Не проверялся", 99))[0], len(studies),
                ", ".join(sorted({study["source"] for study in studies if study.get("source")})),
                registration, len(patents), ", ".join(patent["number"] for patent in patents[:10]),
                decisions[id(candidate)]]

    columns = ["Молекула", "Статус", "Исследований", "Реестры исследований", "Регистрация в РФ",
               "Действующих патентов", "Номера", "Карточка"]
    ordered = sorted(candidates, key=lambda item: (SCREENING.get(item.get("screening"), ("", 99))[1], -len(item.get("studies") or [])))
    widths = [35, 40, 16, 27, 52, 18, 30, 42]
    shortlist = [(item["place"], candidates[item["index"]]) for item in ranking if item["shortlisted"]]
    sheet("Шорт-лист", ["Место", *columns],
          ([place, *row(candidate)] for place, candidate in shortlist), [10, *widths])
    sheet("Кандидаты", columns, (row(candidate) for candidate in ordered), widths)
    sheet("Исследования", ["Источник", "Номер", "Название", "Дата", "Фаза", "Кандидаты"],
          ([study["source"], study["id"], study["title"], study["date"], study["phase"],
            ", ".join(study.get("candidates", []))] for study in report["studies"]), [25, 21, 63, 16, 17, 44])
    sheet("Патентные документы", ["Молекула", "Реестр", "Номер", "Название", "Статус", "Статус РФ",
                                  "Действует до", "Территория", "Ссылка"],
          ([candidate["name"], patent["source"], patent["number"], patent["title"], patent["status"],
            patent["status_ru"], patent["validity_end"], patent["territory"], patent["url"]]
           for candidate in ordered for patent in candidate.get("patents") or []),
          [31, 19, 20, 54, 18, 20, 16, 15, 54])
    sheet("Источники", ["Источник", "Страна", "Статус", "Записей", "Примечания"],
          ([item["source"], item["country"], item["state"], item["records"],
            " · ".join(item["errors"] + item["notes"])] for item in report["sources"]), [24, 17, 18, 12, 72])
    if not hasattr(path, "write"):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    workbook.save(path)
    return [candidate["name"] for _, candidate in shortlist]


def _area_terms(area):
    normalized = _normalize(area)
    if normalized in {_normalize(value) for value in PROSTATE.values()} | {"рпж", "prostate"}:
        return PROSTATE
    for sphere in SPHERES:
        terms = sphere["terms"]
        if normalized in {_normalize(value) for value in (sphere["ru"], sphere["id"], *terms.values())}:
            return terms
    return {"en": area, "ru": area, "zh": area, "ja": area}


def _registration_coverage(candidates):
    """Итог по ГРЛС за прогон: сколько кандидатов проверено и у скольких регистрация есть."""
    checked = [candidate["market"] for candidate in candidates
               if candidate.get("market") and candidate["market"]["status"] != "skipped"]
    states = {item["status"] for item in checked}
    state = "ok" if "error" not in states else ("failed" if not states - {"error"} else "partial")
    return _source_status("ru_grls", state, sum(1 for item in checked if item["status"] == "registered"),
                          notes=[f"проверено кандидатов: {len(checked)}; сайт ищет по названию препарата, "
                                 "поэтому в поиск по области источник не входит"])


def _patent_coverage(candidates):
    """Охват патентных источников за прогон — из проверок всех кандидатов."""
    merged = []
    for source in ("ru_eapo", "ru_rospatent", "ru_google_patents", "ru_fips"):
        statuses = [item for candidate in candidates for item in candidate.get("patent_sources") or []
                    if item["id"] == source]
        if not statuses:
            merged.append(_source_status(source, "skipped", notes=["Поиск не запускался: нет кандидатов для проверки"]))
            continue
        merged.append(_source_status(source, _merged_state(item["state"] for item in statuses),
                                     sum(item["records"] for item in statuses),
                                     [error for item in statuses for error in item["errors"]],
                                     [note for item in statuses for note in item["notes"]]))
    return merged


def _run_folder(data_root):
    prune_runs(data_root)
    run_id = uuid.uuid4().hex
    return run_id, datetime.now().isoformat(timespec="seconds"), data_root / "runs" / run_id


def validate_area(area):
    if not isinstance(area, str) or not re.fullmatch(r"[\w \-]{2,100}", area.strip()):
        raise ValueError("Введите область исследования, например «Рак предстательной железы».")
    return area.strip()


def area_period(payload):
    start, end = (_read_date(payload.get(key)) for key in ("start", "end"))
    if start > end:
        raise ValueError("Начало периода должно предшествовать концу или совпадать с ним.")
    return start, end


def discover(payload, data_root, reports_dir=None, progress=None):
    """Поиск по области за период: реестры → кандидаты → ГРЛС и патенты → карточки."""
    progress = progress or Progress()
    area = validate_area(payload.get("area"))
    start, end = area_period(payload)
    load_dotenv(ROOT / "data")
    terms, today = _area_terms(area), date.today()
    run_id, created, root = _run_folder(data_root)
    progress.stage(f"Собираем реестры по области «{area}»")
    records, statuses = _scan(root / "area", data_root, terms["en"], start, end, translations=terms, progress=progress)
    window = [row for row in records if _in_window(row, start, end)]
    trials = [row for row in window if row["record_type"] == "trial"]
    # Наблюдательные работы и исследования без лекарственного вмешательства (скрининг, опросы,
    # устройства) радар кандидатов не берёт.
    studies = [row for row in trials if _interventional(row) and _molecule_names(row)]
    candidates = _area_candidates([row for row in window if row["record_type"] != "trial"] + studies)
    display = {candidate["key"]: candidate["name"] for candidate in candidates}
    link = {(row["source"], row["record_id"]): _linked_names(row, display) for row in studies}
    checked, cache = candidates[:REGISTRATION_LIMIT], {}
    for index, candidate in enumerate(checked, 1):
        progress.stage(f"Проверяем регистрацию в РФ: {candidate['name']} ({index} из {len(checked)})")
        candidate["market"] = _registration(root / f"registration-{index}", candidate, cache)
    for candidate in candidates[len(checked):]:
        candidate["market"] = {"status": "skipped", "label": REGISTRATION_LABELS["skipped"],
                               "sources": [], "searched": [], "records": []}
    # Патенты ищутся у всех, у кого регистрации не найдено: сначала с подтверждённым отсутствием.
    pending = sorted((candidate for candidate in checked
                      if candidate["market"]["status"] in {"not_found", "not_confirmed"}),
                     key=lambda item: item["market"]["status"] != "not_found")
    for index, candidate in enumerate(pending[:PATENT_LIMIT], 1):
        progress.stage(f"Патенты: {candidate['name']} ({index} из {min(len(pending), PATENT_LIMIT)})")
        names = [candidate["name"], *candidate["russian_names"]]
        if candidate["candidate_id"]:
            names += [name for name in DOSSIER_NAMES[candidate["candidate_id"]] if name not in names]
        candidate["patents"], candidate["patent_sources"] = _patents_for(root / f"patents-{index}", names)
        candidate["active_patents"] = _active(candidate["patents"], names)
        candidate["checked_patents"] = True
        for item in candidate["patent_sources"]:
            progress.source(item)
    for candidate in candidates:
        candidate["screening"] = screening_status(candidate)
        candidate["screening_label"] = SCREENING[candidate["screening"]][0]
        candidate["card"] = _dossier_card(candidate["candidate_id"], data_root, reports_dir, today) \
            if candidate["candidate_id"] else None
        candidate["studies"] = [dict(_record_summary(row), candidates=link[(row["source"], row["record_id"])])
                                for row in candidate["studies"]]
        candidate["approvals"] = [_record_summary(row) for row in candidate["approvals"]]
        candidate.setdefault("patents", [])
        candidate.setdefault("active_patents", [])
        candidate.setdefault("patent_sources", [])
        candidate.setdefault("checked_patents", False)
    candidates.sort(key=lambda item: (SCREENING[item["screening"]][1], -len(item["studies"]), item["key"]))
    result = {
        "id": run_id, "created": created, "mode": "area", "area": area,
        "start": start.isoformat(), "end": end.isoformat(), "fetched": len(records),
        "trials_skipped": len(trials) - len(studies),
        "sources": statuses + [_registration_coverage(candidates)] + _patent_coverage(candidates),
        "candidates": candidates,
        "limits": {"registration": REGISTRATION_LIMIT, "patents": PATENT_LIMIT},
        "studies": [dict(_record_summary(row), candidates=link[(row["source"], row["record_id"])]) for row in studies],
        "other_records": [_record_summary(row) for row in window if row["record_type"] not in {"trial", "patent"}],
        "excel": run_id + ".xlsx",
        "excel_name": report_filename("Радар", area, start.isoformat(), end.isoformat()),
    }
    excel_path = data_root / "cards" / result["excel"]
    result["shortlist"] = write_area_excel(result, excel_path)
    _save_report(root, result, data_root, excel_path, reports_dir)
    return result


def search(payload, data_root, reports_dir=None, progress=None):
    """Поиск по одной молекуле с досье: свежие исследования за период, патенты и карточка."""
    progress = progress or Progress()
    molecule = payload.get("molecule")
    if molecule not in DOSSIER_NAMES:
        raise ValueError("Карточка считается только для молекул с подготовленным досье.")
    start, end = (_read_date(payload.get(key)) for key in ("start", "end"))
    if start > end:
        raise ValueError("Начало периода должно предшествовать концу или совпадать с ним.")
    load_dotenv(ROOT / "data")
    names = DOSSIER_NAMES[molecule]
    latin = next(name for name in names if re.fullmatch(r"[A-Za-z ]+", name))
    run_id, created, root = _run_folder(data_root)
    progress.stage(f"Собираем реестры по молекуле «{names[0]}»")
    records, statuses = _scan(root / "area", data_root, latin, start, end,
                              translations={"en": latin, "ru": names[0]}, progress=progress)
    aliases = {_normalize(name) for name in names}
    window = [row for row in records if _in_window(row, start, end)]
    studies = [row for row in window if row["record_type"] == "trial" and _interventional(row)
               and aliases & {_normalize(name) for name in map(_candidate_name, _molecule_names(row)) if name}]
    progress.stage("Патенты по молекуле")
    patents, patent_sources = _patents_for(root / "patents", [latin, names[0]])
    for item in patent_sources:
        progress.source(item)
    card = _dossier_card(molecule, data_root, reports_dir, date.today())
    result = {
        "id": run_id, "created": created, "mode": "molecule", "molecule": molecule, "name": names[0],
        "title": card["molecule"].get("title") or names[0], "start": start.isoformat(), "end": end.isoformat(),
        "fetched": len(records), "sources": statuses,
        "studies": [_record_summary(row) for row in studies], "patent_hits": patents,
        "active_patent_hits": _active(patents, names), "patent_sources": patent_sources,
        "card": card, "card_file": card["file"], "shortlist": [], "limits": {},
        "other_records": [_record_summary(row) for row in window if row["record_type"] != "trial"],
    }
    _save_report(root, result, data_root, None, reports_dir)
    return result
