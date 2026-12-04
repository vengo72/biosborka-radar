"""Адаптер ClinicalTrials.gov на синтетическом ответе API (без сети)."""

import json

from parsers.domains.us import CTG_API, collect_trials

from helpers import FakeResponse, scripted_fetcher


def study(nct, locations, interventions):
    return {"protocolSection": {
        "identificationModule": {"nctId": nct, "briefTitle": "Синтетическое исследование"},
        "statusModule": {"overallStatus": "RECRUITING",
                         "studyFirstPostDateStruct": {"date": "2020-01-02"},
                         "lastUpdatePostDateStruct": {"date": "2026-11-25"}},
        "contactsLocationsModule": {"locations": locations},
        "sponsorCollaboratorsModule": {"leadSponsor": {"name": "Спонсор"}},
        "conditionsModule": {"conditions": ["Prostate Cancer"]},
        "designModule": {"phases": ["PHASE3"], "studyType": "INTERVENTIONAL"},
        "armsInterventionsModule": {"interventions": interventions},
    }}


class JsonResponse(FakeResponse):
    def json(self):
        return json.loads(self.text)


def ctg_fetcher(studies, scope):
    payload = {"studies": studies, "totalCount": len(studies)}
    fetcher = scripted_fetcher([JsonResponse(200, json.dumps(payload))])
    fetcher.scope = scope
    fetcher.source_id = "us_clinicaltrials"
    calls = []
    plain_get = fetcher.get

    def recording_get(url, *args, **kwargs):
        calls.append((url, kwargs.get("params")))
        return plain_get(url, *args, **kwargs)

    fetcher.get = recording_get
    return fetcher, calls


def test_trials_send_the_requested_date_range_to_the_registry_filter():
    fetcher, calls = ctg_fetcher([], {"text": "prostate cancer", "date_from": "2026-11-22", "date_to": "2026-11-28"})
    assert list(collect_trials("prostate cancer", fetcher, 30)) == []
    url, params = calls[0]
    assert url == CTG_API
    assert params["query.term"] == "prostate cancer"
    assert params["filter.advanced"] == "AREA[LastUpdatePostDate]RANGE[2026-11-22, 2026-11-28]"


def test_trials_with_only_window_start_leave_the_range_open_ended():
    fetcher, calls = ctg_fetcher([], {"window_start": "2026-11-27"})
    list(collect_trials("", fetcher, 25))
    assert calls[0][1]["filter.advanced"] == "AREA[LastUpdatePostDate]RANGE[2026-11-27, MAX]"


def test_trials_drop_observational_studies_only_when_asked():
    scope = {"date_from": "2026-11-22", "date_to": "2026-11-28", "interventional_only": True}
    fetcher, calls = ctg_fetcher([], scope)
    list(collect_trials("", fetcher, 30))
    assert calls[0][1]["filter.advanced"] == (
        "AREA[LastUpdatePostDate]RANGE[2026-11-22, 2026-11-28] AND AREA[StudyType]INTERVENTIONAL")


def test_trials_without_dates_send_no_filter():
    fetcher, calls = ctg_fetcher([], {})
    list(collect_trials("", fetcher, 25))
    assert "filter.advanced" not in calls[0][1] and "query.term" not in calls[0][1]


def test_trials_keep_drug_interventions_apart_from_the_rest():
    interventions = [
        {"name": "Exampledrug", "type": "DRUG"},
        {"name": "Matching Placebo", "type": "DRUG"},  # реестр типирует плацебо как DRUG — отсев не здесь
        {"name": "Radiation", "type": "RADIATION"},
        {"name": "Biologicum", "type": "BIOLOGICAL"},
        {"name": "", "type": "DRUG"},
    ]
    us = [{"country": "United States"}, {"country": "Japan"}]
    fetcher, _ = ctg_fetcher([study("NCT00000001", us, interventions), study("NCT00000002", [{"country": "Japan"}], [])],
                             {"text": "exampledrug"})
    records = list(collect_trials("exampledrug", fetcher, 10))
    assert [r.record_id for r in records] == ["NCT00000001"]  # без площадок в США исследование не берётся
    record = records[0]
    assert record.validate() == [] and record.source == "us_clinicaltrials" and record.record_type == "trial"
    assert record.extra["interventions"] == ["Exampledrug", "Matching Placebo", "Radiation", "Biologicum"]
    assert record.extra["drug_interventions"] == ["Exampledrug", "Matching Placebo", "Biologicum"]
    assert record.extra["phase"] == "PHASE3" and record.dates == {"published": "2020-01-02", "updated": "2026-11-25"}
