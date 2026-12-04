"""US public registries for the source-parsers radar."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections import defaultdict
from datetime import date
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from ..contract import Record
from ..runner import SourceSpec

CTG_API = "https://clinicaltrials.gov/api/v2/studies"
FDA_ZIP = "https://www.fda.gov/media/89850/download"
PURPLE_DOWNLOADS = "https://purplebooksearch.fda.gov/downloads"
MONTHS = (
    "January February March April May June July August September October November December"
).split()


def _date(value: str) -> str | None:
    value = value.strip()
    try:
        return date.fromisoformat(value[:10]).isoformat()
    except ValueError:
        pass
    match = re.fullmatch(r"([A-Za-z]+) (\d{1,2}), (\d{4})", value)
    if match and match[1] in MONTHS:
        return date(int(match[3]), MONTHS.index(match[1]) + 1, int(match[2])).isoformat()
    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", value)
    if match:
        return date(int(match[3]), int(match[1]), int(match[2])).isoformat()
    return None


def _query(query, fetcher):
    return (fetcher.scope.get("text") or fetcher.scope.get("terms", {}).get("en") or query).strip()


def _matches(query, *values):
    return not query or any(query.casefold() in value.casefold() for value in values)


def _require_ok(response):
    if response.status != 200:
        raise RuntimeError(f"HTTP {response.status}: {response.url}")
    return response


def collect_trials(query, fetcher, limit):
    params = {
        "query.locn": "United States",
        "sort": "LastUpdatePostDate:desc",
        "pageSize": min(max(limit + 1, 25), 100),
        "countTotal": "true",
    }
    if term := _query(query, fetcher):
        params["query.term"] = term
    if start := fetcher.scope.get("date_from") or fetcher.scope.get("window_start"):
        end = fetcher.scope.get("date_to") or "MAX"
        date_filter = f"AREA[LastUpdatePostDate]RANGE[{start}, {end}]"
        if fetcher.scope.get("interventional_only"):
            # Радар кандидатов ищет исследования с вмешательством: наблюдательные работы не в счёт.
            date_filter += " AND AREA[StudyType]INTERVENTIONAL"
        params["filter.advanced"] = date_filter
    seen_ids = set()
    seen_tokens = set()
    while True:
        response = _require_ok(fetcher.get(CTG_API, params=params))
        payload = response.json()
        studies = payload["studies"]
        fetcher.seen = payload.get("totalCount", fetcher.seen)
        for study in studies:
            protocol = study["protocolSection"]
            identity = protocol["identificationModule"]
            nct = identity["nctId"]
            if nct in seen_ids:
                continue
            locations = protocol.get("contactsLocationsModule", {}).get("locations", [])
            if not any(loc.get("country") == "United States" for loc in locations):
                continue
            seen_ids.add(nct)
            status = protocol.get("statusModule", {})
            first = _date(status.get("studyFirstPostDateStruct", {}).get("date", ""))
            updated = _date(status.get("lastUpdatePostDateStruct", {}).get("date", ""))
            conditions = protocol.get("conditionsModule", {}).get("conditions", [])
            design = protocol.get("designModule", {})
            interventions = protocol.get("armsInterventionsModule", {}).get("interventions", [])
            yield Record(
                source="us_clinicaltrials", record_id=nct,
                url=f"https://clinicaltrials.gov/study/{nct}",
                title=identity.get("briefTitle") or identity.get("officialTitle") or nct,
                record_type="trial",
                org=protocol.get("sponsorCollaboratorsModule", {}).get("leadSponsor", {}).get("name"),
                indication="; ".join(conditions) or None,
                dates={key: day for key, day in (("published", first), ("updated", updated)) if day},
                raw_ref=response.raw_path,
                extra={
                    "recruitment_status": status.get("overallStatus"), "phase": ", ".join(design.get("phases", [])),
                    "study_type": design.get("studyType"),
                    "interventions": [item["name"] for item in interventions if item.get("name")],
                    "drug_interventions": [
                        item["name"] for item in interventions
                        if item.get("name") and item.get("type") in {"DRUG", "BIOLOGICAL"}
                    ],
                    "event": "study_update" if first and updated and first < updated else "first_publication",
                },
            )
        token = payload.get("nextPageToken")
        if not token:
            return
        if token in seen_tokens:
            raise RuntimeError("ClinicalTrials.gov repeated a pagination token")
        seen_tokens.add(token)
        params["pageToken"] = token


def _decode(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def _table(archive, name, columns):
    reader = csv.DictReader(io.StringIO(_decode(archive.read(name + ".txt")), newline=""), delimiter="\t")
    if not set(columns).issubset(reader.fieldnames or []):
        raise ValueError(f"Drugs@FDA: invalid columns in {name}")
    for row in reader:
        yield {key: (value or "").strip() for key, value in row.items() if key is not None}


def collect_fda(query, fetcher, limit):
    response = _require_ok(fetcher.get_file(FDA_ZIP, suffix=".zip"))
    term = _query(query, fetcher)
    cutoff = fetcher.scope.get("window_start")
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        applications = {
            row["ApplNo"]: row for row in _table(archive, "Applications", ("ApplNo", "ApplType", "SponsorName"))
        }
        products = defaultdict(list)
        for row in _table(archive, "Products", ("ApplNo", "DrugName", "ActiveIngredient")):
            products[row["ApplNo"]].append(row)
        submissions = list(_table(
            archive, "Submissions", ("ApplNo", "SubmissionType", "SubmissionNo", "SubmissionStatus", "SubmissionStatusDate")
        ))
    eligible = []
    for row in submissions:
        if row["SubmissionStatus"].upper() != "AP":
            continue
        day = _date(row["SubmissionStatusDate"])
        if day and (not cutoff or day >= cutoff):
            eligible.append((day, row))
    fetcher.seen = len(eligible)
    for day, row in sorted(eligible, key=lambda event: event[0], reverse=True):
        number = row["ApplNo"]
        application = applications.get(number, {})
        kind = application.get("ApplType", "")
        sponsor = application.get("SponsorName", "")
        names = sorted({item["DrugName"] for item in products[number] if item["DrugName"]})
        ingredients = sorted({item["ActiveIngredient"] for item in products[number] if item["ActiveIngredient"]})
        if not _matches(term, number, kind + number, sponsor, *names, *ingredients):
            continue
        submission_type, submission_number = row["SubmissionType"], row["SubmissionNo"]
        yield Record(
            source="us_drugsfda", record_id=f"{number}:{submission_type}:{submission_number}:{day}",
            url=f"https://www.accessdata.fda.gov/scripts/cder/daf/index.cfm?event=overview.process&ApplNo={number}",
            title="; ".join(names) or f"{kind} {number}".strip(), record_type="approval",
            org=sponsor or None, dates={"approval": day}, raw_ref=response.raw_path,
            extra={
                "application_number": number, "application_type": kind,
                "submission_type": submission_type, "submission_number": submission_number,
                "active_ingredient": "; ".join(ingredients),
                "event": {"ORIG": "original_approval", "SUPPL": "supplement_approval"}.get(submission_type, "approval"),
            },
        )


class _PurpleLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.files = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        url = urljoin(PURPLE_DOWNLOADS, dict(attrs).get("href") or "")
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc != "www.accessdata.fda.gov":
            return
        match = re.fullmatch(
            r"/drugsatfda_docs/PurpleBook/(\d{4})/purplebook-search-([a-z]+)-data-download\.csv",
            parts.path, re.IGNORECASE,
        )
        if match and (month := match[2].title()) in MONTHS:
            self.files[f"{match[1]}-{MONTHS.index(month) + 1:02d}"] = url


def _purple_changes(data):
    rows = csv.reader(io.StringIO(_decode(data), newline=""))
    for row in rows:
        if row and row[0].strip().upper() == "N/R/U":
            fields = [cell.strip() for cell in row]
            break
    else:
        raise ValueError("Purple Book: missing N/R/U change table")
    required = {"BLA Number", "Product Number", "Proprietary Name", "Proper Name", "Approval Date"}
    if not required.issubset(fields):
        raise ValueError("Purple Book: missing columns in change table")
    for row in rows:
        if not row or row[0].strip().upper() not in {"N", "R", "U"}:
            break
        yield dict(zip(fields, (value.strip() for value in row)))


def collect_purple(query, fetcher, limit):
    index = _require_ok(fetcher.get_file(PURPLE_DOWNLOADS, suffix=".html"))
    links = _PurpleLinks()
    links.feed(_decode(index.content))
    if not links.files:
        raise ValueError("Purple Book: no monthly CSV links found")
    release = max(links.files)
    response = _require_ok(fetcher.get_file(links.files[release], suffix=".csv"))
    rows = list(_purple_changes(response.content))
    fetcher.seen = len(rows)
    term = _query(query, fetcher)
    for row in rows:
        bla, product = row["BLA Number"], row["Product Number"]
        brand, ingredient = row["Proprietary Name"], row["Proper Name"]
        sponsor, change = row.get("Applicant", ""), row["N/R/U"].upper()
        if not bla or not product or not _matches(term, bla, brand, ingredient, sponsor):
            continue
        approval = _date(row["Approval Date"])
        interchange = _date(row.get("Inter. Approval Date", ""))
        supplement = row.get("Supplement Number", "")
        dates = {key: day for key, day in (("approval", approval), ("interchangeability_approval", interchange)) if day}
        if fetcher.scope.get("window_start"):
            # Diff yields only unseen release rows. Record detection separately from approval.
            dates["release_detected"] = date.today().isoformat()
        yield Record(
            source="us_purplebook", record_id=f"{release}:{change}:{bla}:{product}:{supplement}",
            url=PURPLE_DOWNLOADS, title=brand or ingredient or f"BLA {bla}",
            record_type="approval", org=sponsor or None,
            dates=dates,
            raw_ref=response.raw_path,
            extra={
                "application_number": bla, "application_type": "BLA", "product_number": product,
                "active_ingredient": ingredient, "release_month": release,
                "event": {"N": "new_approval", "R": "added_to_database", "U": "record_update"}[change],
                "license_type": row.get("License Type", ""),
                "supplement_number": supplement, "reference_product": row.get("Ref. Product Proprietary Name", ""),
            },
        )


US_SOURCES = (
    SourceSpec(
        id="us_clinicaltrials", title="ClinicalTrials.gov — исследования с площадками в США",
        country="us", kind="trials", access="api", collect=collect_trials,
        sphere_lang="en", user_query=True, timeout=60,
    ),
    SourceSpec(
        id="us_drugsfda", title="Drugs@FDA — регуляторные одобрения",
        country="us", kind="approvals", access="file", collect=collect_fda,
        user_query=True, timeout=90,
        notes="Поиск по названию, действующему веществу, компании и номеру заявки; нет привязки к показаниям.",
    ),
    SourceSpec(
        id="us_purplebook", title="FDA Purple Book — биопрепараты и биоаналоги",
        country="us", kind="approvals", access="file", collect=collect_purple,
        user_query=True, window_mode="diff", timeout=60,
        notes="Изменения последнего месячного выпуска; первый запуск создаёт базовый срез. Нет отбора по показаниям.",
    ),
)
