import shutil
import subprocess

import pytest

import radar_app
import radar_codex
from radar_dossier import preliminary_card


@pytest.fixture
def project(tmp_path):
    if not shutil.which("git"):
        pytest.skip("нужен Git")
    root = tmp_path / "project"
    root.mkdir()
    (root / "radar_app.py").write_text("TEST_VALUE = 'before'\n", encoding="utf-8")
    (root / "radar-interface.html").write_text("<p>Test</p>\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Test", "-c", "user.email=test@example.test",
                    "commit", "-qm", "test"], check=True)
    (root / ".env").write_text("PRIVATE_TEST_DATA", encoding="utf-8")
    return root


def test_codex_prepares_exact_edits_outside_project_then_applies_on_request(project, tmp_path, monkeypatch):
    source = project / "radar_app.py"
    source.write_text("TEST_VALUE = 'before'\n# project edit\n", encoding="utf-8")

    def fake_codex(prompt, *, schema):
        assert "PRIVATE_TEST_DATA" not in prompt
        assert "# project edit" in prompt
        assert schema == radar_codex.EDIT_SCHEMA
        return {"answer": "Готово", "edits": [{"path": "radar_app.py", "before": "'before'", "after": "'after'"}]}

    monkeypatch.setattr(radar_codex, "ask", fake_codex)
    change = radar_codex.prepare_change(project, tmp_path / "job", "Change radar_app.py", "")
    assert "'before'" in source.read_text(encoding="utf-8")
    assert change["files"] == ["radar_app.py"]
    assert "'after'" in (change["workspace"] / "radar_app.py").read_text(encoding="utf-8")
    radar_codex.apply_change(change)
    assert source.read_text(encoding="utf-8") == "TEST_VALUE = 'after'\n# project edit\n"
    with pytest.raises(radar_codex.CodexError, match="Файлы проекта изменились"):
        radar_codex.apply_change(change)


def test_codex_rejects_replacement_outside_context(project, tmp_path, monkeypatch):
    monkeypatch.setattr(radar_codex, "ask", lambda *args, **kwargs: {
        "answer": "", "edits": [{"path": ".env", "before": "PRIVATE_TEST_DATA", "after": "bad"}]})
    with pytest.raises(radar_codex.CodexError, match="вне переданного"):
        radar_codex.prepare_change(project, tmp_path / "job", "Исправь приложение", "")
    assert not (tmp_path / "job").exists()


def test_radar_analysis_uses_codex_without_separate_model_or_key(monkeypatch):
    def fake_codex(prompt, *, model):
        assert "Данные запроса" in prompt and '"молекула": "A"' in prompt
        assert model == ""
        return "Ответ"

    monkeypatch.setattr(radar_codex, "ask", fake_codex)
    assert radar_app.analyze({"rows": [{"молекула": "A"}]}, radar_app.DEFAULT_SETTINGS) == "Ответ"


def test_preliminary_card_scores_only_confirmed_registry_evidence():
    candidate = {"name": "A", "russian_names": ["А"], "studies": [{"id": "NCT1"}], "market": {
        "status": "registered", "label": "Зарегистрирован",
        "records": [{"inn": "а", "id": "РУ1"}, {"inn": "А", "id": "РУ2"}, {"inn": "Б", "id": "РУ3"}],
    }}
    card = preliminary_card(candidate, "Онкология", "2026-12-03")
    points = {row["number"]: row for row in card["rows"]}
    assert len(points) == 19 and points["2"]["source"] == "NCT1"
    assert "РУ1, РУ2" in points["3"]["source"] and "РУ3" not in points["3"]["source"]
    assert card["verdict"] == {"text": "Отложить рекомендацию", "total": -1, "stop": False, "evaluated": 1}
    assert next(item["score"] for item in card["molecule_scores"] if item["code"] == "patent") is None
