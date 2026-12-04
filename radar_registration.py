"""Повторная проверка регистрации в ГРЛС для сохранённого прогона."""

import json

from radar_app import RUN_ID, collection_slot


def refresh_registrations(data_root, run_id, progress=lambda count, total: None):
    """Перепроверить регистрацию в ГРЛС у кандидатов сохранённого прогона без регистрации.

    При недельном сборе проверка доходит не до всех кандидатов, и у части строк остаётся
    статус «не проверялся». Функция ставит кандидатам русские МНН из текущего словаря
    проекта, повторяет штатную проверку `_registration` и сохраняет прогон; карточки,
    рейтинг и Excel пересчитываются при чтении. Статус «в ГРЛС не найден» возможен только
    по МНН из словаря: без подтверждённого русского названия отсутствие записи ничего
    не доказывает. Кандидаты с найденной регистрацией получают подробные карточки ГРЛС.
    """
    from live_radar import (DOSSIER_NAMES, _catalog_russian_names, _normalize, _registration,
                            collect_dossier_registrations)

    folder = data_root / "runs" / run_id
    report_path = folder / "report.json"
    if not RUN_ID.fullmatch(run_id) or not report_path.is_file():
        raise ValueError("Прогон не найден в истории.")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("mode") != "area" or report.get("legacy"):
        raise ValueError("Обновление регистраций доступно для современного прогона по области.")
    candidates = [candidate for candidate in report.get("candidates") or []
                  if candidate.get("name") and (candidate.get("market") or {}).get("status") != "registered"]
    catalog = _catalog_russian_names()
    dossier_keys = {_normalize(name): molecule for molecule, names in DOSSIER_NAMES.items() for name in names}
    checked = []
    with collection_slot(data_root, "registration.lock"):
        cache, root = {}, folder / "registration-refresh"
        for index, candidate in enumerate(candidates, 1):
            progress(index, len(candidates))
            molecule = dossier_keys.get(_normalize(candidate["name"]))
            candidate["russian_names"] = list(dict.fromkeys(
                [DOSSIER_NAMES[molecule][0]] if molecule else catalog.get(_normalize(candidate["name"]), [])))
            candidate["market"] = _registration(root / f"registration-{index}", candidate, cache)
            checked.append(candidate["name"])
        fresh = [candidate["name"] for candidate in candidates if candidate["market"]["status"] == "registered"]
        details = (collect_dossier_registrations({"candidates": candidates}, root / "dossier-registrations")
                   if fresh else {})
        pending = folder / "report.tmp"
        pending.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(report_path)
    if details:
        with collection_slot(data_root, "evidence.lock"):
            saved = folder / "evidence.json"
            evidence = json.loads(saved.read_text(encoding="utf-8")) if saved.is_file() else {}
            if not isinstance(evidence, dict):
                evidence = {}
            entries = evidence.setdefault("candidates", {})
            for name, item in details.items():
                entries.setdefault(name, {"state": "skipped", "publications": []})["registration"] = item
            pending = folder / "evidence.tmp"
            pending.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
            pending.replace(saved)
    return {"checked": checked, "registered": fresh}
