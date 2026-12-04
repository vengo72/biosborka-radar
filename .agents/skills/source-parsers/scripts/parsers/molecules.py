"""Match explicitly identified substances for the weekly radar summary."""

from __future__ import annotations

import json
import re
import unicodedata
from collections import defaultdict
from pathlib import Path


DEFAULT_CATALOG = Path(__file__).resolve().parents[5] / "knowledge" / "radar-molecules.json"
INGREDIENT_FIELDS = ("active_ingredient", "ingredient", "inn")
TRIAL_FIELDS = ("drug", "intervention", "interventions")


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def _values(extra: dict, fields: tuple[str, ...]) -> list[str]:
    values = {}
    for field in fields:
        raw = extra.get(field)
        items = raw if isinstance(raw, list) else [raw]
        for item in items:
            if isinstance(item, str) and (name := _normalize(item)):
                values.setdefault(name, item.strip())
    return list(values.values())


def _load_catalog(path: Path):
    names, identifiers = defaultdict(set), defaultdict(set)
    preferred, manual = {}, {}
    if not path.is_file():
        return names, identifiers, preferred, manual, None
    catalog = json.loads(path.read_text(encoding="utf-8-sig"))
    for entry in catalog["molecules"]:
        key, name = entry["id"], entry["name"]
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", key) or key in preferred or not name.strip():
            raise ValueError(f"{path}: invalid or duplicate molecule id {key!r}")
        preferred[key] = name
        names[_normalize(name)].add(key)
        for alias in entry["aliases"]:
            value = _normalize(alias["name"])
            if not value or not alias["evidence"].strip():
                raise ValueError(f"{path}: alias needs a name and evidence for {key}")
            names[value].add(key)
        for identifier in entry.get("identifiers", []):
            value = identifier["unii"].strip().upper()
            if not re.fullmatch(r"[A-Z0-9]{10}", value) or not identifier["evidence"].strip():
                raise ValueError(f"{path}: invalid UNII or missing evidence for {key}")
            identifiers[value].add(key)
    for link in catalog.get("record_links", []):
        key = (link["source"], link["record_id"])
        target = link["molecule_id"]
        if key in manual or target not in preferred or not link["evidence"].strip():
            raise ValueError(f"{path}: invalid or duplicate confirmed record link {key}")
        manual[key] = target
    return names, identifiers, preferred, manual, catalog["version"]


def summarize_molecules(records: list[dict], catalog_path: Path = DEFAULT_CATALOG) -> dict:
    """Group records by a confirmed match and keep ambiguous evidence visible."""
    names, identifiers, preferred, manual, version = _load_catalog(catalog_path)
    grouped = defaultdict(list)
    review = []
    for record in records:
        source, record_id = record["source"], record["record_id"]
        kind = record.get("record_type")
        confirmed = manual.get((source, record_id))
        if not confirmed and kind not in {"approval", "trial", "patent"}:
            continue
        extra = record.get("extra") or {}
        fields = TRIAL_FIELDS if kind == "trial" else INGREDIENT_FIELDS
        values = _values(extra, fields) if kind != "patent" else []
        # A product title can be an exact brand; a trial or patent title is free text.
        if not values and kind == "approval" and record.get("title"):
            values = [record["title"]]
        candidates = [names.get(_normalize(value), set()) for value in values]
        uniis = _values(extra, ("unii",)) if kind != "patent" else []
        identifier_matches = [identifiers.get(value.upper(), set()) for value in uniis]
        possible = set().union(*candidates, *identifier_matches)
        entry = {
            "source": source, "record_id": record_id, "url": record.get("url"),
            "names": values, "uniis": uniis,
        }
        if confirmed:
            grouped[confirmed].append(dict(entry, method="confirmed_record"))
        elif len(possible) == 1 and identifier_matches and all(identifier_matches):
            grouped[next(iter(possible))].append(dict(entry, method="confirmed_unii"))
        elif len(possible) == 1 and not uniis and all(candidates):
            grouped[next(iter(possible))].append(dict(entry, method="exact_alias"))
        else:
            if len(possible) > 1:
                reason = "Несколько возможных молекул"
            elif not values and not uniis:
                reason = "Вещество не указано в поле источника"
            else:
                reason = "Нужна проверка названий"
            review.append(dict(entry, reason=reason, candidates=sorted(possible)))
    groups = [
        {"molecule_id": key, "name": preferred[key],
         "records": sorted(grouped[key], key=lambda item: (item["source"], item["record_id"]))}
        for key in sorted(grouped, key=lambda key: (preferred[key].casefold(), key))
    ]
    review.sort(key=lambda item: (item["source"], item["record_id"]))
    return {"catalog_version": version, "molecules": groups, "review": review}
