"""Адаптер MHLW (прейскурант) на синтетическом Excel."""

import io

from openpyxl import Workbook

from parsers.domains.mhlw import DEFAULT_QUERY, SPHERE_PREFIXES, collect_price_list, select_prefixes

from helpers import FakeResponse, FakeFetcher

INDEX_HTML = """<html><body>
<a href="/topics/2026/04/xls/tp20260401-01_01.xlsx">апрель</a>
<a href="/topics/2026/04/xls/tp20261113-01_01.xlsx">ноябрь</a>
</body></html>"""


def build_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "ＨＰ用"
    ws.append(["区分", "薬価基準収載医薬品コード", "成分名", "規格", "", "", "", "品名", "メーカー", "", "区分", "", "薬価"])
    ws.append(["内用薬", "4291002M1044", "プロカルバジン塩酸塩", "５０ｍｇ", "", "", "", "塩酸プロカルバジン", "太陽ファルマ", "", "先発品", "", 693.5])
    ws.append(["内用薬", "3964001F1027", "ビルダグリプチン", "１０ｍｇ", "", "", "", "ジャディアンス", "ノバルティス", "", "先発品", "", 80.4])
    ws.append(["内用薬", "1124001F1022", "エスタゾラム", "１ｍｇ", "", "", "", "ユーロジン", "", "後発品", "", 14.4])
    ws.append(["内用薬", "", "", "", "", "", "", "", "", "", "", "", ""])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def mhlw_fetcher() -> FakeFetcher:
    fetcher = FakeFetcher()
    fetcher.source_id = "jp_mhlw"

    def get(url, **kwargs):
        fetcher.save_raw(INDEX_HTML.encode("utf-8"), ".html")
        return FakeResponse(200, INDEX_HTML, raw_path=fetcher.last_raw_ref)

    def get_chunked(url, **kwargs):
        fetcher.save_raw(build_xlsx(), ".xlsx")
        return FakeResponse(200, "", build_xlsx(), raw_path=fetcher.last_raw_ref)

    fetcher.get, fetcher.get_chunked = get, get_chunked
    return fetcher


def test_default_query_selects_oncology_groups_only():
    fetcher = mhlw_fetcher()
    records = list(collect_price_list(DEFAULT_QUERY, fetcher, 100))
    assert [r.record_id for r in records] == ["4291002M1044"]
    record = records[0]
    assert record.validate() == []
    assert record.source == "jp_mhlw" and record.record_type == "approval"
    assert record.title == "塩酸プロカルバジン" and record.org == "太陽ファルマ"
    assert record.extra["price_jpy"] == 693.5 and record.dates == {"price_listed": "2026-11-13"}
    assert "tp20261113-01_01.xlsx" in record.extra["list_file"]  # выбран свежий файл
    assert fetcher.store.path(record.raw_ref).read_bytes() == build_xlsx()


def test_sphere_selects_its_own_prefixes():
    fetcher = mhlw_fetcher()
    fetcher.scope = {"sphere": "endocrinology"}
    records = list(collect_price_list(DEFAULT_QUERY, fetcher, 100))
    assert [r.record_id for r in records] == ["3964001F1027"]
    assert fetcher.seen == 1


def test_user_text_filters_by_substring():
    fetcher = mhlw_fetcher()
    fetcher.scope = {"text": "estazolam"}  # латиницей в файле нет — ничего не найдено
    assert list(collect_price_list(DEFAULT_QUERY, fetcher, 100)) == []
    fetcher = mhlw_fetcher()
    fetcher.scope = {"text": "4291"}
    assert len(list(collect_price_list(DEFAULT_QUERY, fetcher, 100))) == 1


def test_select_prefixes_rules():
    assert select_prefixes("429,424", {"sphere": "oncology"}) == SPHERE_PREFIXES["oncology"]
    assert select_prefixes("429", {"text": "x"}) is None          # ищем по слову, не по коду
    assert select_prefixes("429, 424", {}) == ("429", "424")
    assert select_prefixes("429", {"sphere": "unknown"}) == ("429",)  # сфере нет своего отбора
