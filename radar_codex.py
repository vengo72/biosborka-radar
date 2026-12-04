"""Подключение авторизованного Codex и подготовка локальных правок радара."""

import difflib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


EDITABLE = (
    "radar-interface.html", "radar_app.py", "live_radar.py", "radar_codex.py",
    "radar_dossier.py", "README.txt", "src/molecule_card/card.py",
)
EDIT_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "edits": {"type": "array", "items": {
            "type": "object",
            "properties": {name: {"type": "string"} for name in ("path", "before", "after")},
            "required": ["path", "before", "after"], "additionalProperties": False,
        }},
    },
    "required": ["answer", "edits"],
    "additionalProperties": False,
}


class CodexError(Exception):
    """Ошибка локальной интеграции для интерфейса."""


def ask(prompt, *, schema=None, model=""):
    """Вызов входа Codex без API-ключа и без права записи из модели."""
    cli = shutil.which("codex")
    if not cli:
        raise CodexError("Приложению нужен установленный Codex. Откройте Codex и войдите в свой аккаунт.")
    with tempfile.TemporaryDirectory(prefix="radar-codex-") as directory:
        root = Path(directory)
        answer = root / "answer.txt"
        args = [cli, "-a", "never", "exec", "--ephemeral", "--sandbox", "read-only",
                "--skip-git-repo-check", "--color", "never", "-C", directory,
                "--output-last-message", str(answer)]
        if model:
            args.extend(["--model", model])
        if schema:
            contract = root / "schema.json"
            contract.write_text(json.dumps(schema), encoding="utf-8")
            args.extend(["--output-schema", str(contract)])
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("CODEX_THREAD", "CODEX_SESSION", "CODEX_TOOL_CALL", "CODEX_APP_TOOLS_PIPE"))}
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        try:
            process = subprocess.run(
                [*args, "-"], input=prompt, cwd=root, env=env, encoding="utf-8", errors="replace",
                capture_output=True, timeout=180, **options,
            )
        except subprocess.TimeoutExpired as error:
            raise CodexError("Codex не закончил ответ за три минуты. Сузьте задачу и повторите.") from error
        except OSError as error:
            raise CodexError("Не удалось запустить установленный Codex.") from error
        if process.returncode or not answer.is_file():
            diagnostic = process.stderr.lower()
            if "429" in diagnostic or "usage limit" in diagnostic:
                raise CodexError("Codex сообщил об исчерпанном лимите аккаунта.")
            if "401" in diagnostic or "login" in diagnostic or "unauthorized" in diagnostic:
                raise CodexError("Codex требует входа. Откройте Codex и проверьте аккаунт.")
            raise CodexError("Codex не вернул ответ. Проверьте доступность Codex на этом компьютере.")
        text = answer.read_text(encoding="utf-8").strip()
        if not text:
            raise CodexError("Codex вернул пустой ответ.")
        if not schema:
            return text
        try:
            return json.loads(text)
        except ValueError as error:
            raise CodexError("Codex вернул правки в неожиданном формате.") from error


def _git(project, *args, data=None):
    try:
        process = subprocess.run(
            ["git", "-C", str(project), *args], input=data, capture_output=True, timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise CodexError("Для подготовки правок нужен доступный Git.") from error
    if process.returncode:
        raise CodexError("Git не смог выполнить операцию. Проверьте папку проекта и локальные изменения.")
    return process.stdout


def project_root(value):
    if not value:
        raise CodexError("Укажите в чате папку Git-проекта радара.")
    root = Path(value).resolve()
    if not root.is_dir():
        raise CodexError("Папка проекта не найдена.")
    git_root = Path(os.fsdecode(_git(root, "rev-parse", "--show-toplevel").strip())).resolve()
    if git_root != root or not all((root / name).is_file() for name in ("radar_app.py", "radar-interface.html")):
        raise CodexError("Укажите корневую папку Git-проекта радара.")
    return root


def _source(project, name):
    path = project / name
    if not path.is_file() or path.resolve() != path:
        return None
    return path.read_bytes()


def prepare_change(project, directory, request, history):
    """Подготовить правки в отдельном worktree и сохранить diff для явного применения."""
    request_lower = request.casefold()
    files = sorted(EDITABLE, key=lambda name: (name.casefold() not in request_lower, EDITABLE.index(name)))
    originals = {}
    context = []
    budget = 122_000
    for name in files:
        content = _source(project, name)
        if content is None:
            continue
        text = content.decode("utf-8-sig").replace("\r\n", "\n")
        if len(text) > budget:
            continue
        originals[name] = (content, text)
        context.append(f"<file path={json.dumps(name)}>\n{text}\n</file>")
        budget -= len(text)
    rules = (_source(project, "AGENTS.md") or b"").decode("utf-8-sig")[:10_000]
    answer = ask(
        "Ты помощник по доработкам приложения «Биосборка». Используй переданные файлы и правила проекта. "
        "Отвечай по-русски. Предлагай только точные замены строк в переданных файлах. "
        "Каждый фрагмент before должен встречаться ровно один раз. Для обсуждения верни пустой edits. "
        "В ответе описывай предложенные правки. Их применение подтверждает пользователь. "
        "Не запускай инструменты. Не меняй конфигурацию агентов, секреты и выполняемые операции сети.\n\n"
        f"Правила проекта:\n{rules}\n\nПредыдущий обмен:\n{history}\n\nЗапрос пользователя:\n{request}\n\n"
        + "\n".join(context),
        schema=EDIT_SCHEMA,
    )
    edits = answer.get("edits")
    if not isinstance(edits, list) or len(edits) > 24 or not isinstance(answer.get("answer"), str):
        raise CodexError("Ответ Codex не соответствует формату правок.")
    replacements = {}
    for edit in edits:
        if not isinstance(edit, dict) or not all(isinstance(edit.get(key), str) for key in ("path", "before", "after")):
            raise CodexError("Codex вернул неполную замену.")
        name, before, after = edit["path"], edit["before"], edit["after"]
        if name not in originals or not before or before == after or len(after) > 16_000:
            raise CodexError("Codex предложил правку вне переданного контекста.")
        current = replacements.get(name, originals[name][1])
        if current.count(before) != 1:
            raise CodexError("Не удалось однозначно найти фрагмент правки. Уточните место и повторите.")
        replacements[name] = current.replace(before, after, 1)
    if not replacements:
        return {"answer": answer["answer"], "files": [], "diff": ""}
    if any(_source(project, name) != originals[name][0] for name in replacements):
        raise CodexError("Исходные файлы изменились во время ответа. Отправьте запрос ещё раз.")
    prepared = {}
    diff = []
    for name, text in replacements.items():
        original = originals[name][0]
        newline = "\r\n" if b"\r\n" in original else "\n"
        encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
        prepared[name] = text.replace("\n", newline).encode(encoding)
        diff.extend(difflib.unified_diff(originals[name][1].splitlines(), text.splitlines(),
                                        fromfile="a/" + name, tofile="b/" + name, lineterm=""))
    patch = "\n".join(diff)
    if not patch or len(patch) > 30_000:
        raise CodexError("Размер текстовых правок вышел за пределы предпросмотра. Сузьте задачу.")
    directory.mkdir(parents=True, exist_ok=True)
    workspace = directory / "workspace"
    base = _git(project, "rev-parse", "HEAD").strip().decode("ascii")
    _git(project, "worktree", "add", "--detach", str(workspace), base)
    for name, content in prepared.items():
        patch_file = workspace / name
        if patch_file.resolve() != patch_file:
            raise CodexError("Рабочая копия содержит ссылку вместо файла.")
        patch_file.write_bytes(content)
    return {"answer": answer["answer"], "files": list(replacements), "diff": patch,
            "project": project, "workspace": workspace, "prepared": prepared,
            "originals": {name: originals[name][0] for name in replacements}}


def _replace(path, content):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        handle.write(content)
    try:
        temporary.chmod(path.stat().st_mode)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def apply_change(change):
    """Применить только проверенные файлы, если их версия в проекте осталась прежней."""
    project = change["project"]
    files = change["files"]
    if any(_source(project, name) != change["originals"][name] for name in files):
        raise CodexError("Файлы проекта изменились после подготовки правок. Запустите новую задачу.")
    applied = []
    try:
        for name in files:
            _replace(project / name, change["prepared"][name])
            applied.append(name)
    except OSError as error:
        for name in reversed(applied):
            _replace(project / name, change["originals"][name])
        raise CodexError("Не удалось записать правки. Проверьте доступ к файлам проекта.") from error
