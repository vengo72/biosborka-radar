"""Адаптер ЕИС закупки: закупки (две разметки, листание, фильтр окна) и контракты 44-ФЗ / 223-ФЗ
с поставщиком и позициями; изменённая разметка даёт ошибку, а не пустой результат.

Фикстуры — сокращённые копии реальных ответов от 27.11–01.12.2026 с синтетическими организациями
и номерами (телефонов, почт и ФИО в них нет). Даты в фикстурах статичны: тесты через ядро идут
с окном выключенным (window_days=None) или с датами относительно текущей (helpers.days_ago).
"""

import re
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import parsers.runner as runner
from parsers.check import evaluate
from parsers.domains.zakupki import (
    CONTRACT223_SEARCH_URL, CONTRACT44_SEARCH_URL, DEFAULT_QUERY, MAX_ITEMS, MAX_PAGES, SEARCH_URL,
    SITE, collect_purchases, parse_cards, parse_contract223_card, parse_contract223_items,
    parse_contract44_card, parse_contract44_items, parse_contract_cards, parse_total,
)
from parsers.runner import SourceSpec, run_source, snapshot_problems
from parsers.store import RawStore

from helpers import FakeResponse, days_ago, load_fixture, scripted_fetcher

HTML = load_fixture("zakupki_search.html")  # три карточки в разметке от 27.11.2026
P2 = load_fixture("zakupki_search_p2.html")  # страница 2 поиска закупок: счётчик, листание, две карточки
EMPTY = load_fixture("zakupki_search_empty.html")  # «0 записей» и форма поиска — сайт ничего не нашёл
C44 = load_fixture("zakupki_contract44_search.html")  # три карточки реестра контрактов 44-ФЗ
C44_CARD = load_fixture("zakupki_contract44_card.html")  # карточка контракта: разделы и таблица поставщика
C44_ITEMS = load_fixture("zakupki_contract44_items.html")  # фрагмент позиций: две позиции со сведениями о лекарствах
C223 = load_fixture("zakupki_contract223_search.html")  # две карточки реестра договоров 223-ФЗ
C223_CARD = load_fixture("zakupki_contract223_card.html")
C223_ITEMS = load_fixture("zakupki_contract223_items.html")

OLD_MARKUP = """<html><body>
<div class="search-registry-entry-block"><div class="registry-entry__body">
<div class="registry-entry__body-block"><div class="registry-entry__body-title">Объект закупки</div>
Поставка лекарственного препарата "Абиратерон"</div>
<div class="registry-entry__body-block"><div class="registry-entry__body-title">Организация, осуществляющая размещение</div>
<div class="registry-entry__body-value">Минздрав синтетический</div></div></div>
<span class="fz223_tag">223-ФЗ</span>
<div class="price-block"><div class="price-block__value">1 234 567,00 ₽</div></div>
<div class="data-block"><div class="data-block__title">Размещено</div><div class="data-block__value">26.11.2026</div></div>
<a href="/223/purchase/public/purchase/info/common-info.html?regNumber=32616558797">карточка</a>
</div></body></html>"""

NEXT_LINK = ('<ul class="pages"><li class="page"><a href="javascript:goToPage(2)" data-pagenumber="2" '
             'class="page__link"><span class="link-text">2</span></a></li></ul>')
SUPPLIER = 'ОБЩЕСТВО С ОГРАНИЧЕННОЙ ОТВЕТСТВЕННОСТЬЮ "СИНТЕЗ-ФАРМА" (ООО "СИНТЕЗ-ФАРМА")'


def ru(iso: str) -> str:
    """ISO-дата → ДД.ММ.ГГГГ, как печатает сайт."""
    return f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}"


def last_page(text: str, total: int) -> str:
    """Страница выдачи без листания (последняя) с указанным счётчиком записей."""
    head = text.split('<ul class="pages">')[0]
    return re.sub(r"(более 4 000|36|65) записей", f"{total} записей", head) + "</div></body></html>"


def first_page(text: str, total: str = "5 записей") -> str:
    """Первая страница с счётчиком и ссылкой на вторую."""
    return text.replace("<html><body>", f'<html><body><div class="search-results__total">{total}</div>{NEXT_LINK}', 1)


def full_page(suffix: str) -> str:
    """Полная страница поиска закупок — 10 карточек с разными номерами."""
    start = P2.index('<div class="search-registry-entry-block')
    card = P2[start:P2.index('<div class="search-registry-entry-block', start + 10)]
    cards = "".join(card.replace("0122200002526000001", f"01222000025260000{suffix}{i:02d}") for i in range(10))
    return f'<html><body><div class="search-results__total">более 4 000 записей</div>{cards}{NEXT_LINK}</body></html>'


def one_card_page(text: str, total: int = 1) -> str:
    """Страница выдачи реестра контрактов с одной карточкой и без листания."""
    start = text.index('<div class="search-registry-entry-block')
    end = text.index('<div class="search-registry-entry-block', start + 10)
    head = re.sub(r"(более 4 000|36|65) записей", f"{total} записей", text[:start])
    return head + text[start:end] + "</div></body></html>"


def echo_page(iso: str | None) -> str:
    """Пустая страница выдачи, возвращающая фильтр даты, как живой сайт, когда он применён."""
    if iso is None:
        return EMPTY
    return EMPTY.replace('name="publishDateFrom" value=""', f'name="publishDateFrom" value="{ru(iso)}"')


def zak_fetcher(*responses, scope=None, root=None):
    """Подменщик сети с очередью ответов (строка — тело с HTTP 200, иначе готовый FakeResponse)."""
    fetcher = scripted_fetcher([FakeResponse(200, text) if isinstance(text, str) else text for text in responses])
    fetcher.source_id = "ru_zakupki"
    fetcher.scope = dict(scope or {})
    if root is not None:  # склад сырья там, где ядро ищет сырые ответы среза
        fetcher.store = RawStore(root)
    return fetcher


def capture(fetcher):
    """Записывает (адрес, параметры) каждого запроса подменщика."""
    seen, original = [], fetcher.get

    def get(url, *args, **kwargs):
        seen.append((url, kwargs.get("params")))
        return original(url, *args, **kwargs)

    fetcher.get = get
    return seen


def search_requests(requests, url):
    return [params for address, params in requests if address == url]


# --- даты и числа ---

@pytest.mark.parametrize("value, expected", [("26.11.2026", "2026-11-26"), ("нет даты", None)])
def test_ru_date(value, expected):
    from parsers.domains.zakupki import _iso_from_ru_date
    assert _iso_from_ru_date(value) == expected


@pytest.mark.parametrize("value, expected", [("2026-11-24", "24.11.2026"), (None, None), ("", None), ("24.11.2026", None)])
def test_window_date_goes_to_site_in_site_format(value, expected):
    """Сайт игнорирует дату в ISO: в фильтр уходит только ДД.ММ.ГГГГ, иначе фильтра нет."""
    from parsers.domains.zakupki import _ru_date_from_iso
    assert _ru_date_from_iso(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("540 000,00", "540000.00"), ("75,00", "75.00"), ("1 814,0565833", "1814.0565833"), ("7 200", "7200"),
    ("0,00", "0.00"), ("1 523 807,53 Ставка НДС: 10%", "1523807.53"), ("—", None), ("", None),
])
def test_site_number(value, expected):
    from parsers.domains.zakupki import _number
    assert _number(value) == expected


@pytest.mark.parametrize("value, expected", [
    ("7 200 ШТ (таблетка)", ("7200", "ШТ (таблетка)")), ("5 400 \n Штука", ("5400", "Штука")),
    ("120 МГ (мг действующего вещества)", ("120", "МГ (мг действующего вещества)")), ("—", (None, "—")),
])
def test_quantity_and_unit(value, expected):
    from parsers.domains.zakupki import _qty_unit
    assert _qty_unit(value) == expected


# --- карточки закупок ---

def test_new_markup_law_method_stage_customer():
    cards = parse_cards(HTML)
    assert len(cards) == 3
    with_subject = next(c for c in cards if c.record_id == "0194200000526006153")
    assert with_subject.extra == {"kind": "notice", "law": "44-ФЗ", "method": "Электронный аукцион",
                                  "stage": "Подача заявок", "price_rub": "2499914.73"}
    assert with_subject.org == "КОМИТЕТ ПРАВИТЕЛЬСТВА ЧЕЧЕНСКОЙ РЕСПУБЛИКИ ПО ГОСУДАРСТВЕННОМУ ЗАКАЗУ"
    assert with_subject.title.startswith("Поставка фармацевтических препаратов")
    assert with_subject.dates == {"placed": "2026-11-27", "updated": "2026-11-27", "bid_deadline": "2026-12-07"}


def test_card_without_subject_is_named_by_number_not_left_empty():
    card = next(c for c in parse_cards(HTML) if c.record_id == "0144200001226000146")
    assert card.title == "Закупка № 0144200001226000146"
    assert card.extra["law"] == "44-ФЗ" and card.extra["stage"] == "Работа комиссии"
    assert card.org and card.extra["price_rub"] == "921710.40"  # заказчик и цена на месте


def test_previous_markup_still_parses():
    (card,) = parse_cards(OLD_MARKUP)
    assert card.record_id == "32616558797" and card.extra["law"] == "223-ФЗ"
    assert card.title == 'Поставка лекарственного препарата "Абиратерон"'  # без текста заказчика
    assert card.org == "Минздрав синтетический" and card.extra["price_rub"] == "1234567.00"


def test_changed_markup_leaves_no_law_and_is_visible_in_records():
    """Если портал снова поменяет разметку, это видно по пустому закону — оценщик поднимет WARN."""
    cards = parse_cards(HTML.replace("44-ФЗ", "ЗАКОН"))
    assert all(c.extra["law"] is None for c in cards)


def test_second_page_cards_and_counter():
    cards = parse_cards(P2)
    assert [c.record_id for c in cards] == ["0122200002526000001", "32616000001"]
    assert cards[1].extra["law"] == "223-ФЗ" and cards[1].url.startswith("https://zakupki.gov.ru/223/purchase/")
    assert parse_total(P2) == 4000 and parse_total(EMPTY) == 0  # «более 4 000 записей» — нижняя оценка
    assert parse_total(HTML) is None  # в старой фикстуре счётчика нет


# --- листание ---

def test_collect_reads_pages_until_budget_and_no_farther():
    """Страницы берутся, пока не набран лимит закупок; страница без следующей заканчивает листать."""
    second = last_page(P2, 5).replace("более 4 000 записей", "5 записей")
    fetcher = zak_fetcher(first_page(HTML), second, EMPTY, EMPTY)
    requests = capture(fetcher)
    records = list(collect_purchases("абиратерон", fetcher, 10))
    pages = search_requests(requests, SEARCH_URL)
    assert [p["pageNumber"] for p in pages] == [1, 2] and len(requests) == 4
    assert [r.record_id for r in records] == ["0144200001226000146", "0194200000526006153", "0194200000526006203",
                                              "0122200002526000001", "32616000001"]
    assert fetcher.seen == 5 and all(r.extra["kind"] == "notice" for r in records)
    assert records[3].raw_ref == records[4].raw_ref != records[0].raw_ref  # карточки ссылаются на свою страницу
    assert any("найдено: 5 записей" in n for n in fetcher.notes)


def test_limit_is_shared_between_notices_and_contracts_and_truncation_is_flagged():
    """Лимит 3: две закупки и один контракт 44-ФЗ с карточкой; реестр 223-ФЗ не спрашивается.
    Сверх лимита выдаётся по одной лишней записи — ядро по ним отметит срез как обрезанный."""
    fetcher = zak_fetcher(HTML, C44, C44_CARD, C44_ITEMS)
    requests = capture(fetcher)
    records = list(collect_purchases("абиратерон", fetcher, 3))
    assert len(records) == 5 and [r.extra["kind"] for r in records] == ["notice", "notice", "contract", "notice", "contract"]
    assert len(requests) == 4 and not search_requests(requests, CONTRACT223_SEARCH_URL)
    assert records[2].extra["supplier"] == SUPPLIER and records[2].extra["items"]
    assert records[4].extra["items"] is None  # лишняя запись — без карточки: ядро её не запишет
    assert fetcher.seen == 2 + 36  # счётчика закупок в ответе не было — посчитаны карточки; контрактов — 36


def test_pages_are_capped_at_max_pages():
    """Полная выдача не качается целиком: не больше MAX_PAGES страниц одного поиска за прогон."""
    fetcher = zak_fetcher(*(full_page(str(n)) for n in range(MAX_PAGES)), EMPTY, EMPTY)
    requests = capture(fetcher)
    records = list(collect_purchases("абиратерон", fetcher, 10_000))
    assert len(search_requests(requests, SEARCH_URL)) == MAX_PAGES
    assert len({r.record_id for r in records}) == MAX_PAGES * 10
    assert any("больше за прогон не берётся" in n for n in fetcher.notes)


def test_repeated_page_ends_paging_instead_of_looping():
    """Если сайт на вторую страницу отдаёт то же, что на первую, листание останавливается."""
    fetcher = zak_fetcher(first_page(HTML), first_page(HTML), EMPTY, EMPTY)
    requests = capture(fetcher)
    records = list(collect_purchases("абиратерон", fetcher, 100))
    assert [r.record_id for r in records] == ["0144200001226000146", "0194200000526006153", "0194200000526006203"]
    assert len(search_requests(requests, SEARCH_URL)) == 2


def test_collect_records_are_valid_and_link_raw():
    fetcher = zak_fetcher(HTML, EMPTY, EMPTY)
    records = list(collect_purchases("абиратерон", fetcher, 10))
    assert len(records) == 3 and fetcher.seen == 3
    for record in records:
        assert record.source == "ru_zakupki" and record.record_type == "purchase" and record.validate() == []
        assert record.url.startswith("https://zakupki.gov.ru/")
        assert fetcher.store.path(record.raw_ref).read_bytes() == HTML.encode("utf-8")
        assert record.extra["law"] and record.org and record.extra["price_rub"]


def test_empty_query_falls_back_to_default():
    fetcher = zak_fetcher(HTML, EMPTY, EMPTY)
    requests = capture(fetcher)
    list(collect_purchases("", fetcher, 10))
    assert [params for _, params in requests] == [{"searchString": DEFAULT_QUERY, "pageNumber": 1}] * 3
    assert not any("publishDateFrom" in (params or {}) for _, params in requests)  # окно выключено — фильтра нет


def test_nothing_found_is_zero_with_note():
    fetcher = zak_fetcher(EMPTY, EMPTY, EMPTY)
    assert list(collect_purchases("несуществующее", fetcher, 10)) == [] and fetcher.seen == 0
    assert any("по запросу 'несуществующее' найдено: 0 записей" in n for n in fetcher.notes)


def test_http_error_raises():
    with pytest.raises(RuntimeError, match="поиск закупок: HTTP 503"):
        list(collect_purchases("x", zak_fetcher(FakeResponse(503, ""), EMPTY, EMPTY), 10))


def test_error_in_one_registry_keeps_records_of_others_and_still_fails():
    """Сбой реестра контрактов не теряет закупки, но прогон отмечается ошибкой."""
    generator = collect_purchases("x", zak_fetcher(HTML, FakeResponse(503, ""), EMPTY), 10)
    records = [next(generator), next(generator), next(generator)]
    assert all(r.extra["kind"] == "notice" for r in records)
    with pytest.raises(RuntimeError, match="реестр контрактов 44-ФЗ: HTTP 503"):
        list(generator)


# --- фильтр даты размещения за окно ---

def test_week_window_goes_to_site_in_all_three_searches_and_is_confirmed():
    window_start = (date.today() - timedelta(days=7)).isoformat()
    fetcher = zak_fetcher(echo_page(window_start), echo_page(window_start), echo_page(window_start),
                          scope={"window_start": window_start})
    requests = capture(fetcher)
    assert list(collect_purchases("абиратерон", fetcher, 10)) == []
    assert [params for _, params in requests] == [
        {"searchString": "абиратерон", "pageNumber": 1, "publishDateFrom": ru(window_start)}] * 3
    assert sum("размещённые с " + ru(window_start) in n for n in fetcher.notes) == 3
    assert not any("не подтверждён" in n for n in fetcher.notes)


def test_window_filter_not_echoed_by_site_is_reported():
    """Сайт молча игнорирует дату не в своём формате: если он не вернул фильтр, это видно в заметке."""
    window_start = (date.today() - timedelta(days=7)).isoformat()
    fetcher = zak_fetcher(EMPTY, EMPTY, EMPTY, scope={"window_start": window_start})
    capture(fetcher)
    list(collect_purchases("абиратерон", fetcher, 10))
    assert sum("сайтом не подтверждён" in n for n in fetcher.notes) == 3


def test_broken_window_date_means_no_filter():
    fetcher = zak_fetcher(EMPTY, EMPTY, EMPTY, scope={"window_start": "вчера"})
    requests = capture(fetcher)
    assert list(collect_purchases("абиратерон", fetcher, 10)) == []
    assert all("publishDateFrom" not in (params or {}) for _, params in requests)


# --- контракты 44-ФЗ ---

def test_contract_search_cards_give_number_customer_price_dates_and_purchase_link():
    contracts = parse_contract_cards(C44, "44-ФЗ")
    assert [c.record_id for c in contracts] == ["2616502353026000001", "2150100297026000002", "2312402065426000003"]
    first = contracts[0]
    assert first.url == SITE + "/epz/contract/contractCard/common-info.html?reestrNumber=2616502353026000001"
    assert first.title == "АБИРАТЕРОН, ТАБЛЕТКИ 250 мг, единица измерения товара: Штука (ШТ)"
    assert first.org == first.extra["customer"] == 'ГОСУДАРСТВЕННОЕ БЮДЖЕТНОЕ УЧРЕЖДЕНИЕ ЗДРАВООХРАНЕНИЯ "СИНТЕТИЧЕСКИЙ ОНКОЛОГИЧЕСКИЙ ДИСПАНСЕР"'
    assert first.dates == {"signed": "2026-10-07", "execution_end": "2026-12-25", "published": "2026-10-07", "updated": "2026-12-01"}
    assert {k: first.extra[k] for k in ("kind", "law", "contract_no", "purchase_no", "stage", "price_rub")} == {
        "kind": "contract", "law": "44-ФЗ", "contract_no": "26120001", "purchase_no": "0358200019726000001",
        "stage": "Исполнение", "price_rub": "540000.00"}
    assert first.extra["purchase_url"] == SITE + "/epz/order/notice/view/common-info.html?regNumber=0358200019726000001"
    assert first.extra["method"] == "Закупка, осуществляемая в соответствии с частью 12 статьи 93 Закона № 44-ФЗ"
    assert first.extra["supplier"] is None and first.extra["items"] is None  # поставщик и позиции — в карточке
    multi, brief = contracts[1], contracts[2]
    assert multi.extra["items_total"] == 18 and multi.title.endswith("2 мг (всего позиций: 18)")  # «Посмотреть все (18)»
    assert multi.extra["method"] == "Электронный аукцион" and multi.extra["purchase_no"] == "0310200000326000002"
    assert brief.extra["purchase_no"] is None and brief.extra["method"] is None and brief.extra["contract_no"] == "247-28-СИНТ"


def test_contract_card_gives_supplier_status_and_items_link():
    info = parse_contract44_card(C44_CARD)
    assert info["recognized"] and info["supplier"] == SUPPLIER and info["supplier_inn"] == "6161000001"
    assert info["stage"] == "Исполнение завершено" and info["contract_no"] == "26120001" and info["price_rub"] == "540000.00"
    assert info["method"] == "Закупка, осуществляемая в соответствии с частью 12 статьи 93 Закона № 44-ФЗ"
    assert info["purchase_no"] == "0358200019726000001"
    assert info["dates"] == {"signed": "2026-10-07", "execution_start": "2026-10-07", "execution_end": "2026-12-25"}
    assert info["items_url"] == (SITE + "/epz/contract/contractCard/payment-info-and-target-of-order.html"
                                 "?reestrNumber=2616502353026000001&contractInfoId=112300001")


def test_card_without_sections_is_not_recognised():
    assert parse_contract44_card("<html><body>иная разметка</body></html>")["recognized"] is False
    assert parse_contract223_card("<html><body>иная разметка</body></html>")["recognized"] is False


def test_supplier_keeps_organisation_only_and_no_person_of_individual_entrepreneur():
    """Из таблицы поставщиков берётся только организация и ИНН; ФИО индивидуального предпринимателя не сохраняется."""
    table = """<html><body><table class="blockInfo__table tableBlock grayBorderBottom">
<thead><tr><th>Организация</th><th>Страна, код</th><th>Адрес места нахождения</th><th>Почтовый адрес</th><th>Телефон, электронная почта</th></tr></thead>
<tbody class="tableBlock__body"><tr class="tableBlock__row">
<td class="tableBlock__col tableBlock__col_first text-break">Индивидуальный предприниматель Синтетиков Синтетик Синтетикович
<section><span class="grey-main-light">ИНН:</span><span>123456789012</span></section></td>
<td class="tableBlock__col">Российская Федерация<br>643</td><td class="tableBlock__col">Синтетический адрес</td>
<td class="tableBlock__col">Синтетический адрес</td><td class="tableBlock__col">+7-999-000-00-00<br>person@example.org</td>
</tr></tbody></table></body></html>"""
    info = parse_contract44_card(table)
    assert info["supplier"] == "Индивидуальный предприниматель (ИНН 123456789012)" and info["supplier_inn"] == "123456789012"
    assert "Синтетиков" not in str(info) and "999" not in str(info) and "@" not in str(info)


def test_contract_items_carry_quantities_prices_and_drug_details():
    items = parse_contract44_items(C44_ITEMS)
    assert [item["name"] for item in items] == ["БИКАЛУТАМИД: ТАБЛЕТКИ, ПОКРЫТЫЕ ОБОЛОЧКОЙ, 150 мг", "АБИРАТЕРОН: ТАБЛЕТКИ, 250 мг"]
    abiraterone = items[1]
    assert {k: abiraterone[k] for k in ("qty", "unit", "unit_price", "sum", "vat", "okpd2")} == {
        "qty": "360", "unit": "ШТ (таблетка)", "unit_price": "699.9825", "sum": "251993.70", "vat": "10%",
        "okpd2": "Препараты противоопухолевые гормональные (21.20.10.212)"}
    assert {k: abiraterone[k] for k in ("inn", "vital", "trade_name", "reg_number", "form", "dose", "ru_holder", "manufacturer",
                                        "manufacturer_country", "origin_country")} == {
        "inn": "АБИРАТЕРОН", "vital": "Да", "trade_name": "СИНТЕЗ-АБИРА", "reg_number": "ЛП-№(000001)-(РГ-RU)",
        "form": "ТАБЛЕТКИ", "dose": "250 МГ", "ru_holder": 'ООО "СИНТЕЗ-ЭКСПО"', "manufacturer": 'ООО "СИНТЕЗ-ПСК"',
        "manufacturer_country": "Российская Федерация", "origin_country": "Российская Федерация (643)"}
    assert items[0]["ru_holder"] == 'АО "СИНТЕЗ-КАНОН"' and items[0]["inn"] == "БИКАЛУТАМИД"  # сведения — свои у каждой позиции
    assert items[0]["qty"] == "90" and items[0]["unit_price"] == "102.375" and items[0]["sum"] == "9213.75"


def test_contract_items_follow_column_headers_not_positions():
    """Состав и порядок колонок у контрактов различаются: значения читаются по заголовкам."""
    header = lambda *titles: "<tr>" + "".join(f"<th>{title}</th>" for title in titles) + "</tr>"  # noqa: E731
    row = lambda *cells: "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"  # noqa: E731
    compact = f"""<html><body><table id="contract_subjects"><thead>{header("", "Наименование объекта закупки и его характеристики",
        "Позиции по КТРУ, ОКПД2", "Тип объекта закупки", "Количество товара, объем работы, услуги,<br>Единица измерения",
        "Цена за единицу измерения, ₽", "Сумма, ₽")}</thead><tbody>{row("", "1. АБИРАТЕРОН: ТАБЛЕТКИ, 250 мг", "Препараты (21.20.10.212)",
        "Товар", "7 200 ШТ (таблетка)", "75,00", "540 000,00 Ставка НДС: 10%")}</tbody></table></body></html>"""
    (item,) = parse_contract44_items(compact)
    assert (item["qty"], item["unit"], item["unit_price"], item["sum"], item["vat"]) == (
        "7200", "ШТ (таблетка)", "75.00", "540000.00", "10%")
    assert "origin_country" not in item  # колонки «Страна происхождения товара» в этой раскладке нет
    reordered = f"""<html><body><table id="contract_subjects"><thead>{header("Сумма, ₽", "Наименование объекта закупки",
        "Цена за единицу измерения, ₽", "Количество товара, объем работы, услуги,Единица измерения")}</thead>
        <tbody>{row("12 000,00", "1. АБИРАТЕРОН", "120,00", "100 ШТ")}</tbody></table></body></html>"""
    (item,) = parse_contract44_items(reordered)
    assert (item["qty"], item["unit_price"], item["sum"]) == ("100", "120.00", "12000.00")
    many = compact.replace("</tbody>", "".join(row("", f"{n}. Позиция {n}", "—", "Товар", "1 ШТ", "2,00", "2,00")
                                                for n in range(2, 80)) + "</tbody>")
    assert len(parse_contract44_items(many)) == MAX_ITEMS  # позиции в записи ограничены


def test_items_table_with_unknown_headers_is_an_error():
    table = '<html><body><table id="contract_subjects"><thead><tr><th>Иная разметка</th></tr></thead><tbody></tbody></table></body></html>'
    with pytest.raises(RuntimeError, match="разметка"):
        parse_contract44_items(table)
    with pytest.raises(RuntimeError, match="таблицы «Объекты закупки»"):
        parse_contract44_items("<html><body>нет таблицы</body></html>")
    with pytest.raises(RuntimeError, match="блока позиций"):
        parse_contract223_items("<html><body>нет блока</body></html>")


# --- договоры 223-ФЗ ---

def test_contract223_search_cards_with_execution_period():
    contracts = parse_contract_cards(C223, "223-ФЗ")
    assert [c.record_id for c in contracts] == ["56454102117260000000001", "56731033838260000000002"]
    first = contracts[0]
    assert first.extra["law"] == "223-ФЗ" and first.extra["contract_no"] == "32616000002"  # «Договор №32616000002»
    assert first.title == "Договор № 32616000002" and first.extra["price_rub"] == "3811482.00"
    assert first.org.startswith('ГОСУДАРСТВЕННОЕ УЧРЕЖДЕНИЕ ЗДРАВООХРАНЕНИЯ "СИНТЕТИЧЕСКИЙ КЛИНИЧЕСКИЙ')
    assert first.dates == {"signed": "2026-11-30", "execution_end": "2027-12-31", "execution_start": "2026-11-30",
                           "published": "2026-11-30", "updated": "2026-11-30"}
    assert first.extra["purchase_no"] is None and first.extra["supplier"] is None  # извещение — в карточке договора


def test_contract223_card_and_items():
    info = parse_contract223_card(C223_CARD)
    assert info["recognized"] and info["subject"] == "Поставка лекарственного препарата для медицинского применения «Абиратерон»"
    assert info["method"] == "Аукцион" and info["purchase_no"] == "32616000002" and info["stage"] == "Исполнение"
    assert info["purchase_url"] == SITE + "/epz/order/notice/notice223/common-info.html?regNumber=32616000002"
    assert info["dates"] == {"signed": "2026-11-30"}
    items, totals = parse_contract223_items(C223_ITEMS)
    assert items == [
        {"name": "«Абиратерон»", "okpd2": "21.20.10.212 Препараты противоопухолевые гормональные", "qty": "5400",
         "unit": "Штука", "unit_price": "705.83", "origin_country": "Российская Федерация"},
        {"name": "Натрия хлорид, раствор для инфузий 0,9 %", "okpd2": "21.20.10.211 Препараты противоопухолевые",
         "qty": "200", "unit": "Флакон", "unit_price": "120.00", "origin_country": "Российская Федерация"}]
    assert totals == {"price_rub": "3811482.00", "dates": {"execution_start": "2026-11-30", "execution_end": "2027-12-31"}}


# --- сборка: контракты с карточками ---

def full_script():
    """Очередь ответов прогона с лимитом 10: ни одной закупки, 3 контракта 44-ФЗ и 2 договора 223-ФЗ с карточками.
    Карточка второго контракта — с его номером (в остальном шаблон карточки тот же)."""
    second_card = C44_CARD.replace("26120001", "2970-4")
    return [EMPTY, last_page(C44, 3), last_page(C223, 2), C44_CARD, C44_ITEMS, second_card, C44_ITEMS, C44_CARD, C44_ITEMS] \
        + [C223_CARD, C223_ITEMS] * 2


def test_collect_enriches_contracts_with_supplier_and_items():
    fetcher = zak_fetcher(*full_script())
    requests = capture(fetcher)
    records = list(collect_purchases("абиратерон", fetcher, 10))
    assert [r.extra["kind"] for r in records] == ["contract"] * 5 and [r.extra["law"] for r in records] == ["44-ФЗ"] * 3 + ["223-ФЗ"] * 2
    assert fetcher.seen == 5 and len(requests) == 13  # 3 поиска и по две страницы на контракт
    contract, multi, brief = records[:3]
    assert contract.extra["supplier"] == SUPPLIER and contract.extra["supplier_inn"] == "6161000001"
    assert contract.extra["stage"] == "Исполнение завершено" and contract.dates["execution_start"] == "2026-10-07"
    assert len(contract.extra["items"]) == 2 and contract.extra["items_total"] == 2
    assert contract.title == "АБИРАТЕРОН, ТАБЛЕТКИ 250 мг, единица измерения товара: Штука (ШТ)"  # запрос в названии есть
    assert contract.indication == ("АБИРАТЕРОН: ТАБЛЕТКИ, 250 мг — 360 ШТ (таблетка) × 699,98 ₽; "
                                   "БИКАЛУТАМИД: ТАБЛЕТКИ, ПОКРЫТЫЕ ОБОЛОЧКОЙ, 150 мг — 90 ШТ (таблетка) × 102,38 ₽")
    assert contract.raw_ref == fetcher.responses[4]["raw"]  # сырой ответ — страница позиций
    assert requests[3][0] == SITE + "/epz/contract/contractCard/common-info.html" and requests[3][1] == {"reestrNumber": "2616502353026000001"}
    assert requests[4][0] == (SITE + "/epz/contract/contractCard/payment-info-and-target-of-order-list.html"
                              "?reestrNumber=2616502353026000001&contractInfoId=112300001&page=1&pageSize=" + str(MAX_ITEMS))
    assert multi.title == "АБИРАТЕРОН: ТАБЛЕТКИ, 250 мг (контракт № 2970-4, всего позиций: 18)"  # назван позицией с запросом
    assert brief.extra["purchase_no"] == "0358200019726000001"  # № извещения есть в карточке, хотя в выдаче его не было
    deal = records[3]
    assert deal.title == "Поставка лекарственного препарата для медицинского применения «Абиратерон»"
    assert deal.extra["method"] == "Аукцион" and deal.extra["purchase_no"] == "32616000002"
    assert deal.extra["supplier"] is None and deal.indication.startswith("«Абиратерон» — 5400 Штука × 705,83 ₽")
    assert deal.dates["execution_end"] == "2027-12-31" and deal.raw_ref == fetcher.responses[10]["raw"]
    assert any("карточки контрактов 44-ФЗ разобраны 3, позиции найдены у 3; договоры 223-ФЗ: карточки 2, позиции у 2" in n
               for n in fetcher.notes)
    assert all(r.validate() == [] for r in records)


def test_collect_without_details_only_searches():
    fetcher = zak_fetcher(HTML, last_page(C44, 3), last_page(C223, 2), scope={"details": False})
    records = list(collect_purchases("абиратерон", fetcher, 10))
    assert len(records) == 8 and fetcher.raw_counter == 3  # 3 закупки, 3 контракта, 2 договора — три запроса
    contracts = [r for r in records if r.extra["kind"] == "contract"]
    assert all(r.extra["supplier"] is None and r.extra["items"] is None for r in contracts)
    assert all(r.extra["law"] and r.org and r.extra["price_rub"] and r.dates for r in contracts)
    assert any("--no-details" in n for n in fetcher.notes)


def test_missing_card_page_keeps_search_card_data_and_is_noted():
    fetcher = zak_fetcher(EMPTY, one_card_page(C44), EMPTY, FakeResponse(404, ""))
    (contract,) = list(collect_purchases("абиратерон", fetcher, 10))
    assert contract.extra["supplier"] is None and contract.extra["items"] is None and contract.extra["contract_no"] == "26120001"
    assert contract.raw_ref == fetcher.responses[1]["raw"] and fetcher.raw_counter == 4  # позиции за недоступной карточкой не спрашивают
    assert any("HTTP 404" in n for n in fetcher.notes)


def test_changed_markup_of_search_page_is_an_error_not_empty_result():
    with pytest.raises(RuntimeError, match="ни карточек, ни счётчика результатов"):
        list(collect_purchases("x", zak_fetcher("<html><body>иная разметка</body></html>", EMPTY, EMPTY), 10))
    with pytest.raises(RuntimeError, match="сообщает о 36 записях, но ни одна карточка не разобрана"):
        list(collect_purchases("x", zak_fetcher(EMPTY.replace("0 записей", "36 записей"), EMPTY, EMPTY), 10))


def test_changed_markup_of_contract_pages_is_an_error_after_records():
    """Карточка без разделов и страница без позиций — разметка изменилась: записи выданы, прогон — с ошибкой."""
    generator = collect_purchases("абиратерон", zak_fetcher(EMPTY, one_card_page(C44), EMPTY, "<html><body>иная разметка</body></html>"), 10)
    (contract,) = [next(generator)]
    assert contract.extra["kind"] == "contract" and contract.extra["supplier"] is None
    with pytest.raises(RuntimeError, match="не разобрана ни одна карточка контракта 44-ФЗ"):
        list(generator)
    generator = collect_purchases("абиратерон", zak_fetcher(EMPTY, one_card_page(C44), EMPTY, C44_CARD, "<html><body>нет позиций</body></html>"), 10)
    with pytest.raises(RuntimeError, match="не найдены позиции ни одного контракта 44-ФЗ"):
        list(generator)


# --- через ядро ---

class _Metas(list):
    """Ответы подменщика как объекты — так их читает ядро (r.status, r.bytes…)."""

    def append(self, meta):
        super().append(SimpleNamespace(status=meta["status"], bytes=meta["bytes"], raw_path=meta["raw"],
                                       url=meta["url"], elapsed=meta["sec"]))


def run_core(monkeypatch, tmp_path, responses, limit=10, scope=None, **kwargs):
    """Прогон адаптера ядром на подменщике сети (сырьё — на складе в tmp_path)."""
    fetcher = zak_fetcher(*responses, scope=scope, root=tmp_path)
    fetcher.responses = _Metas()
    monkeypatch.setattr(runner, "Fetcher", lambda *args, **options: fetcher)
    spec = SourceSpec(id="ru_zakupki", title="ЕИС закупки", country="ru", kind="purchases", access="html",
                      collect=collect_purchases, user_query=True)
    return run_source(spec, "абиратерон", None, dict(fetcher.scope), tmp_path, limit, **kwargs), fetcher, spec


def read(path):
    import json
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_core_writes_notices_and_contracts_with_raw_links(monkeypatch, tmp_path):
    stats, _, _ = run_core(monkeypatch, tmp_path, [HTML] + full_script()[1:], window_days=None)
    assert (stats.records, stats.errors, stats.seen) == (8, [], 8) and stats.status == "OK"
    assert snapshot_problems(tmp_path, stats.snapshot) == (8, [])
    records = read(tmp_path / stats.snapshot)
    assert [r["extra"]["kind"] for r in records] == ["notice"] * 3 + ["contract"] * 5
    assert all(r["source"] == "ru_zakupki" and r["record_type"] == "purchase" and r["collected_at"] for r in records)
    assert all(r["extra"]["law"] and r["org"] and r["extra"]["price_rub"] and r["dates"] for r in records)
    assert all((tmp_path / r["raw_ref"]).exists() for r in records)
    contract = records[3]["extra"]
    assert contract["supplier"] == SUPPLIER and contract["items"][1]["qty"] == "360" and contract["items"][1]["unit_price"] == "699.9825"
    assert records[6]["extra"]["law"] == "223-ФЗ" and records[6]["indication"].startswith("«Абиратерон» — 5400 Штука × 705,83 ₽")
    assert all((tmp_path / r["raw_ref"]).exists() for r in records)


def test_core_cuts_snapshot_at_limit_and_flags_it(monkeypatch, tmp_path):
    stats, _, _ = run_core(monkeypatch, tmp_path, [HTML, last_page(C44, 3), EMPTY, C44_CARD, C44_ITEMS], limit=3, window_days=None)
    assert stats.records == 3 and stats.limit_reached  # 2 закупки + контракт; лишние записи ядро не пишет
    records = read(tmp_path / stats.snapshot)
    assert [r["extra"]["kind"] for r in records] == ["notice", "notice", "contract"] and stats.seen == 2 + 3


def test_core_window_keeps_only_recent_events(monkeypatch, tmp_path):
    """С фильтром на сайте ядро всё равно проверяет окно: старые закупки в срез не попадают."""
    window_start = days_ago(7)

    def notices(days: int) -> str:
        head = f'<html><body><input type="hidden" id="publishDateFrom" name="publishDateFrom" value="{ru(window_start)}">'
        # Сначала сдвигаем даты фикстуры и только потом вставляем поле окна: иначе в день,
        # когда окно начинается 27.11.2026 (только 04.12.2026), замена затирала и его значение.
        return HTML.replace("27.11.2026", ru(days_ago(days))).replace("<html><body>", head, 1)

    stats, fetcher, _ = run_core(monkeypatch, tmp_path, [notices(30), EMPTY, EMPTY], window_days=7)
    assert (stats.records, stats.windowed, stats.undated) == (0, 3, 0)
    assert any("размещённые с " + ru(window_start) in n for n in fetcher.notes)
    stats, _, _ = run_core(monkeypatch, tmp_path, [notices(1), EMPTY, EMPTY], window_days=7)
    assert (stats.records, stats.windowed) == (3, 0)  # срок подачи заявок (bid_deadline) событием не считается


def test_core_reports_changed_markup_as_fail(monkeypatch, tmp_path):
    stats, _, spec = run_core(monkeypatch, tmp_path, ["<html><body>иная разметка</body></html>", EMPTY, EMPTY], window_days=None)
    evaluate(spec, stats, tmp_path, baseline=False, previous=None)
    assert stats.status == "FAIL" and "ни карточек, ни счётчика результатов" in stats.errors[0] and stats.records == 0


# --- фикстуры без личных данных ---

@pytest.mark.parametrize("name", [
    "zakupki_search.html", "zakupki_search_p2.html", "zakupki_search_empty.html", "zakupki_contract44_search.html",
    "zakupki_contract44_card.html", "zakupki_contract44_items.html", "zakupki_contract223_search.html",
    "zakupki_contract223_card.html", "zakupki_contract223_items.html",
])
def test_fixtures_carry_no_personal_contacts(name):
    text = load_fixture(name)
    assert not re.search(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", text), "почта в фикстуре"
    assert not re.search(r"(?<!\d)(?:\+7|8)[\s\-(]*\d{3}[\s\-)]*\d{3}(?:[\s\-]*\d{2}){2}(?!\d)", text), "телефон в фикстуре"
    assert not re.search(r"контактное лицо|ФИО", text, re.I)
    card = load_fixture("zakupki_contract44_card.html")
    cells = re.findall(r"<td class=\"tableBlock__col(?: tableBlock__col_last)?\">\s*</td>", card)
    assert len(cells) == 4  # адреса, телефон и почта поставщика в фикстуре пустые
