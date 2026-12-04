"""Точка входа радара: python radar.py <list|run|check> …

Примеры:
  python radar.py list
  python radar.py run --base --sphere oncology --limit 10
  python radar.py run --query "abiraterone" --source jp_jrct --source ru_zakupki
  python radar.py check
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from parsers.cli import main  # noqa: E402

if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):  # консоль Windows по умолчанию не в UTF-8
        if getattr(stream, "encoding", "") and stream.encoding.lower().replace("-", "") != "utf8":
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
