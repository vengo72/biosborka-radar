#!/usr/bin/env bash
# Копирует изменённые файлы скилла из .agents в зеркальную копию .claude и сверяет копии.
# Запуск из корня репозитория:  bash .agents/skills/source-parsers/scripts/sync_mirror.sh
# Кэш Python (__pycache__) не копируется; файлы, которых в .agents больше нет, из зеркала удаляются.
set -euo pipefail
SRC=".agents/skills/source-parsers"
DST=".claude/skills/source-parsers"
[ -d "$SRC" ] && [ -d "$DST" ] || { echo "запустите из корня репозитория: нет $SRC или $DST" >&2; exit 2; }
tmp_src="$(mktemp)"; tmp_dst="$(mktemp)"
(cd "$SRC" && find . -type f -not -path '*/__pycache__/*' -not -name '*.pyc' | sort) > "$tmp_src"
while IFS= read -r f; do
  mkdir -p "$DST/$(dirname "$f")"
  if ! cmp -s "$SRC/$f" "$DST/$f"; then cp "$SRC/$f" "$DST/$f"; echo "synced: $f"; fi
done < "$tmp_src"
(cd "$DST" && find . -type f -not -path '*/__pycache__/*' -not -name '*.pyc' | sort) > "$tmp_dst"
while IFS= read -r f; do
  if ! grep -qxF "$f" "$tmp_src"; then rm -f "$DST/$f"; echo "removed from mirror: $f"; fi
done < "$tmp_dst"
find "$DST" -type d -empty -not -path "$DST" -delete
rm -f "$tmp_src" "$tmp_dst"
diff -r -x __pycache__ -x '*.pyc' "$SRC" "$DST" && echo "копии идентичны"
