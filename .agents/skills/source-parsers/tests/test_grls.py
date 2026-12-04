"""ГРЛС: таблица результатов, карточка, инструкции, показания из PDF, сбор и его отказы.

Фикстуры — сокращённые копии реальных ответов grls.rosminzdrav.ru от 01.12.2026 (поиск по МНН
«абиратерон», карточка ЛП-№(010669)-(РГ-RU)); личных данных в реестре нет — только организации
и сведения о препарате. grls_instruction.pdf — небольшой PDF с дословным текстом страницы
настоящей инструкции (раздел «Показания к применению»), собранный вместо скана 240 КБ."""

import json

import pytest

from parsers.domains import grls
from parsers.domains.grls import (CARD_URL, INSTRUCTIONS_URL, SEARCH_URL, build_record, collect, indications_from_pdf,
                                  indications_from_text, parse_card, parse_instructions, parse_results)

from helpers import FakeResponse, load_fixture, fixture_bytes, scripted_fetcher

FORM = load_fixture("grls_form.html")
SEARCH = load_fixture("grls_search.html")
CARD = load_fixture("grls_card.html")
LISTING = load_fixture("grls_instructions.json")
PDF = fixture_bytes("grls_instruction.pdf")
RESULTS_URL = SEARCH_URL + "?MnnR=%d0%b0%d0%b1%d0%b8&token=x&order=Registered&orderType=desc&pageNum=1"
FIRST_GUID = "aff0e924-c19a-4fab-aa79-fa53e65170f8"
NOT_FOUND = "<html><body><form id='aspnetForm'></form>ничего не найдено</body></html>"


def response(text="", url=SEARCH_URL, content=b"", status=200):
    resp = FakeResponse(status, text, content)
    resp.url = url  # в настоящем ответе requests проставляет конечный адрес после редиректа
    return resp


def first_row():
    return parse_results(SEARCH)[0]


# --- таблица результатов ---

def test_parse_results_reads_rows_with_dates_and_card_guid():
    rows = parse_results(SEARCH)
    assert len(rows) == 3
    first = rows[0]
    assert first["reg_number"] == "ЛП-№(010669)-(РГ-RU)" and first["trade_name"] == "Зитига®"
    assert first["inn"] == "Абиратерон" and first["holder"] == 'ООО "Джонсон & Джонсон"' and first["holder_country"] == "Россия"
    assert (first["reg_date"], first["decision"], first["amendment"], first["reg_end"]) == ("2025-06-24", "2025-09-04", "2025-06-24", None)
    assert first["status"] == "Д" and first["routing_guid"] == FIRST_GUID
    third = rows[2]
    assert (third["reg_end"], third["amendment"], third["decision"]) == ("2029-11-25", "2026-05-14", "2026-05-14")


def test_no_table_means_nothing_found():
    assert parse_results(NOT_FOUND) is None


def test_changed_header_or_row_without_guid_is_an_error():
    with pytest.raises(RuntimeError, match="шапка таблицы ГРЛС изменилась"):
        parse_results(SEARCH.replace("Регистрационный номер", "Документ"))
    with pytest.raises(RuntimeError, match="routingGuid"):
        parse_results(SEARCH.replace("det(", "x("))


# --- карточка ---

def test_parse_card_reads_holder_dates_manufacturers_and_codes():
    card = parse_card(CARD)
    assert card["reg_number"] == "ЛП-№(010669)-(РГ-RU)" and card["id_reg"] == "1521282"
    assert card["trade_name"] == "Зитига®" and card["inn"] == "Абиратерон"
    assert card["holder"] == 'ООО "Джонсон & Джонсон"' and card["holder_country"] == "Россия"
    assert (card["reg_date"], card["decision_date"], card["valid_until"]) == ("2025-06-24", "2025-09-04", None)
    assert card["manufacturers"] == ["Патеон Инк.", "Патеон Франс"]  # упаковщики производителем не считаются
    assert card["production_stages"][1] == {"stage": "Производитель (готовой ЛФ)", "name": "Патеон Инк.", "country": "Канада"}
    assert card["substances"] == [{"inn": "Абиратерон", "trade_name": "", "manufacturer": "Янссен Фармацевтика Н.В."}]
    assert card["dosage_forms"] == [{"form": "таблетки", "dose": "250 мг"}]
    assert card["atc"] == [{"code": "L02BX03", "name": "Абиратерон"}]
    assert card["pharmacotherapeutic_group"].startswith("противоопухолевые гормональные препараты")
    assert card["vital_essential"] == "Да"


def test_card_without_registration_number_is_an_error():
    with pytest.raises(RuntimeError, match="без регистрационного номера"):
        parse_card("<html><body><input id='ctl00_plate_TradeNmR' value='X'/></body></html>")


# --- инструкции ---

def test_parse_instructions_returns_pdf_links_of_real_listing():
    files = parse_instructions(LISTING)
    assert files == [{"label": "Изм. № 0, ЛП-№(010669)-(РГ-RU), 2025", "amendment": 0,
                      "url": "https://grls.rosminzdrav.ru/InstrImg/2025/09/11/1521282/464756c4-26a3-46d9-831e-02f2ceabf55d.pdf"}]


def test_parse_instructions_prefers_latest_amendment_and_skips_non_pdf():
    listing = {"Sources": [{"Instructions": [{"Label": "старая", "Images": [
        {"Url": "\\InstrImg\\a.pdf", "Label": "Изм. № 0, ЛП-1, 2020"},
        {"Url": "\\InstrImg\\a.png", "Label": "Изм. № 9, ЛП-1, 2020"},
        {"Url": "\\InstrImg\\b.pdf", "Label": "Изм. № 2, ЛП-1, 2025"}]}]}]}
    files = parse_instructions(json.dumps({"d": json.dumps(listing)}))
    assert [f["url"] for f in files] == ["https://grls.rosminzdrav.ru/InstrImg/b.pdf", "https://grls.rosminzdrav.ru/InstrImg/a.pdf"]


def test_parse_instructions_rejects_unexpected_answer():
    with pytest.raises(RuntimeError, match="без Sources"):
        parse_instructions(json.dumps({"d": json.dumps({"error": "нет"})}))
    with pytest.raises(ValueError):
        parse_instructions("<html>ошибка</html>")


# --- показания ---

def test_indications_end_at_contraindications():
    text = "Показания к применению\nПрепарат в комбинации с преднизолоном предназначен для лечения\n5\nметастатического рака.\nПротивопоказания\n• Гиперчувствительность"
    assert indications_from_text(text) == "Препарат в комбинации с преднизолоном предназначен для лечения метастатического рака."


def test_indications_with_inline_heading_numbered_heading_and_clipping():
    assert indications_from_text("Фармакокинетика\nПоказания к применению Препарат А показан при X.\nПротивопоказания\nЯзва.") == "Препарат А показан при X."
    assert indications_from_text("4.2. Показания\nЛечение Y.\n4.3. Противопоказания\nZ") == "Лечение Y."
    long = indications_from_text("Показания\n" + "а" * 1000 + "\nПротивопоказания")
    assert len(long) == grls.INDICATION_LIMIT + 1 and long.endswith("…")  # 800 знаков и многоточие, как clip() в отчёте


def test_no_indications_section_gives_none():
    assert indications_from_text("Состав\nВспомогательные вещества.") is None
    assert indications_from_text("Показания к применению\n\nПротивопоказания") is None


def test_indications_from_real_instruction_pdf():
    assert indications_from_pdf(PDF) == ("Препарат Зитига® в комбинации с преднизолоном предназначен для лечения "
                                         "метастатического кастрационно­резистентного рака предстательной железы.")


# --- запись ---

def test_build_record_full_and_from_table_only():
    row = first_row()
    card = parse_card(CARD)
    record = build_record(row, card, "Показан при раке предстательной железы.", "https://grls.rosminzdrav.ru/i.pdf", "raw/1.html")
    record.source, record.record_type = "ru_grls", "approval"
    assert record.validate() == []
    assert record.record_id == "ЛП-№(010669)-(РГ-RU)" and record.title == "Зитига®"
    assert record.url == CARD_URL + FIRST_GUID and record.raw_ref == "raw/1.html"
    assert record.org == 'ООО "Джонсон & Джонсон"' and record.indication == "Показан при раке предстательной железы."
    assert record.dates == {"registration": "2025-06-24", "decision": "2025-09-04", "amendment": "2025-06-24"}
    assert record.extra["manufacturer"] == "Патеон Инк.; Патеон Франс" and record.extra["inn"] == "Абиратерон"
    assert record.extra["status"] == "действующее" and record.extra["vital_essential"] == "Да"
    assert record.extra["instruction_url"] == "https://grls.rosminzdrav.ru/i.pdf"

    table_only = build_record(parse_results(SEARCH)[2], None, None, None, "raw/0.html")
    assert table_only.org == 'Общество с ограниченной ответственностью "ПРОМОМЕД РУС" (ООО "ПРОМОМЕД РУС")'
    assert table_only.indication is None and table_only.extra["manufacturer"] is None
    assert table_only.dates == {"registration": "2024-11-25", "decision": "2026-05-14", "amendment": "2026-05-14",
                                "registration_end": "2029-11-25"}  # срок действия — плановый, событием не считается
    assert build_record(dict(row, status="Ъ"), None, None, None, None).extra["status"] == "Ъ"  # неизвестный код остаётся как есть


# --- сбор ---

def grls_fetcher(responses):
    fetcher = scripted_fetcher(responses)
    fetcher.source_id = "ru_grls"
    fetcher.scope = {"details": True}
    return fetcher


def full_responses(cards=2, found=2):
    """Форма, результаты, затем на каждую карточку — карточка, перечень инструкций, PDF."""
    out = [response(FORM), response(SEARCH, url=RESULTS_URL)]
    for _ in range(cards):
        out += [response(CARD, url=CARD_URL + FIRST_GUID), response(LISTING, url=INSTRUCTIONS_URL), response(url="https://grls.rosminzdrav.ru/i.pdf", content=PDF)]
    return out


def test_collect_with_details_links_card_and_finds_indications():
    fetcher = grls_fetcher(full_responses(cards=3))
    records = list(collect("абиратерон", fetcher, 25))
    assert len(records) == 3 and fetcher.seen == 3
    for record in records:
        assert record.source == "ru_grls" and record.record_type == "approval" and record.validate() == []
        assert record.url.startswith("https://grls.rosminzdrav.ru/Grls_View_v2.aspx?routingGuid=")
        assert fetcher.store.path(record.raw_ref).read_text(encoding="utf-8") == CARD
        assert record.indication.startswith("Препарат Зитига®") and record.extra["manufacturer"]
    assert any("карточки разобраны: 3; показания из инструкции найдены: 3" in n for n in fetcher.notes)
    assert any("запрос по МНН; на странице 3 записей (строк на странице: 25)" in n for n in fetcher.notes)


def test_collect_without_details_reads_table_only():
    fetcher = grls_fetcher([response(FORM), response(SEARCH, url=RESULTS_URL)])
    fetcher.scope = {"details": False}
    records = list(collect("абиратерон", fetcher, 25))
    assert len(records) == 3 and all(r.indication is None and r.org for r in records)
    assert any("без карточек" in n for n in fetcher.notes)


def test_details_are_taken_for_first_limit_rows_only():
    fetcher = grls_fetcher(full_responses(cards=1))
    records = list(collect("абиратерон", fetcher, 1))
    assert len(records) == 3 and fetcher.raw_counter == 2 + 3  # форма, результаты и одна карточка с инструкцией
    assert records[0].extra["manufacturer"] and records[1].extra["manufacturer"] is None
    assert any("строк на странице: 10" in n for n in fetcher.notes)  # страница не меньше 10 строк


def test_falls_back_to_trade_name_when_inn_finds_nothing():
    fetcher = grls_fetcher([response(FORM), response(NOT_FOUND, url=RESULTS_URL), response(SEARCH, url=RESULTS_URL)])
    fetcher.scope = {"details": False}
    posted = capture_posts(fetcher)
    records = list(collect("Зитига", fetcher, 25))
    assert len(records) == 3
    first, second = posted[0], posted[1]
    assert first["ctl00$plate$txtMNN"] == "Зитига" and first["ctl00$plate$txtTorg"] == ""
    assert second["ctl00$plate$txtTorg"] == "Зитига" and first["__VIEWSTATE"] and first["ctl00$plate$bSeek"] == "Найти"
    assert any("запрос по торговому наименованию" in n for n in fetcher.notes)


def test_reg_number_query_goes_to_certificate_number_field():
    fetcher = grls_fetcher([response(FORM), response(NOT_FOUND, url=RESULTS_URL)])
    fetcher.scope = {"details": False}
    posted = capture_posts(fetcher)
    assert list(collect("ЛП-№(010669)-(РГ-RU)", fetcher, 25)) == []
    assert posted[0]["ctl00$plate$txtRegNm"] == "ЛП-№(010669)-(РГ-RU)" and len(posted) == 1


def test_nothing_found_is_zero_records_with_note():
    fetcher = grls_fetcher([response(FORM), response(NOT_FOUND, url=RESULTS_URL), response(NOT_FOUND, url=RESULTS_URL)])
    assert list(collect("несуществующий", fetcher, 25)) == [] and fetcher.seen == 0
    assert any("ничего не найдено" in n for n in fetcher.notes)


def capture_posts(fetcher):
    """Подменяет post: записывает тело формы каждого запроса и возвращает настоящий ответ."""
    posted = []
    original = fetcher.post
    fetcher.post = lambda url, **kw: (posted.append(kw.get("data")) or original(url, **kw))
    return posted


def test_empty_query_falls_back_to_default():
    fetcher = grls_fetcher([response(FORM), response(NOT_FOUND, url=RESULTS_URL), response(NOT_FOUND, url=RESULTS_URL)])
    posted = capture_posts(fetcher)
    assert list(collect("", fetcher, 25)) == []
    assert posted[0]["ctl00$plate$txtMNN"] == grls.DEFAULT_QUERY


def test_missing_form_state_or_missing_redirect_is_an_error():
    with pytest.raises(RuntimeError, match="__VIEWSTATE"):
        list(collect("x", grls_fetcher([response("<form></form>")]), 25))
    with pytest.raises(RuntimeError, match="не перешёл на страницу результатов"):
        list(collect("x", grls_fetcher([response(FORM), response(NOT_FOUND, url=SEARCH_URL)]), 25))


def test_form_http_error_is_raised():
    with pytest.raises(RuntimeError, match="HTTP 503"):
        list(collect("x", grls_fetcher([response(FORM, status=503)]), 25))


BROKEN_CARD = "<html><body>разметка изменилась</body></html>"


def test_broken_card_keeps_record_from_table_and_notes_it():
    fetcher = grls_fetcher([response(FORM), response(SEARCH, url=RESULTS_URL), response(BROKEN_CARD, url=CARD_URL + FIRST_GUID)]
                           + full_responses()[2:])  # вторая карточка — в порядке, с инструкцией
    records = list(collect("абиратерон", fetcher, 2))  # карточки — двум первым строкам: первая сломана, вторая в порядке
    assert len(records) == 3 and records[0].org == 'ООО "Джонсон & Джонсон"'  # держатель — из таблицы
    assert records[0].extra["manufacturer"] is None and records[1].extra["manufacturer"]
    assert any("карточки разобраны: 1, не разобрались: 1" in n for n in fetcher.notes)
    assert any("без регистрационного номера" in n for n in fetcher.notes)


def test_all_cards_broken_is_an_error_not_silent_table():
    fetcher = grls_fetcher([response(FORM), response(SEARCH, url=RESULTS_URL)] + [response(BROKEN_CARD, url=CARD_URL + FIRST_GUID)] * 3)
    with pytest.raises(RuntimeError, match="ни одна из 3 карточек"):
        list(collect("абиратерон", fetcher, 25))


def test_missing_instructions_or_unreadable_pdf_leave_indication_empty(monkeypatch):
    pdf_url = parse_instructions(LISTING)[0]["url"]  # адаптер запрашивает адрес из перечня инструкций

    def run(responses):
        fetcher = grls_fetcher([response(FORM), response(SEARCH, url=RESULTS_URL)] + responses)
        return list(collect("абиратерон", fetcher, 1))[0], fetcher.notes

    record, notes = run([response(CARD, url=CARD_URL + FIRST_GUID),
                         response(json.dumps({"d": json.dumps({"Sources": []})}), url=INSTRUCTIONS_URL)])
    assert record.indication is None and record.extra["instruction_url"] is None  # инструкции в источнике нет
    record, notes = run([response(CARD, url=CARD_URL + FIRST_GUID), response(LISTING, url=INSTRUCTIONS_URL),
                         response(url=pdf_url, content=b"%PDF-1.4 broken")])
    assert record.indication is None and record.extra["instruction_url"] == pdf_url
    assert any("PDF не разобран" in n for n in notes)
    monkeypatch.setattr(grls, "indications_from_pdf", lambda content: None)  # скан без текстового слоя
    record, notes = run([response(CARD, url=CARD_URL + FIRST_GUID), response(LISTING, url=INSTRUCTIONS_URL),
                         response(url=pdf_url, content=PDF)])
    assert record.indication is None and record.extra["instruction_url"] == pdf_url
    assert any("раздел «Показания» не найден" in n for n in notes)


def test_registry_entry_is_runnable_and_joins_user_and_base_queries():
    import parsers.cli as cli
    from parsers.registry import SOURCES
    spec = SOURCES["ru_grls"]
    assert spec.access == "html" and spec.user_query and spec.default_query == grls.DEFAULT_QUERY and spec.collect is grls.collect
    jobs = cli.plan_jobs(cli.build_parser().parse_args(["run", "--query", "энзалутамид", "--source", "ru_grls"]), details=True)
    assert [(j.spec.id, j.query, j.baseline) for j in jobs] == [("ru_grls", "энзалутамид", False)]
    jobs = cli.plan_jobs(cli.build_parser().parse_args(["run", "--base", "--source", "ru_grls"]), details=True)
    assert len(jobs) == 1 and jobs[0].query == grls.DEFAULT_QUERY and jobs[0].sphere is None  # не ищет по сферам — один раз
