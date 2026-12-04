"""Карточка препарата из 17 пунктов по досье молекулы и таблица её исследований.

Досье — JSON: молекула, значения по пунктам (у каждого значение, источник и пометка
«допущение»), патенты, рынок и исследования. Чего в досье нет, попадает в карточку
как «Не указано».
"""
from __future__ import annotations

from datetime import date

from . import economics, scorecard

NOT_STATED = scorecard.NOT_STATED
ASSUMPTION = "допущение"
RETENTION_HORIZON = 60  # месяцев удержания в расчёте пула
WAIT_MINUS, WAIT_STOP = 4, 7  # годы ожидания патента: минус и стоп-фактор
SALES_STRONG, SALES_WEAK = 300_000_000, 100_000_000
MIN_PRICES = 5  # меньше столько цен — медиану не считаем
ITEM_ORDER = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12",
              "13", "14а", "14б", "14в", "15", "16", "17"]
BLOCK_SIZES = (3, 3, 6, 6, 1)
BLOCK_TITLES = ("1–3. Механизм, эффективность, конкуренты", "4–6. Особенности производства в России",
                "7–12. Воронка пациентов (РФ)", "13–16. Цена, статусы, каналы, продажи, жизненный цикл",
                "17. Итоговое заключение")
MOLECULE_RULES = {
    "composition": ("Состав молекулы и препарата известен", "известен", "не раскрыт"),
    "patent": ("Блокирующий патент", "патента нет; ждать 1–3 года — 0", "4–6 лет — минус; 7 и больше — стоп"),
    "substance": ("Доступность субстанции", "рисков нет", "есть риск"),
    "formulation": ("Формуляция", "обычная", "сложная"),
    "production": ("Особенности производства", "нет", "есть"),
    "efficacy": ("Эффективность", "превосходство подтверждено по ОС", "не подтверждено"),
    "competitors": ("Конкуренты с тем же МНН", "нет", "есть"),
    "pool": ("Пул пациентов", "не орфанный", "орфанный"),
    "orphan_list": ("Орфанный перечень", "включена", "не включена"),
    "zhnvlp": ("ЖНВЛП", "включена", "не включена или «со временем»"),
    "sales": ("Базовые пиковые продажи", "300 млн RUB и больше", "меньше 100 млн RUB"),
    "sources": ("Проверенность источников", "все значения по источникам", "есть без источника"),
}
# Фразы для итогового заключения: (когда плюс, когда минус).
PHRASES = {
    "composition": ("состав известен", "состав не раскрыт"),
    "patent": ("блокирующего патента нет", "блокирующий патент: ждать 4 года и больше"),
    "substance": ("субстанция доступна, рисков не найдено", "есть риск по субстанции"),
    "formulation": ("формуляция обычная", "формуляция сложная"),
    "production": ("особенностей производства нет", "есть особенности производства"),
    "efficacy": ("эффективность подтверждена по ОС", "эффективность не подтверждена по ОС"),
    "competitors": ("конкурентов с тем же МНН нет", "конкуренты с тем же МНН есть"),
    "pool": ("пул не орфанный", "пул орфанный"),
    "orphan_list": ("молекула в орфанном перечне", "в орфанном перечне нет"),
    "zhnvlp": ("молекула в ЖНВЛП", "в ЖНВЛП нет"),
    "sales": ("базовые продажи 300 млн RUB и больше", "базовые продажи меньше 100 млн RUB"),
    "sources": ("все значения по источникам", "есть значения без источника"),
}


def fmt_num(value, digits=0):
    """Число в русской записи: пробел — разряды, запятая — десятичный разделитель."""
    return f"{value:,.{digits}f}".replace(",", " ").replace(".", ",")


def fmt_mln(value_rub, digits=1):
    return fmt_num(value_rub / 1e6, digits) + " млн RUB"


def fmt_pct(share):
    return fmt_num(share * 100, 1).replace(",0", "") + " %"


def block_of(number):
    """Номер блока карточки (1–5) по номеру пункта."""
    position = ITEM_ORDER.index(number)
    passed = 0
    for index, size in enumerate(BLOCK_SIZES, 1):
        if position < passed + size:
            return index
        passed += size
    raise ValueError("неизвестный номер пункта: " + number)


def patent_summary(patents, generics_registered=None):
    """Что блокирует выход дженерика.

    Патент на субстанцию блокирует всегда. Патент на формуляцию блокирует, пока на
    рынке нет дженериков с этим МНН (нет свидетельства, что вход свободен); патенты на
    применение не блокируют. Возвращает группы патентов и самый поздний год окончания
    среди блокирующих.
    """
    active = [p for p in patents if p.get("status") == "active"]
    groups = {kind: [p for p in active if p.get("kind") == kind] for kind in ("substance", "formulation", "use")}
    blocking = groups["substance"] + (groups["formulation"] if not generics_registered else [])
    until = max((int(p["validity_end"][:4]) for p in blocking), default=None)
    groups.update(blocking=blocking, until=until)
    return groups


def _latest(patents):
    return max((int(p["validity_end"][:4]) for p in patents), default=None)


def patent_text(patents, generics_registered):
    """Формулировка строки «Патент» для карточки."""
    risk = []
    if patents["formulation"]:
        risk.append("на формуляцию — до {} г.".format(_latest(patents["formulation"])))
    if patents["use"]:
        risk.append("на применение — до {} г.".format(_latest(patents["use"])))
    risk_text = " Риск: действующие патенты " + ", ".join(risk) if risk else ""
    if patents["substance"]:
        return "действует патент на субстанцию — до {} г.{}".format(_latest(patents["substance"]), risk_text)
    if generics_registered:
        return ("патентов на субстанцию не найдено, дженерики в РФ зарегистрированы — субстанция свободна."
                + risk_text)
    if patents["formulation"]:
        return ("патентов на субстанцию не найдено; патенты на формуляцию считаются блокирующими, пока на "
                "рынке нет дженериков, — до {} г.{}".format(_latest(patents["formulation"]), risk_text))
    return "действующих патентов не найдено" + risk_text


def launch_year(patent_until, readiness, lag):
    """Старт продаж: не раньше окончания патента с лагом и не раньше готовности дженерика."""
    known = [year for year in (patent_until + lag if patent_until is not None else None, readiness)
             if year is not None]
    return max(known) if known else None


def verdict(total, patent_stop):
    if patent_stop:
        return "не включать"
    if total >= 4:
        return "рекомендовать к разработке"
    return "условно, нишевый потенциал" if total >= 0 else "не включать"


def build_card(dossier, today=None):
    """Карточка по досье: шапка, 17 пунктов, оценка молекулы и таблица исследований."""
    today = today or (date.fromisoformat(dossier["as_of"]) if dossier.get("as_of") else date.today())
    values, market = dossier.get("values") or {}, dossier.get("market") or {}
    used, rows, scores = [], [], []

    def take(key):
        entry = values.get(key) or {}
        used.append(entry)
        return entry

    def add(number, label, value, source=None):
        rows.append({"number": number, "label": label, "block": block_of(number),
                     "value": NOT_STATED if value is None else value,
                     "source": (NOT_STATED if not source else source) if value is not None else ""})

    def scored(code, value, basis):
        scores.append({"code": code, "title": MOLECULE_RULES[code][0], "score": value,
                       "basis": basis or NOT_STATED})

    def statement(key):
        entry = take(key)
        value = entry.get("text", entry.get("value"))
        return (value if value is not None else NOT_STATED), _source(entry)

    # Шапка: патент и старт продаж.
    competitors = market.get("same_inn_competitors")
    patents = patent_summary(dossier.get("patents") or [], bool(competitors))
    lag = take("patent_lag_years").get("value") or 0
    readiness = take("readiness_year").get("value")
    launch = launch_year(patents["until"], readiness, lag)
    wait = patents["until"] - today.year if patents["until"] is not None else 0
    patent_line = patent_text(patents, bool(competitors))
    patent_source = "; ".join(sorted({p["source"] for p in patents["blocking"] + patents["formulation"]
                                      + patents["use"] if p.get("source")})) \
        or (dossier.get("patents_source") or NOT_STATED)

    # Исследования.
    studies = dossier.get("studies") or []
    ranked = scorecard.rank(studies, dossier.get("target_line"), today)
    in_target = [row["study"] for row in ranked if dossier.get("target_line")
                 and row["study"].get("line") == dossier["target_line"]]
    lead = in_target[0] if in_target else (ranked[0]["study"] if ranked else None)

    # Экономика: пул, доля, упаковки, цена.
    new_per_year = take("new_patients_per_year").get("value")
    pack_entry = take("pack")
    pack = pack_entry.get("value") or {}
    price_entry = take("price")
    price = price_entry.get("value") or {}
    packs_year = None
    if all(pack.get(key) is not None for key in ("dose_mg_day", "unit_mg", "units_per_pack")):
        packs_year = economics.packs_per_year(pack["dose_mg_day"], pack["unit_mg"], pack["units_per_pack"])
    fair, prices = None, price.get("pack_prices_rub") or []
    discount = price.get("discount", economics.DEFAULT_DISCOUNT)
    if len(prices) >= MIN_PRICES:
        fair = economics.fair_price(prices, discount)
    duration = ((lead or {}).get("regimen") or {}).get("duration_months")
    retention = economics.geometric_retention(duration, RETENTION_HORIZON) if duration else None
    pool = None
    if new_per_year is not None and retention:
        pool = economics.peak_patients(new_per_year, retention)
    share_entry = take("share")
    share, share_basis = share_entry.get("value"), _source(share_entry)
    if share is None and competitors is not None:
        share = 1 / (1 + competitors)
        share_basis = "расчёт: 1 / (1 + число конкурентов с тем же МНН)"
    ours = pool * share if pool is not None and share is not None else None
    packs_peak = ours * packs_year if ours is not None and packs_year is not None else None
    sales = None
    if pool is not None and share is not None and packs_year is not None and fair is not None:
        sales = economics.sales_range(pool, share, packs_year, fair)
    lifecycle = take("lifecycle").get("value") or {}
    environment = None
    if competitors is not None:
        environment = "{} препаратов с тем же МНН (всего в ГРЛС — {}), держателей РУ — {}".format(
            competitors, market.get("registrations", NOT_STATED), market.get("holders", NOT_STATED))

    # 1–3. Механизм, эффективность, конкуренты.
    moa, moa_source = statement("moa")
    add("1", "Преимущество МоД", moa, moa_source)
    efficacy_entry = take("efficacy")
    efficacy = efficacy_entry.get("text")
    if efficacy is None and lead is not None:
        efficacy = "Опорное — {}: {}. {}.".format(lead.get("id"), lead.get("population") or "", effect(lead))
        others = ["{} — {}".format(row["study"].get("id"), effect(row["study"]))
                  for row in ranked if row["study"] is not lead]
        if others:
            efficacy += " Другие линии: " + "; ".join(others) + "."
    efficacy_source = efficacy_entry.get("source") or "; ".join(
        "PubMed PMID {}".format((s.get("publication") or {}).get("pmid")) for s in studies
        if (s.get("publication") or {}).get("pmid")) or NOT_STATED
    add("2", "Преимущество эффективности", efficacy, efficacy_source)
    developers, developers_source = statement("developers")
    add("3", "Конкуренты / разработчики", _join(developers, environment),
        _join(developers_source, market.get("source")))
    confirmed = efficacy_entry.get("confirmed")
    if confirmed is None:
        confirmed = (1 if ranked[0]["scores"]["B1"] == 1 else -1) if ranked else 0
    else:
        confirmed = 1 if confirmed is True else -1
    scored("efficacy", confirmed, efficacy_source)

    # 4–6. Особенности производства в России.
    substance_entry = take("substance")
    add("4", "Доступность субстанции", substance_entry.get("text"), _source(substance_entry))
    scored("substance", _invert(substance_entry.get("risk")), substance_entry.get("source"))
    formulation_entry = take("formulation")
    add("5", "Особенности формуляции", formulation_entry.get("text"), _source(formulation_entry))
    scored("formulation", _invert(formulation_entry.get("complex")), formulation_entry.get("source"))
    production_entry = take("production")
    add("6", "Особенности производства", production_entry.get("text") or NOT_STATED, _source(production_entry))
    scored("production", _invert(production_entry.get("features")), production_entry.get("source"))

    # 7–12. Воронка пациентов.
    incidence_source = _source(values.get("new_patients_per_year") or {})
    if pool is None:
        add("7", "Пул пациентов нозологии (молекула), пик", None, incidence_source)
    else:
        add("7", "Пул пациентов нозологии (молекула), пик", "{} чел.".format(fmt_num(pool)),
            "расчёт: {} новых в год × {:.1f} лет на терапии (удержание экспоненциальное по медиане {} мес.); "
            "{}".format(fmt_num(new_per_year), sum(retention) / 12, fmt_num(duration, 1), incidence_source))
    shares_entry = take("competitor_shares")
    add("8", "Расчётное конкурентное окружение", _join(environment, shares_entry.get("text")),
        _join(market.get("source"), shares_entry.get("source")))
    scored("competitors", -1 if competitors else (1 if competitors == 0 else 0), market.get("source"))
    add("9", "Доля нашего лиценз. дженерика (пик, базовый)", None if share is None else fmt_pct(share), share_basis)
    add("10", "Наши пациенты на пике (базовый)", None if ours is None else "{} чел.".format(fmt_num(ours)),
        "расчёт: п. 7 × п. 9")
    packs_basis = None
    if packs_year is not None:
        packs_basis = "расчёт: 365 × {} мг / ({} мг × {} в упаковке); {}".format(
            pack["dose_mg_day"], pack["unit_mg"], pack["units_per_pack"], _source(pack_entry))
    add("11", "Упаковок на пациента в год", None if packs_year is None else fmt_num(packs_year, 2), packs_basis)
    add("12", "Упаковок в год на пике (базовый)", None if packs_peak is None else fmt_num(packs_peak) + " уп.",
        "расчёт: п. 10 × п. 11")
    pool_orphan_entry = take("pool_orphan")
    scored("pool", _invert(pool_orphan_entry.get("value")), pool_orphan_entry.get("source"))

    # 13–16. Цена, статусы, каналы, продажи, жизненный цикл.
    price_text = None
    if fair is not None:
        price_text = "{} RUB/уп. (медиана {} цен: {}–{}; скидка {} %)".format(
            fmt_num(fair), len(prices), fmt_num(min(prices)), fmt_num(max(prices)), fmt_num(discount * 100))
    price_source = _source(price_entry)
    if prices and fair is None:
        price_source += "; цен меньше {} — медиана не считается".format(MIN_PRICES)
    add("13", "Справедливая цена (дженерик), RUB/уп.", price_text, price_source)
    orphan_entry = take("orphan_list")
    add("14а", "Орфанный перечень", _yes_no(orphan_entry.get("value")), _source(orphan_entry))
    scored("orphan_list", 1 if orphan_entry.get("value") is True else 0, _source(orphan_entry))
    zhnvlp_entry = take("zhnvlp")
    add("14б", "ЖНВЛП", _yes_no(zhnvlp_entry.get("value")), _source(zhnvlp_entry))
    scored("zhnvlp", 1 if zhnvlp_entry.get("value") is True else 0, _source(zhnvlp_entry))
    channels, channels_source = statement("channels")
    add("14в", "Каналы закупок", channels, channels_source)
    add("15", "Диапазон пиковых продаж, млн RUB", None if sales is None else "{} – {} – {} (пессим./базовый/оптим.)".format(
        *[fmt_num(sales[name] / 1e6, 1).replace(",0", "") for name in ("pessimistic", "base", "optimistic")]),
        "расчёт: п. 7 × п. 9 × п. 11 × п. 13; сценарии — доля ×0,5 / ×1 / ×1,5, цена ×0,8 / ×1 / ×1,2")
    ramp = economics.ramp_years(duration) if duration else None
    life_text = None
    if ramp is not None and lifecycle:
        life_text = "Вывод ≈ {} г. → плато {} г. → снижение ≈ {} %/год".format(
            fmt_num(ramp, 1), lifecycle.get("plateau_years", NOT_STATED),
            fmt_num(lifecycle.get("decline_annual", 0) * 100, 1))
    add("16", "Жизненный цикл", life_text, "вывод — расчёт по медиане PFS опорного исследования; плато и "
        "снижение — {}".format(_source(values.get("lifecycle") or {})))
    base_sales = sales["base"] if sales else None
    scored("sales", 0 if base_sales is None else (1 if base_sales >= SALES_STRONG else (
        -1 if base_sales < SALES_WEAK else 0)), "п. 15, базовый сценарий")

    # Оценка молекулы.
    composition_entry = take("composition_known")
    scored("composition", _sign(composition_entry.get("value")), _source(composition_entry))
    scored("patent", 1 if patents["until"] is None else (-1 if wait >= WAIT_MINUS else 0),
           "блокирующих патентов нет; " + patent_source if patents["until"] is None
           else "срок ожидания {} лет; {}".format(wait, patent_source))
    filled = [entry for entry in used if entry.get("value", entry.get("text")) not in (None, NOT_STATED)]
    assumptions = [entry for entry in filled if entry.get("assumption")]
    unverified = [entry for entry in filled if not entry.get("source") and not entry.get("assumption")]
    scored("sources", -1 if unverified else (0 if assumptions else 1),
           "по источникам {}, с пометкой «допущение» {}, без источника {}".format(
               len(filled) - len(assumptions) - len(unverified), len(assumptions), len(unverified)))
    total = sum(item["score"] for item in scores)
    stop = patents["until"] is not None and wait >= WAIT_STOP
    decision = verdict(total, stop)
    if stop:
        decision += ": патент до {} г., ожидание {} лет".format(patents["until"], wait)
    plus = [PHRASES[item["code"]][0] for item in scores if item["score"] > 0]
    minus = [PHRASES[item["code"]][1] for item in scores if item["score"] < 0]
    not_stated = sum(1 for row in rows if row["value"] == NOT_STATED)
    add("17", "Итоговое заключение",
        "Плюсы: {}. Минусы: {}. Сумма {}. Рекомендация — {}. Значений по источникам {}, с пометкой "
        "«допущение» {}, не указано {}.".format(
            ", ".join(plus) or "нет", ", ".join(minus) or "нет", ("{:+d}".format(total)).replace("-", "−"),
            decision, len(filled) - len(assumptions) - len(unverified), len(assumptions), not_stated),
        "оценка молекулы по 12 условиям — лист «Оценка молекулы»")

    order = {number: index for index, number in enumerate(ITEM_ORDER)}
    return {"molecule": dossier.get("molecule") or {}, "as_of": today.isoformat(),
            "launch": launch,
            "launch_source": "расчёт: max(патент + лаг {}; готовность {})".format(
                lag, _source(values.get("readiness_year") or {})),
            "patent": {"text": patent_line, "source": patent_source},
            "rows": sorted(rows, key=lambda row: order[row["number"]]), "studies": ranked,
            "molecule_scores": scores,
            "verdict": {"text": decision, "total": total, "stop": stop},
            "counts": {"sourced": len(filled) - len(assumptions) - len(unverified),
                       "assumptions": len(assumptions), "unverified": len(unverified),
                       "not_stated": sum(1 for row in rows if row["value"] == NOT_STATED)}}


def write_xlsx(card, path):
    """Карточка, исследования, оценка молекулы и правила — в одну книгу xlsx."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment
    from .excel_style import DARK, LABEL, PALE, TEAL, WARM, WHITE, band, fill, font, row_height, style_table

    wrap = Alignment(wrap_text=True, vertical="center", indent=1)
    wb = Workbook()
    ws = wb.active
    ws.title = "Карточка"
    ws.sheet_view.showGridLines = False
    widths = {"A": 3, "B": 35, "C": 19, "D": 19, "E": 18, "F": 41}
    for column, width in widths.items():
        ws.column_dimensions[column].width = width

    def line(row, label, value, source, *, header=False):
        ws.merge_cells(start_row=row, start_column=3, end_row=row, end_column=5)
        for column, text in ((2, label), (3, value), (6, source)):
            cell = ws.cell(row, column, text)
            if cell.data_type == "f":
                cell.data_type = "s"
            cell.font = font(WHITE if header else LABEL, bold=header or column == 2)
            cell.alignment = wrap
        if header:
            for column in range(2, 7):
                ws.cell(row, column).fill = fill(DARK)
        else:
            ws.cell(row, 2).fill = fill(WARM)
        ws.row_dimensions[row].height = row_height((label, widths["B"]),
            (value, widths["C"] + widths["D"] + widths["E"]), (source, widths["F"]))
        return row + 1

    molecule = card["molecule"]
    title = "ПРЕДВАРИТЕЛЬНАЯ КАРТОЧКА ПРЕПАРАТА" if card.get("preliminary") else "КАРТОЧКА ПРЕПАРАТА"
    band(ws, 1, 2, 6, title, color=WHITE, text_color=LABEL, size=20)
    band(ws, 2, 2, 6, molecule.get("title") or molecule.get("inn") or NOT_STATED, color=TEAL, size=16)
    band(ws, 3, 2, 6, "Нозология: " + (molecule.get("nosology") or NOT_STATED), color=PALE, text_color=LABEL)
    row = line(4, "Показатель", "Значение", "Источники и основания", header=True)
    ws.freeze_panes = "C5"
    row = line(row, "Старт продаж в РФ", card["launch"] or "—", card["launch_source"] or "—")
    if card.get("registration"):
        row = line(row, "Регистрация в РФ", card["registration"]["text"], card["registration"]["source"] or "—")
    row = line(row, "Патентная оценка", card["patent"]["text"], card["patent"]["source"] or "—")
    priority = card.get("priority")
    if priority:
        priority_value = f'{priority["total"]} из {priority["max"]}' if priority["total"] is not None else "—"
        row = line(row, "Приоритет проверки", priority_value, priority["reason"] or "Фаза, реестры и PubMed")
        for part in priority["parts"]:
            value = f'{part["points"]} / {part["max"]}. {part["detail"]}'
            refs = part["references"]
            row = line(row, part["label"], value, ", ".join(ref["id"] for ref in refs) or "—")
            if len(refs) == 1 and (refs[0]["url"] or "").startswith(("http://", "https://")):
                ws.cell(row - 1, 6).hyperlink = refs[0]["url"]
    block = 0
    for item in card["rows"]:
        if item["block"] != block:
            block = item["block"]
            band(ws, row, 2, 6, BLOCK_TITLES[block - 1])
            row += 1
        row = line(row, "{}) {}".format(item["number"], item["label"]), item["value"],
                   item.get("needed") or item["source"] or "—")
        if (item.get("url") or "").startswith(("http://", "https://")):
            ws.cell(row - 1, 6).hyperlink = item["url"]
    for key, title in (("patient_funnel", "Воронка пациентов в РФ"),
                       ("patient_scenario", "Исторический сценарий для отдельного показания")):
        if not card.get(key):
            continue
        band(ws, row, 2, 6, title)
        row += 1
        for item in card[key]:
            row = line(row, item["label"], item["value"], item.get("source") or "—")
            if (item.get("url") or "").startswith(("http://", "https://")):
                ws.cell(row - 1, 6).hyperlink = item["url"]
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = "1:4"

    studies = card["studies"]
    ws2 = wb.create_sheet("Исследования")
    ws2.append(["Исследование", "Популяция", "n", "ОС: HR (95 % ДИ)"] + [scorecard.BLOCKS[b] for b in "ABVGD"]
               + ["Итог", "Статус"])
    for item in studies:
        study = item["study"]
        os_ = study.get("os") or {}
        hr = NOT_STATED
        if os_.get("hr") is not None and os_.get("ci_lower") is not None:
            hr = "{} ({}–{})".format(fmt_num(os_["hr"], 2), fmt_num(os_["ci_lower"], 2), fmt_num(os_["ci_upper"], 2))
        ws2.append([item["id"], study.get("population") or NOT_STATED, (study.get("design") or {}).get("n"), hr]
                   + [round(item["blocks"][b], 2) for b in "ABVGD"] + [round(item["total"], 2), item["status"]])
    ws2.append([])
    ws2.append(["Оценки условий (+1 / 0 / −1)"] + [item["id"] for item in studies])
    for block_code in "ABVGD":
        for code, name in scorecard.CONDITIONS[block_code]:
            ws2.append(["{}. {}".format(code, name)] + [_score(item["scores"][code]) for item in studies])
    publications = (card.get("evidence") or {}).get("publications") or []
    study_headers = [1, len(studies) + 3]
    links = []
    if publications:
        ws2.append([])
        ws2.append(["PMID", "Публикация PubMed", "Год", "Выдержка из аннотации"])
        study_headers.append(ws2.max_row)
        for paper in publications:
            findings = paper.get("findings") or ([paper["finding"]] if paper.get("finding") else [])
            ws2.append([paper["pmid"], paper["title"], paper["year"], "\n".join(item["quote"] for item in findings)])
            links.append((ws2.cell(ws2.max_row, 1), paper["url"]))
    registry_urls = {ref["id"]: ref["url"] for part in (priority or {}).get("parts", []) for ref in part["references"]
                     if (ref["url"] or "").startswith(("http://", "https://")) and not ref["id"].startswith("PMID ")}
    if registry_urls:
        ws2.append([])
        ws2.append(["Номер записи", "Связанные записи реестров"])
        study_headers.append(ws2.max_row)
        for record_id, url in registry_urls.items():
            ws2.append([record_id, "Открыть в реестре"])
            links.append((ws2.cell(ws2.max_row, 2), url))

    ws3 = wb.create_sheet("Оценка молекулы")
    ws3.append(["Условие", "Плюс", "Минус", "Оценка", "Основание"])
    for item in card["molecule_scores"]:
        ws3.append([item["title"], *MOLECULE_RULES[item["code"]][1:], item["score"], item["basis"]])
    ws3.append(["Сумма", None, None, card["verdict"]["total"], card["verdict"]["text"]])

    ws4 = wb.create_sheet("Правила")
    ws4.append(["Условие", "Блок (вес)", "+1", "0", "−1"])
    for block_code in "ABVGD":
        for code, name in scorecard.CONDITIONS[block_code]:
            ws4.append(["{}. {}".format(code, name), "{} ({})".format(
                scorecard.BLOCKS[block_code], scorecard.WEIGHTS[block_code]), *scorecard.RULES[code]])
    ws4.append([])
    ws4.append(["Сценарии продаж", "Доля ×", "Цена ×"])
    for name, mult in economics.SCENARIOS.items():
        ws4.append([economics.SCENARIO_TITLES[name], mult["share"], mult["price"]])
    study_widths = [36, 44, 10, 23, 16, 16, 16, 16, 16, 10, 23]
    study_widths.extend([17] * max(0, ws2.max_column - len(study_widths)))
    if publications and not studies:
        study_widths[1] = 62
        study_widths[3] = 60
    style_table(ws2, study_widths, headers=study_headers, freeze="B2")
    for cell, url in links:
        cell.hyperlink = url
        cell.font = font(LABEL)
    style_table(ws3, [38, 31, 38, 13, 61], freeze="B2")
    for cell in ws3[ws3.max_row]:
        cell.font, cell.fill = font(LABEL, bold=True), fill(PALE)
    style_table(ws4, [32, 32, 36, 28, 42], headers=(1, 20), freeze="B2")
    wb.save(path)


def effect(study):
    """Эффект одного исследования одной фразой: общая выживаемость и PFS."""
    os_, pfs, parts = study.get("os") or {}, study.get("pfs") or {}, []
    if os_.get("hr") is not None:
        limits = " (95 % ДИ {}–{})".format(fmt_num(os_["ci_lower"], 2), fmt_num(os_["ci_upper"], 2)) \
            if os_.get("ci_lower") is not None else ""
        parts.append("ОС HR " + fmt_num(os_["hr"], 2) + limits)
    if os_.get("median_treatment") is not None and os_.get("median_control") is not None:
        parts.append("медиана ОС {} против {} мес".format(
            fmt_num(os_["median_treatment"], 1), fmt_num(os_["median_control"], 1)))
    if pfs.get("median_treatment") is not None and pfs.get("median_control") is not None:
        parts.append("{} {} против {} мес".format(pfs.get("name") or "PFS", fmt_num(pfs["median_treatment"], 1),
                                                  fmt_num(pfs["median_control"], 1)))
    return "; ".join(parts) or NOT_STATED


def _source(entry):
    """Строка источника для карточки: источник, «допущение» или «Не указано»."""
    if not entry:
        return NOT_STATED
    if entry.get("assumption"):
        return ASSUMPTION if not entry.get("source") else "{}: {}".format(ASSUMPTION, entry["source"])
    return entry.get("source") or "источник не указан"


def _invert(value):
    """Флаг риска или сложности: False → +1, True → −1, не указано → 0."""
    return 1 if value is False else (-1 if value is True else 0)


def _sign(value):
    return 1 if value is True else (-1 if value is False else 0)


def _yes_no(value):
    return "Да" if value is True else ("Нет" if value is False else value or NOT_STATED)


def _join(*parts):
    """Соединить известные части через точку с запятой; если известной нет — «Не указано» или None."""
    known = [str(part) for part in parts if part and part != NOT_STATED]
    if known:
        return "; ".join(known)
    return NOT_STATED if NOT_STATED in parts else None


def _score(value):
    return "+1" if value == 1 else ("−1" if value == -1 else 0)
