"""ЕИС закупки (zakupki.gov.ru) — серверный HTML: поиск закупок и реестры контрактов.

Доступ (проверено 26.11.2026 и 01.12.2026): обычный GET без капчи и антибота. Нюансы:
- TLS-сертификат портала не проходит проверку в части сетей Windows — при SSLError
  Fetcher повторяет запрос без проверки и фиксирует это в заметках среза;
- официальный интеграционный REST требует учётки ЕИС — не используется.

Три поиска с одной поисковой строкой (МНН или торговое наименование), 10 карточек на
страницу, по умолчанию отсортированы по дате обновления:
  закупки         /epz/order/extendedsearch/results.html   — извещения (44-ФЗ, 223-ФЗ, …)
  контракты 44-ФЗ /epz/contract/search/results.html        — реестр контрактов
  договоры 223-ФЗ /epz/contractfz223/search/results.html   — реестр договоров

Листание — параметр pageNumber=N: ссылки «2 3 …» вызывают goToPage(N), который отправляет
ту же GET-форму с полем pageNumber (01.12.2026: страница 2 отмечена активной и содержит
другие карточки). За прогон берётся не больше MAX_PAGES страниц каждого поиска.

Отбор за недельное окно на самом сайте: во всех трёх поисках есть фильтр «Размещение» —
publishDateFrom=DD.MM.YYYY (дата размещения извещения; в реестрах — дата размещения записи
в реестре). 01.12.2026 фильтр сузил выдачу по «абиратерон» с «более 4 000» до 30 закупок,
с «более 3 900» до 36 контрактов 44-ФЗ и с 65 до 1 договора 223-ФЗ. Дата в ISO сайтом молча
игнорируется (выдача не сужается), поэтому адаптер переводит дату окна в формат сайта и
сверяет её с полем publishDateFrom в ответе; не совпало — пишет заметку, а отбор за окно
остаётся за ядром. Фильтр именно по дате размещения: запись, размещённая до окна и
обновлённая в нём, в выдачу не попадает.

Карточка закупки (запись extra.kind="notice"): объект закупки, заказчик, даты (размещено /
обновлено / окончание подачи), начальная цена, закон и способ, стадия. record_id — regNumber
из ссылки на извещение. Разметка меняется: 27.11.2026 закон и способ переехали из классов
тега в заголовок карточки, а заказчик — в отдельную ссылку под объектом закупки; у карточки
без раздела «Объект закупки» названия нет (единственный поставщик) — запись называется
«Закупка № …». Разбор понимает обе разметки.

Контракт (запись extra.kind="contract", record_id — реестровый номер): номер, заказчик,
цена, стадия и даты берутся из карточки поиска; поставщик, статус, способ и позиции — из
страниц карточки (по две на контракт, пока включены карточки — --no-details их отключает):
  44-ФЗ  contractCard/common-info.html?reestrNumber=…            — поставщик (таблица «Информация
         о поставщиках»), статус, способ, № извещения, даты исполнения;
         payment-info-and-target-of-order.html?reestrNumber=…&contractInfoId=… — позиции
         (table#contract_subjects): название, ОКПД2, количество и единица измерения, цена за
         единицу, сумма, НДС; для лекарств — МНН, признак ЖНВЛП, торговое наименование, № РУ,
         форма, дозировка, держатель РУ, производитель и страна. Состав колонок у контрактов
         различается, поэтому колонки находятся по заголовкам; на самой вкладке видно только
         10 позиций, остальные сайт подгружает фрагментом
         payment-info-and-target-of-order-list.html?reestrNumber=…&contractInfoId=…&page=1&pageSize=50 —
         его адаптер и читает (01.12.2026: 18 позиций из 18); contractInfoId — id из карточки поиска;
  223-ФЗ contractfz223/card/contract-info.html?reestrNumber=…     — предмет, способ закупки, № извещения;
         contract-subject.html?reestrNumber=…                    — цена, сроки, позиции (div#positions-wrapper).

Известные ограничения: поставщик договора 223-ФЗ в реестре не публикуется (есть только в
прикреплённом документе) — extra.supplier пуст; в форме реестра контрактов есть фильтр 94-ФЗ,
но контракты 94-ФЗ в выдаче не встречались, поэтому law всего реестра — «44-ФЗ»; поиск идёт
по всем позициям записи, поэтому многопозиционный контракт попадает в выдачу, если запрос
есть хотя бы в одной позиции; телефоны, почты и ФИО индивидуальных предпринимателей из
карточек в запись не берутся.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from lxml import html

from ..contract import Record

SITE = "https://zakupki.gov.ru"
SEARCH_URL = SITE + "/epz/order/extendedsearch/results.html"
CONTRACT44_SEARCH_URL = SITE + "/epz/contract/search/results.html"
CONTRACT223_SEARCH_URL = SITE + "/epz/contractfz223/search/results.html"
CONTRACT44_CARD_URL = SITE + "/epz/contract/contractCard/common-info.html"
CONTRACT44_ITEMS_URL = SITE + "/epz/contract/contractCard/payment-info-and-target-of-order.html"
CONTRACT44_ITEMS_LIST_URL = SITE + "/epz/contract/contractCard/payment-info-and-target-of-order-list.html"
CONTRACT223_CARD_URL = SITE + "/epz/contractfz223/card/contract-info.html"
CONTRACT223_ITEMS_URL = SITE + "/epz/contractfz223/card/contract-subject.html"
DEFAULT_QUERY = "абиратерон"
PAGE_SIZE = 10        # карточек на странице выдачи
MAX_PAGES = 5         # страниц одного поиска за прогон — чтобы не качать портал
MAX_ITEMS = 50        # позиций контракта в записи — столько сайт отдаёт фрагментом позиций за раз

# Законы закупки по классам тегов на карточке (разметка до 27.11.2026)
LAW_TAGS = {
    "fz44_tag": "44-ФЗ",
    "fz223_tag": "223-ФЗ",
    "fz94_tag": "94-ФЗ",
    "ppRf615_tag": "ПП-615",
}
LAW_IN_TITLE = re.compile(r"^((?:44|223|94)-ФЗ|ПП-615)\s+(.+)$")
RU_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})")
IP_TITLE = re.compile(r"^(Индивидуальный\s+предприниматель|ИП)\b", re.I)


@dataclass(frozen=True)
class _Search:
    """Один поиск ЕИС: адрес, название в заметках и закон (для реестров контрактов)."""

    what: str
    url: str
    law: str | None = None


NOTICE_SEARCH = _Search("поиск закупок", SEARCH_URL)
CONTRACT44_SEARCH = _Search("реестр контрактов 44-ФЗ", CONTRACT44_SEARCH_URL, "44-ФЗ")
CONTRACT223_SEARCH = _Search("реестр договоров 223-ФЗ", CONTRACT223_SEARCH_URL, "223-ФЗ")

# Даты карточки поиска в реестрах: слово заголовка → ключ записи
CONTRACT_DATE_KEYS = (
    ("заключение", "signed"),
    ("срок исполнения", "execution"),   # одна дата — окончание исполнения; «с — по» — начало и окончание
    ("размещен", "published"),          # «Размещено», «Размещен контракт в реестре контрактов»
    ("обновлен", "updated"),            # «Обновлено», «Обновлен контракт в реестре контрактов»
)


# --- общие помощники ---

def _iso_from_ru_date(value: str) -> str | None:
    m = RU_DATE.search(value)
    if m:
        dd, mm, yyyy = m.groups()
        return f"{yyyy}-{mm}-{dd}"
    return None


def _ru_date_from_iso(value: str) -> str | None:
    """Дата окна в формате сайта (2026-11-24 → 24.11.2026); не ISO — None, фильтр не передаётся."""
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value or "")
    return f"{m.group(3)}.{m.group(2)}.{m.group(1)}" if m else None


def _doc(page_html: str):
    return html.fromstring((page_html or "").strip() or "<html></html>")


def _text(node) -> str:
    return re.sub(r"\s+", " ", node.text_content() or "").strip()


def _spaced(node) -> str:
    """Текст с пробелом между соседними тегами («<span>250</span><span>МГ</span>» → «250 МГ»)."""
    return re.sub(r"\s+", " ", " ".join(piece.strip() for piece in node.itertext() if piece.strip())).strip()


def _number(value: str) -> str | None:
    """Число с сайта в строку: «7 200» → «7200», «1 814,0565833» → «1814.0565833», «540 000,00» → «540000.00»."""
    m = re.search(r"(\d+(?:[\s\xa0]\d{3})*)(?:,(\d+))?", value or "")
    if not m:
        return None
    whole = re.sub(r"[\s\xa0]", "", m.group(1))
    return f"{whole}.{m.group(2)}" if m.group(2) else whole


def _rub(value: str) -> str:
    """Число записи — в привычную запись рубля: «699.9825» → «699,98»."""
    return f"{float(value):,.2f}".replace(",", " ").replace(".", ",")


def _qty_unit(text: str) -> tuple[str | None, str | None]:
    """«7 200 ШТ (таблетка)» → («7200», «ШТ (таблетка)»)."""
    m = re.match(r"\s*([\d\s\xa0]+(?:,\d+)?)\s*(.*)$", text or "")
    if not m:
        return None, (text or "").strip() or None
    return _number(m.group(1)), (m.group(2).strip() or None)


def _strip_number(text: str) -> str:
    """«№ 26126907», «Договор №32616548377» → «26126907», «32616548377»."""
    return re.sub(r"^\s*(?:(?:Договор|Контракт)\s*)?№\s*", "", text or "").strip()


def _absolute(href: str | None) -> str | None:
    href = (href or "").strip()
    if not href:
        return None
    return href if href.startswith("http") else SITE + href


def _fill(target: dict, values: dict) -> None:
    """Дополняет словарь разобранными полями, не затирая уже заполненные пустыми."""
    for key, value in values.items():
        if value not in (None, "", [], {}):
            target[key] = value


# --- страница выдачи: счётчик, листание, подтверждение фильтра ---

def _total(doc) -> int | None:
    """Сколько записей сайт нашёл: «30 записей» → 30; «более 4 000 записей» → нижняя оценка 4000."""
    nodes = doc.xpath('//*[contains(@class,"search-results__total")]')
    m = re.search(r"\d[\d\s\xa0]*", _text(nodes[0])) if nodes else None
    return int(re.sub(r"\D", "", m.group(0))) if m else None


def parse_total(page_html: str) -> int | None:
    """Число записей по запросу из счётчика выдачи; None — счётчика в ответе нет."""
    return _total(_doc(page_html))


def _next_page(doc, page_no: int) -> int | None:
    """Номер следующей страницы выдачи по блоку «1 2 3 … 100»; None — выдача кончилась."""
    numbers = [int(a.get("data-pagenumber")) for a in doc.xpath('//ul[contains(@class,"pages")]//a[@data-pagenumber]')
               if (a.get("data-pagenumber") or "").strip().isdigit()]
    later = [n for n in numbers if n > page_no]
    return min(later) if later else None


def _echo(doc, name: str) -> str | None:
    values = doc.xpath(f'//input[@name="{name}"]/@value')
    return values[0].strip() if values else None


# --- карточки закупок ---

def _section(block, label_prefix: str):
    """Секция карточки по началу заголовка («Объект закупки», «Организация…»)."""
    for b in block.xpath('.//*[contains(@class,"registry-entry__body-block")]'):
        titles = b.xpath('.//*[contains(@class,"registry-entry__body-title")]')
        if titles and _text(titles[0]).lower().startswith(label_prefix.lower()):
            return b
    return None


def _field(block, label_prefix: str) -> str:
    """Значение секции: текст значения, а если его нет — весь текст секции без заголовка."""
    section = _section(block, label_prefix)
    if section is None:
        return ""
    value = section.xpath('.//*[contains(@class,"registry-entry__body-value")]')
    if value:
        return _text(value[0])
    label = _text(section.xpath('.//*[contains(@class,"registry-entry__body-title")]')[0])
    return _text(section).replace(label, "", 1).strip()


def _section_value(block, label_prefix: str) -> str:
    """Текст секции карточки — значение или ссылка организации, без заголовка."""
    section = _section(block, label_prefix)
    if section is None:
        return ""
    for cls in ("registry-entry__body-href", "registry-entry__body-value"):
        nodes = section.xpath(f'.//*[contains(@class,"{cls}")]')
        if nodes:
            return _text(nodes[0])
    return _field(block, label_prefix)


def _parse_price(block) -> str | None:
    nodes = block.xpath('.//*[contains(@class,"price-block__value") or contains(@class,"price-block")]')
    for node in nodes:
        m = re.search(r"(\d[\d\s\xa0]{3,}(?:,\d{2})?)", node.text_content() or "")
        if m:
            return re.sub(r"[\s\xa0]", "", m.group(1)).replace(",", ".")
    return None


def _parse_card(block) -> Record | None:
    links = block.xpath('.//a[contains(@href,"common-info.html?regNumber=")]')
    url = reg_id = None
    for a in links:
        href = (a.get("href") or "").strip()
        m = re.search(r"regNumber=(\d+)", href)
        if m:
            reg_id = m.group(1)
            url = href if href.startswith("http") else f"{SITE}{href}"
            break
    if not reg_id:
        return None

    head = block.xpath('.//*[contains(@class,"registry-entry__header-top__title")]')
    law = method = None
    if head:
        m = LAW_IN_TITLE.match(_text(head[0]))  # «44-ФЗ Электронный аукцион»
        if m:
            law, method = m.group(1), m.group(2)
    if law is None:  # прежняя разметка: закон — класс тега
        cls = " ".join(block.xpath(".//*[self::div or self::span]//@class")[:400])
        law = next((ru for tag, ru in LAW_TAGS.items() if tag in cls), None)
    stage = block.xpath('.//*[contains(@class,"registry-entry__header-mid__title")]')
    customer = block.xpath('.//*[contains(@class,"registry-entry__body-href")]')

    dates = {}
    for t, v in zip(
        block.xpath('.//*[contains(@class,"data-block__title")]'),
        block.xpath('.//*[contains(@class,"data-block__value")]'),
    ):
        name = _text(t).lower()
        iso = _iso_from_ru_date(_text(v))
        if not iso:
            continue
        if "размещено" in name:
            dates["placed"] = iso
        elif "обновлено" in name:
            dates["updated"] = iso
        elif "окончание" in name:
            dates["bid_deadline"] = iso  # будущий срок подачи заявок — не событие
        elif "определение поставщика" in name:
            dates["award"] = iso

    return Record(
        record_id=reg_id,
        url=url or "",
        title=_field(block, "Объект закупки") or f"Закупка № {reg_id}",
        org=(_text(customer[0]) if customer else "") or _field(block, "Организация") or None,
        dates=dates,
        extra={
            "kind": "notice",
            "law": law,
            "method": method,
            "stage": _text(stage[0]) if stage else None,
            "price_rub": _parse_price(block),
        },
    )


def _cards(doc, raw_ref: str | None = None) -> list[Record]:
    cards = []
    for block in doc.xpath('//*[contains(@class,"search-registry-entry-block")]'):
        record = _parse_card(block)
        if record is not None:
            record.raw_ref = raw_ref
            cards.append(record)
    return cards


def parse_cards(page_html: str) -> list[Record]:
    """Карточки закупок страницы выдачи (без ссылок на сырой ответ)."""
    return _cards(_doc(page_html))


# --- карточки поиска в реестрах контрактов ---

def _contract_dates(block) -> dict[str, str]:
    dates = {}
    for title, value in zip(
        block.xpath('.//*[contains(@class,"data-block__title")]'),
        block.xpath('.//*[contains(@class,"data-block__value")]'),
    ):
        key = next((key for word, key in CONTRACT_DATE_KEYS if word in _text(title).lower()), None)
        parts = RU_DATE.findall(_text(value))
        if not key or not parts:
            continue
        iso = [f"{yyyy}-{mm}-{dd}" for dd, mm, yyyy in parts]
        if key == "execution":  # плановые сроки — событием не считаются (суффиксы _start/_end в ядре)
            dates["execution_end"] = iso[-1]
            if len(iso) > 1:
                dates["execution_start"] = iso[0]
        else:
            dates[key] = iso[0]
    return dates


def _parse_contract_card(block, law: str, meta: dict) -> Record | None:
    links = block.xpath('.//*[contains(@class,"registry-entry__header-mid__number")]//a[contains(@href,"reestrNumber=")]')
    m = re.search(r"reestrNumber=(\d+)", links[0].get("href") or "") if links else None
    if not m:
        return None
    reg = m.group(1)
    word = "Контракт" if law == "44-ФЗ" else "Договор"
    stage = block.xpath('.//*[contains(@class,"registry-entry__header-mid__title")]')
    customer = _section_value(block, "Заказчик")
    contract_no = _strip_number(_field(block, "Контракт" if law == "44-ФЗ" else "Номер договора"))
    subject = method = purchase_no = purchase_url = None
    items_total = None
    for item in block.xpath('.//*[contains(@class,"lots-wrap-content__body--item")]'):
        title = item.xpath('.//*[contains(@class,"lots-wrap-content__body__title")]')
        values = item.xpath('.//*[contains(@class,"lots-wrap-content__body__val")]')
        if not title or not values:
            continue
        label = _text(title[0]).lower()
        text = _text(values[0])
        if label.startswith("объекты закупки"):
            shown = re.search(r"Посмотреть все\s*\((\d+)\)", text)
            items_total = int(shown.group(1)) if shown else None
            subject = re.sub(r"\s*Посмотреть все\s*\(\d+\)", "", text).strip() or None
        elif label.startswith("реквизиты закупки"):
            notice = item.xpath('.//a[contains(@href,"order/notice")]')
            if notice:
                m3 = re.search(r"regNumber=(\d+)", notice[0].get("href") or "")
                purchase_no = m3.group(1) if m3 else None
                purchase_url = _absolute(notice[0].get("href"))
                text = text.replace(_text(notice[0]), "")
            method = re.sub(r"\s*\([^()]*извещение размещено[^()]*\)", "", text).strip(" №") or None
    if subject and items_total and items_total > 1:
        subject += f" (всего позиций: {items_total})"

    record = Record(
        record_id=reg,
        url=_absolute(links[0].get("href")) or "",
        title=subject or f"{word} № {contract_no or reg}",
        org=customer or None,
        dates=_contract_dates(block),
        extra={
            "kind": "contract",
            "law": law,
            "contract_no": contract_no or None,
            "purchase_no": purchase_no,
            "purchase_url": purchase_url,
            "stage": _text(stage[0]) if stage else None,
            "price_rub": _parse_price(block),
            "method": method,
            "customer": customer or None,
            "supplier": None,
            "supplier_inn": None,
            "items_total": items_total,
            "items": None,
        },
    )
    entity = block.xpath('.//input[contains(@class,"entityId")]/@value')
    meta[reg] = {"entity_id": entity[0].strip() if entity else None, "titled": bool(subject)}
    return record


def _contract_cards(doc, law: str, meta: dict | None = None, raw_ref: str | None = None) -> list[Record]:
    meta = {} if meta is None else meta
    cards = []
    for block in doc.xpath('//*[contains(@class,"search-registry-entry-block")]'):
        record = _parse_contract_card(block, law, meta)
        if record is not None:
            record.raw_ref = raw_ref
            cards.append(record)
    return cards


def parse_contract_cards(page_html: str, law: str) -> list[Record]:
    """Карточки поиска в реестре (law — «44-ФЗ» или «223-ФЗ»): записи без поставщика и позиций."""
    return _contract_cards(_doc(page_html), law)


# --- карточка контракта 44-ФЗ: разделы «заголовок → значение» и таблица поставщиков ---

def _sections(node) -> dict[str, str]:
    """Разделы внутри узла: section__title и соседний section__info (при повторе заголовка — первый)."""
    out: dict[str, str] = {}
    for section in node.xpath('.//section[contains(@class,"section")]'):
        title = section.xpath('./*[contains(@class,"section__title")]')
        info = section.xpath('./*[contains(@class,"section__info")]')
        if title and info:
            out.setdefault(_text(title[0]), _text(info[0]))
    return out


def _pick(sections: dict[str, str], label: str) -> str | None:
    """Значение раздела, заголовок которого равен словосочетанию или начинается с него."""
    for title, value in sections.items():
        if title.lower().startswith(label.lower()):
            return value or None
    return None


def _organization(text: str) -> tuple[str | None, str | None]:
    """Название организации и ИНН из ячейки «Организация». ИП — физическое лицо: ФИО не сохраняется."""
    m = re.search(r"ИНН\s*[:\s]\s*(\d{9,12})", text)
    inn = m.group(1) if m else None
    name = re.split(r"\bИНН\b", text)[0].strip(" ,;")
    if IP_TITLE.match(name):
        return "Индивидуальный предприниматель" + (f" (ИНН {inn})" if inn else ""), inn
    return name or None, inn


def _suppliers(doc) -> tuple[str | None, str | None]:
    """Поставщики из таблицы «Информация о поставщиках» (ячейка «Организация»); телефоны и почты не берутся."""
    names, inns = [], []
    for row in doc.xpath('//table[contains(@class,"blockInfo__table")][.//th[contains(.,"Организация")]]/tbody/tr'):
        cell = row.xpath("./td[1]")
        if not cell:
            continue
        name, inn = _organization(_text(cell[0]))
        if name:
            names.append(name)
        if inn:
            inns.append(inn)
    return "; ".join(names) or None, "; ".join(inns) or None


def parse_contract44_card(card_html: str) -> dict:
    """Карточка контракта 44-ФЗ: поставщик, статус, способ, № извещения, даты и адрес вкладки позиций.
    recognized=False — на странице нет разделов карточки (разметка изменилась или это не карточка)."""
    doc = _doc(card_html)
    sections = _sections(doc)
    supplier, supplier_inn = _suppliers(doc)
    notice = doc.xpath('//a[contains(@href,"order/notice")][contains(@href,"regNumber=")]')
    m = re.search(r"regNumber=(\d+)", notice[0].get("href") or "") if notice else None
    tab = doc.xpath('//*[contains(@class,"tabsNav__item")][contains(normalize-space(.),"Платежи и объекты закупки")]')
    dates = {}
    for title, key in (("Дата заключения контракта", "signed"), ("Дата начала исполнения контракта", "execution_start"),
                       ("Дата окончания исполнения контракта", "execution_end")):
        iso = _iso_from_ru_date(_pick(sections, title) or "")
        if iso:
            dates[key] = iso
    notice_no = _strip_number(_pick(sections, "Номер извещения об осуществлении закупки") or "")
    return {
        "recognized": _pick(sections, "Статус контракта") is not None,
        "supplier": supplier,
        "supplier_inn": supplier_inn,
        "stage": _pick(sections, "Статус контракта"),
        "method": _pick(sections, "Способ определения поставщика"),
        "contract_no": _strip_number(_pick(sections, "Номер контракта") or "") or None,
        "price_rub": _number(_pick(sections, "Цена контракта") or ""),
        "purchase_no": m.group(1) if m else (notice_no or None),
        "purchase_url": _absolute(notice[0].get("href")) if notice and m else None,
        "dates": dates,
        "items_url": _absolute(tab[0].get("href")) if tab else None,
    }


# --- позиции контракта 44-ФЗ (table#contract_subjects) ---

DRUG_KEYS = (
    ("Международное непатентованное", "inn"),
    ("Признак включения лекарственного препарата", "vital"),
    ("Наименование держателя или владельца РУ", "ru_holder"),
    ("Наименование производителя", "manufacturer"),
    ("Страна производителя", "manufacturer_country"),
    ("Вид первичной упаковки", "pack_primary"),
    ("Количество лекарственных форм в первичной упаковке", "pack_primary_qty"),
    ("Количество потребительских единиц в потребительской упаковке", "pack_consumer_qty"),
    ("Страна происхождения", "origin_country"),
)


def _drug_details(row) -> dict:
    """Скрытая строка под позицией: сведения о лекарстве и таблица торговых наименований."""
    sections = _sections(row)
    out = {key: _pick(sections, title) for title, key in DRUG_KEYS}
    for trade in row.xpath(".//table//tbody/tr"):
        if (trade.get("class") or "").strip().startswith("contractSubjectDrugInfo"):
            continue
        cells = trade.xpath('./td[contains(@class,"tableBlock__col")]')
        if len(cells) >= 5:  # торговое наименование, № РУ, форма, дозировка, количество в потребительской единице
            out.update({
                "trade_name": _text(cells[0]),
                "reg_number": _text(cells[1]),
                "form": _text(cells[2]),
                "dose": _spaced(cells[3]),
                "qty_consumer": _number(_text(cells[4])),
            })
            break
    return {key: value for key, value in out.items() if value not in (None, "")}


# Колонки таблицы позиций: ключ записи → с каких слов начинается заголовок (состав колонок различается)
ITEM_COLUMNS = (
    ("name", ("Наименование объекта закупки", "Наименование товаров")),
    ("okpd2", ("Позиции по КТРУ", "ОКПД2")),
    ("qty", ("Количество товара", "Количество (объем)")),
    ("unit_price", ("Цена за единицу",)),
    ("origin", ("Страна происхождения товара",)),
    ("sum", ("Сумма",)),
)


def _item_columns(table) -> tuple[dict[str, int], int]:
    """Номера колонок таблицы позиций по заголовкам и число колонок."""
    headers = table.xpath("./thead/tr/th")
    columns = {}
    for position, header in enumerate(headers):
        label = _text(header).lower()
        for key, starts in ITEM_COLUMNS:
            if key not in columns and label.startswith(tuple(start.lower() for start in starts)):
                columns[key] = position
    return columns, len(headers)


def _parse_items_table(table) -> list[dict]:
    """Строки таблицы позиций (колонки — по заголовкам). Под позицией может идти скрытая строка
    со сведениями о лекарстве — она шире одной колонки и строкой позиции не считается."""
    columns, width = _item_columns(table)
    if "name" not in columns or width < 4:
        raise RuntimeError("в таблице позиций не найдены заголовки колонок — разметка могла измениться")

    def cell(row, key: str) -> str:
        return _text(row.xpath("./td")[columns[key]]) if key in columns else ""

    items = []
    for row in table.xpath("./tbody/tr"):
        if len(row.xpath("./td")) != width:
            continue
        node = row.xpath("./td")[columns["name"]]
        lines = [(node.text or "").strip()] + [_text(div) for div in node.xpath("./div")]
        first = next((i for i, line in enumerate(lines) if line), 0)
        name = re.sub(r"^\s*\d+\.\s*", "", lines[first])
        name = re.split(r"Тип объекта закупки\s*:", name)[0].strip()
        if not name:
            name = re.split(r"Тип объекта закупки\s*:|Страна происхождения\s*:", _text(node))[0].strip()
        if not name:
            continue
        sum_text = cell(row, "sum")
        vat = re.search(r"НДС:\s*(.+)$", sum_text)
        item = {
            "name": name,
            "okpd2": cell(row, "okpd2") or None,
            "qty": _qty_unit(cell(row, "qty"))[0],
            "unit": _qty_unit(cell(row, "qty"))[1],
            "unit_price": _number(cell(row, "unit_price")),
            "sum": _number(sum_text),
            "vat": vat.group(1).strip() if vat else None,
            "origin_country": re.split(r"[,:]", cell(row, "origin"))[0].strip() or None,
        }
        if len(lines) > first + 1 and lines[first + 1] and not lines[first + 1].startswith("Тип объекта закупки"):
            item["note"] = lines[first + 1]  # серая строка под названием: «Страна происхождения: …»
        detail = row.xpath("following-sibling::tr[1]")
        if detail and len(detail[0].xpath("./td")) != width:
            item.update(_drug_details(detail[0]))
        items.append({key: value for key, value in item.items() if value is not None})
    return items[:MAX_ITEMS]


def parse_contract44_items(items_html: str) -> list[dict]:
    """Позиции контракта 44-ФЗ из таблицы «Объекты закупки»: название, ОКПД2, количество и единица
    измерения, цена за единицу, сумма, НДС; для лекарств — сведения из строки под позицией.
    Таблицы нет — исключение: карточка без позиций не бывает, значит изменилась разметка."""
    doc = _doc(items_html)
    tables = (doc.xpath('//table[@id="contract_subjects"]')
              or doc.xpath('//table[.//th[starts-with(normalize-space(.),"Наименование объекта закупки")]]'))
    if not tables:
        raise RuntimeError("на вкладке позиций контракта нет таблицы «Объекты закупки» — разметка могла измениться")
    return _parse_items_table(tables[0])


# --- договор 223-ФЗ: карточка и вкладка «Информация о предмете договора» ---

def parse_contract223_card(card_html: str) -> dict:
    """Карточка договора 223-ФЗ: предмет, способ закупки, № извещения, дата заключения, стадия."""
    doc = _doc(card_html)
    sections = _sections(doc)
    notice = doc.xpath('//a[contains(@href,"notice223/common-info.html")][contains(@href,"regNumber=")]')
    m = re.search(r"regNumber=(\d+)", notice[0].get("href") or "") if notice else None
    state = doc.xpath('//*[contains(@class,"cardMainInfo__state")]')
    iso = _iso_from_ru_date(_pick(sections, "Дата заключения договора") or "")
    return {
        "recognized": _pick(sections, "Номер договора") is not None,
        "subject": _pick(sections, "Предмет договора"),
        "method": _pick(sections, "Способ закупки"),
        "purchase_no": m.group(1) if m else None,
        "purchase_url": _absolute(notice[0].get("href")) if notice and m else None,
        "stage": _text(state[0]) if state else None,
        "dates": {"signed": iso} if iso else {},
    }


def parse_contract223_items(items_html: str) -> tuple[list[dict], dict]:
    """Вкладка предмета договора 223-ФЗ: (позиции, цена и сроки). Позиция — название, ОКПД2,
    количество и единица измерения, цена за единицу, страна происхождения; суммы у позиции нет.
    Блока позиций нет — исключение: значит изменилась разметка."""
    doc = _doc(items_html)
    wrapper = doc.xpath('//*[@id="positions-wrapper"]')
    if not wrapper:
        raise RuntimeError("на вкладке предмета договора 223-ФЗ нет блока позиций — разметка могла измениться")
    tables = wrapper[0].xpath(".//table[thead]")
    if not tables:
        raise RuntimeError("в блоке позиций договора 223-ФЗ нет таблицы — разметка могла измениться")
    items = _parse_items_table(tables[0])
    sections = _sections(doc)
    totals = {"price_rub": _number(_pick(sections, "Цена договора") or ""), "dates": {}}
    for title, key in (("Дата начала исполнения договора", "execution_start"),
                       ("Дата окончания исполнения договора", "execution_end")):
        iso = _iso_from_ru_date(_pick(sections, title) or "")
        if iso:
            totals["dates"][key] = iso
    return items[:MAX_ITEMS], totals


# --- сборка ---

def _search(fetcher, search: _Search, query: str, budget: int, date_from: str | None, parse) -> tuple[list, int | None, list]:
    """Страницы выдачи одного поиска, пока не набрано budget+1 записей или не кончилась выдача.

    Возвращает (записи в пределах бюджета, сколько всего найдено, записи сверх бюджета):
    лишняя запись нужна ядру, чтобы отметить срез как обрезанный лимитом.
    """
    if budget <= 0:
        return [], None, []
    collected: list = []
    known: set[str] = set()
    total = None
    want_more = False
    for page_no in range(1, MAX_PAGES + 1):
        params = {"searchString": query, "pageNumber": page_no}
        if date_from:
            params["publishDateFrom"] = date_from
        response = fetcher.get(search.url, params=params, suffix=".html")
        if response.status != 200:
            raise RuntimeError(f"ЕИС, {search.what}: HTTP {response.status}")
        doc = _doc(response.text)
        if page_no == 1:
            total = _total(doc)
            counter = doc.xpath('//*[contains(@class,"search-results__total")]')
            note = f"ЕИС, {search.what}: по запросу {query!r} найдено: {_text(counter[0]) if counter else 'неизвестно сколько'}"
            if date_from:
                if _echo(doc, "publishDateFrom") == date_from:
                    note += f", размещённые с {date_from}"
                else:
                    note += f"; фильтр даты размещения (с {date_from}) сайтом не подтверждён — отбор за окно делает ядро"
            fetcher.note(note)
        items = parse(doc, response.raw_path)
        if page_no == 1 and not items:
            if total is None and not doc.xpath('//input[@name="pageNumber"]'):
                raise RuntimeError(f"ЕИС, {search.what}: в ответе нет ни карточек, ни счётчика результатов — "
                                   "разметка могла измениться или сайт закрыл доступ")
            if total:
                raise RuntimeError(f"ЕИС, {search.what}: сайт сообщает о {total} записях, "
                                   "но ни одна карточка не разобрана — разметка могла измениться")
        fresh = [item for item in items if str(item.record_id) not in known]
        known.update(str(item.record_id) for item in fresh)
        collected.extend(fresh)
        if not fresh or len(collected) > budget:
            break
        if total is not None and len(collected) >= total:
            break
        if len(items) < PAGE_SIZE and _next_page(doc, page_no) is None:
            break
        if page_no == MAX_PAGES:
            want_more = True
    if want_more:
        fetcher.note(f"ЕИС, {search.what}: выдано {MAX_PAGES} страниц — больше за прогон не берётся")
    return collected[:budget], total, collected[budget:]


def _get_page(fetcher, url: str, params: dict | None, what: str) -> tuple[str, str] | None:
    """Страница карточки: (html, raw_ref); HTTP 404 — None с заметкой, остальные сбои — исключение."""
    response = fetcher.get(url, params=params, suffix=".html")
    if response.status == 404:
        fetcher.note(f"ЕИС: {what} — HTTP 404, запись без её сведений")
        return None
    if response.status != 200:
        raise RuntimeError(f"ЕИС, {what}: HTTP {response.status}")
    return response.text, response.raw_path


def _item_line(item: dict) -> str:
    """Позиция одной строкой: «АБИРАТЕРОН: ТАБЛЕТКИ, 250 мг — 360 ШТ (таблетка) × 699,98 ₽»."""
    line = item.get("name") or ""
    if item.get("qty"):
        line += " — " + item["qty"] + (f" {item['unit']}" if item.get("unit") else "")
    if item.get("unit_price"):
        line += f" × {_rub(item['unit_price'])} ₽"
    return line


def _summarize(record: Record, query: str, items: list[dict]) -> None:
    """Поле indication — позиции с объёмом и ценой; первыми идут позиции с запросом."""
    if not items:
        return
    ordered = sorted(items, key=lambda item: query.lower() not in (item.get("name") or "").lower())
    record.indication = "; ".join(_item_line(item) for item in ordered[:3])
    if len(items) > 3:
        record.indication += f"; ещё {len(items) - 3}"


def _attach_items(record: Record, items: list[dict]) -> None:
    """Позиции в запись; счётчик позиций — больший из карточки поиска («Посмотреть все (N)») и разобранных."""
    record.extra["items"] = items
    record.extra["items_total"] = max(record.extra.get("items_total") or 0, len(items)) or None


def _retitle(record: Record, query: str, items: list[dict], word: str) -> None:
    """Название многопозиционного контракта, в заголовке которого нет запроса, — позиции с запросом:
    на карточке поиска видна только первая позиция, а контракт найден по другой."""
    hits = [item["name"] for item in items if query.lower() in (item.get("name") or "").lower()]
    if len(items) > 1 and hits and query.lower() not in record.title.lower():
        number = record.extra.get("contract_no") or record.record_id
        total = record.extra.get("items_total") or len(items)
        record.title = f"{'; '.join(hits[:2])} ({word.lower()} № {number}, всего позиций: {total})"


def _enrich_contract44(fetcher, record: Record, meta: dict, stats: dict) -> None:
    """Карточка контракта 44-ФЗ (поставщик, статус, способ, № извещения) и вкладка позиций."""
    reg = record.record_id
    page = _get_page(fetcher, CONTRACT44_CARD_URL, {"reestrNumber": reg}, f"карточка контракта {reg}")
    if page is None:
        stats["card44_missing"] += 1
        return
    info = parse_contract44_card(page[0])
    if not info["recognized"]:
        stats["card44_broken"] += 1
        fetcher.note(f"ЕИС: карточка контракта {reg} не разобрана — нет раздела «Статус контракта»")
        return
    stats["card44_ok"] += 1
    record.raw_ref = page[1]
    dates, items_url = info.pop("dates"), info.pop("items_url")
    info.pop("recognized")
    _fill(record.extra, info)
    for key, value in dates.items():
        record.dates.setdefault(key, value)
    entity = meta.get("entity_id")
    # Фрагмент позиций отдаёт до MAX_ITEMS строк; вкладка целиком показывает только первые 10 — запасной путь
    items_url = (f"{CONTRACT44_ITEMS_LIST_URL}?reestrNumber={reg}&contractInfoId={entity}&page=1&pageSize={MAX_ITEMS}"
                 if entity else items_url)
    if not items_url:
        stats["items44_broken"] += 1
        fetcher.note(f"ЕИС: у контракта {reg} нет адреса вкладки позиций — позиции не получены")
        return
    page = _get_page(fetcher, items_url, None, f"позиции контракта {reg}")
    if page is None:
        stats["items44_missing"] += 1
        return
    try:
        items = parse_contract44_items(page[0])
    except RuntimeError as exc:
        stats["items44_broken"] += 1
        fetcher.note(f"ЕИС: позиции контракта {reg} не разобраны — {exc}")
        return
    stats["items44_ok"] += 1
    record.raw_ref = page[1]
    _attach_items(record, items)
    _retitle(record, stats["query"], items, "Контракт")
    _summarize(record, stats["query"], items)


def _enrich_contract223(fetcher, record: Record, meta: dict, stats: dict) -> None:
    """Карточка договора 223-ФЗ (предмет, способ, № извещения) и вкладка предмета с позициями."""
    reg = record.record_id
    page = _get_page(fetcher, CONTRACT223_CARD_URL, {"reestrNumber": reg}, f"карточка договора {reg}")
    if page is not None:
        info = parse_contract223_card(page[0])
        if not info["recognized"]:
            stats["card223_broken"] += 1
            fetcher.note(f"ЕИС: карточка договора {reg} не разобрана — нет раздела «Номер договора»")
        else:
            stats["card223_ok"] += 1
            record.raw_ref = page[1]
            dates = info.pop("dates")
            subject = info.pop("subject")
            info.pop("recognized")
            if not meta.get("titled") and subject:
                record.title = subject
            _fill(record.extra, info)
            for key, value in dates.items():
                record.dates.setdefault(key, value)
    else:
        stats["card223_missing"] += 1
    page = _get_page(fetcher, CONTRACT223_ITEMS_URL, {"reestrNumber": reg}, f"предмет договора {reg}")
    if page is None:
        stats["items223_missing"] += 1
        return
    try:
        items, totals = parse_contract223_items(page[0])
    except RuntimeError as exc:
        stats["items223_broken"] += 1
        fetcher.note(f"ЕИС: предмет договора {reg} не разобран — {exc}")
        return
    stats["items223_ok"] += 1
    record.raw_ref = page[1]
    _attach_items(record, items)
    _fill(record.extra, {"price_rub": totals["price_rub"]})
    for key, value in totals["dates"].items():
        record.dates.setdefault(key, value)
    if not meta.get("titled") and record.title.startswith("Договор № ") and len(items) == 1:
        record.title = items[0]["name"]  # предмет не разобрался — название единственной позиции
    _retitle(record, stats["query"], items, "Договор")
    _summarize(record, stats["query"], items)


def _new_stats(query: str) -> dict:
    return {"query": query, **{f"{part}{law}_{state}": 0 for law in ("44", "223") for part in ("card", "items")
                               for state in ("ok", "broken", "missing")}}


def collect_purchases(query: str, fetcher, limit: int):
    """Запрос = поисковая строка ЕИС (МНН или торговое наименование лекарства).

    Лимит делится пополам между закупками и контрактами; в контрактах сначала реестр 44-ФЗ,
    остаток — реестр договоров 223-ФЗ; недобранное одним поиском переходит следующему.
    Сверх лимита выдаётся одна лишняя запись, чтобы ядро отметило срез как обрезанный.
    Пока включены карточки (--no-details отключает) — по два запроса на контракт: карточка и позиции.
    Начало недельного окна — fetcher.scope["window_start"] (ISO-дата или None): с ним поиск
    ЕИС отбирает записи, размещённые не раньше, на самом сайте.
    """
    q = (query or "").strip() or DEFAULT_QUERY
    date_from = _ru_date_from_iso(fetcher.scope.get("window_start") or "")
    details = fetcher.scope.get("details", True)
    stats = _new_stats(q)
    errors: list[str] = []
    seen = 0
    overflow: list[Record] = []
    meta44: dict = {}
    meta223: dict = {}

    def guarded(call, empty):
        """Этап сбора: ошибка не обрывает остальные поиски, а собирается в общий отчёт."""
        try:
            return call()
        except RuntimeError as exc:
            errors.append(str(exc))
            return empty

    notices, total, rest = guarded(
        lambda: _search(fetcher, NOTICE_SEARCH, q, limit - limit // 2, date_from, _cards), ([], None, []))
    seen += total if total is not None else len(notices)
    overflow += rest[:1]

    contract_budget = limit - len(notices)
    contracts44, total = [], None
    if contract_budget > 0:
        contracts44, total, rest = guarded(
            lambda: _search(fetcher, CONTRACT44_SEARCH, q, contract_budget - contract_budget // 2, date_from,
                            lambda doc, ref: _contract_cards(doc, "44-ФЗ", meta44, ref)), ([], None, []))
        seen += total if total is not None else len(contracts44)
        overflow += rest[:1]

    contracts223, total = [], None
    budget223 = contract_budget - len(contracts44)
    if budget223 > 0:
        contracts223, total, rest = guarded(
            lambda: _search(fetcher, CONTRACT223_SEARCH, q, budget223, date_from,
                            lambda doc, ref: _contract_cards(doc, "223-ФЗ", meta223, ref)), ([], None, []))
        seen += total if total is not None else len(contracts223)
        overflow += rest[:1]

    if details:
        for record in contracts44:
            guarded(lambda record=record: _enrich_contract44(fetcher, record, meta44.get(record.record_id, {}), stats), None)
        for record in contracts223:
            guarded(lambda record=record: _enrich_contract223(fetcher, record, meta223.get(record.record_id, {}), stats), None)
        # Изменение разметки видно по пустым полям: если ни одна страница не разобралась — это ошибка
        for key, message in (("card44_broken", "не разобрана ни одна карточка контракта 44-ФЗ"),
                             ("items44_broken", "не найдены позиции ни одного контракта 44-ФЗ"),
                             ("items223_broken", "не найден предмет ни одного договора 223-ФЗ")):
            if stats[key] and not stats[key.replace("broken", "ok")]:
                errors.append(f"ЕИС: {message} — разметка могла измениться")
        missing = sum(stats[key] for key in stats if key.endswith("_missing"))
        fetcher.note(
            f"ЕИС: карточки контрактов 44-ФЗ разобраны {stats['card44_ok']}, позиции найдены у {stats['items44_ok']}; "
            f"договоры 223-ФЗ: карточки {stats['card223_ok']}, позиции у {stats['items223_ok']}"
            + (f"; страниц недоступно (HTTP 404): {missing} — записи без их сведений" if missing else ""))
    else:
        fetcher.note("ЕИС: контракты без карточек и позиций (--no-details): поставщик и объёмы не получены")

    fetcher.seen = seen
    for record in notices + contracts44 + contracts223 + overflow:
        record.source = fetcher.source_id
        record.record_type = "purchase"
        yield record
    if errors:
        raise RuntimeError("; ".join(dict.fromkeys(errors))[:500])
