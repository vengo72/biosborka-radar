"""Адаптер зеркал WHO ICTRP (ChiCTR, UMIN-CTR) на фикстуре выгрузки."""

import csv
import io

import pytest

from parsers.domains.ictrp import collect_with_prefix, keywords_for, matches, norm_date

from helpers import FakeResponse, fixture_bytes, load_fixture, scripted_fetcher

PAGE = load_fixture("ictrp_search_chictr.html")
CSV = fixture_bytes("ictrp_export_chictr.csv")


@pytest.mark.parametrize("value, expected", [("19/05/2026", "2026-05-19"), ("20260519", "2026-05-19"), ("", None), ("x", None)])
def test_norm_date(value, expected):
    assert norm_date(value) == expected


def test_keywords_from_sphere_and_user_text():
    assert keywords_for({}) == []
    assert keywords_for({"sphere": "oncology", "terms": {"en": "cancer", "ja": "がん"}}) == ["cancer", "がん"]
    assert keywords_for({"text": "Abiraterone"}) == ["abiraterone"]
    assert keywords_for({"sphere": "oncology", "terms": {"en": "cancer"}, "text": "PSMA"}) == ["cancer", "psma"]


def test_matches_is_case_insensitive_substring():
    row = {"Public title": "Study of Prostate Cancer", "Condition": ""}
    assert matches(row, ["cancer"]) and matches(row, ["prostate"])
    assert not matches(row, ["diabetes"])
    assert matches(row, [])  # без отбора проходят все


def mixed_csv() -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["TrialID", "Public title", "Scientific title", "Condition", "web address",
                     "Source Register", "Date registration3"])
    writer.writerow(["ChiCTR2600100001", "Drug X in prostate cancer", "", "Prostate cancer",
                     "https://www.chictr.org.cn/showproj.html?proj=1", "ChiCTR", "20260101"])
    writer.writerow(["ChiCTR2600100002", "Diabetes lifestyle study", "", "Diabetes", "https://x/2", "ChiCTR", "20260202"])
    writer.writerow(["ITMCTR2200006859", "Herbal therapy in lung cancer", "", "Lung cancer", "http://itmctr/1", "ITMCTR", "20220101"])
    writer.writerow(["NCT05688839", "Cancer drug", "", "Cancer", "https://c/1", "ClinicalTrials.gov", ""])
    return buf.getvalue().encode("utf-8")


def fetcher_with(data: bytes):
    fetcher = scripted_fetcher([FakeResponse(200, PAGE), FakeResponse(200, data.decode("utf-8-sig"), data)])
    fetcher.source_id = "cn_chictr"
    return fetcher


def test_only_own_registry_prefix_is_kept_without_filtering():
    fetcher = fetcher_with(mixed_csv())
    records = list(collect_with_prefix("ChiCTR")("ChiCTR*", fetcher, 50))
    assert [r.record_id for r in records] == ["ChiCTR2600100001", "ChiCTR2600100002"]
    assert all(r.extra["source_register"] == "ChiCTR" for r in records)
    assert all(r.validate() == [] for r in records)
    assert fetcher.seen == 2


def test_sphere_terms_filter_locally_across_languages():
    fetcher = fetcher_with(mixed_csv())
    fetcher.scope = {"sphere": "oncology", "terms": {"en": "cancer"}}
    records = list(collect_with_prefix("ChiCTR")("ChiCTR*", fetcher, 50))
    assert [r.record_id for r in records] == ["ChiCTR2600100001"]


def test_user_text_filters_locally():
    fetcher = fetcher_with(mixed_csv())
    fetcher.scope = {"text": "diabetes"}
    records = list(collect_with_prefix("ChiCTR")("ChiCTR*", fetcher, 50))
    assert [r.record_id for r in records] == ["ChiCTR2600100002"]


def test_real_fixture_records_are_valid():
    fetcher = fetcher_with(CSV)
    records = list(collect_with_prefix("ChiCTR")("ChiCTR*", fetcher, 50))
    assert len(records) == 3
    for record in records:
        assert record.validate() == [] and record.record_type == "trial"
        assert record.dates["registration"].startswith("20")


def test_export_is_cached_for_the_day(tmp_path):
    from parsers.store import RawStore

    store = RawStore(tmp_path)
    first = fetcher_with(CSV)
    first.store = store
    assert len(list(collect_with_prefix("ChiCTR")("ChiCTR*", first, 50))) == 3
    assert store.path(store.loaded_today("ictrp:ChiCTR*")).read_bytes() == CSV  # выгрузка легла на склад

    second = scripted_fetcher([])  # очередь пуста: любой новый запрос к сети провалит тест
    second.store, second.source_id = store, "cn_chictr"
    records = list(collect_with_prefix("ChiCTR")("ChiCTR*", second, 50))
    assert len(records) == 3 and second.raw_counter == 0  # без новых запросов и без копий
    assert all(r.raw_ref == store.loaded_today("ictrp:ChiCTR*") for r in records)  # ссылки на файл склада
    assert any("со склада" in note for note in second.notes)


def test_non_csv_answer_raises():
    fetcher = scripted_fetcher([FakeResponse(200, PAGE), FakeResponse(200, "<html>error</html>")])
    with pytest.raises(RuntimeError, match="не похож на CSV"):
        list(collect_with_prefix("ChiCTR")("ChiCTR*", fetcher, 50))
