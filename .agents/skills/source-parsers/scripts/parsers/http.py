"""HTTP-слой: вежливые запросы, повторы, склад сырых ответов, метрики.

Принципы:
- явный User-Agent с указанием проекта;
- пауза между запросами одного прогона (по умолчанию 1.5 с);
- повторы только на сетевые и серверные сбои (429, 5xx), без обхода блокировок;
- сырые ответы уходят на склад в одном экземпляре (parsers.store), срез хранит ссылку;
- Fetcher считает, что источник отдал (`seen`, `responses`), чтобы проверка
  прогона отличала «в источнике пусто» от «ответ не разобрался».
"""

from __future__ import annotations

import hashlib
import json
import time
import warnings
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

import requests
from requests.adapters import HTTPAdapter
from urllib3.exceptions import InsecureRequestWarning
from urllib3.util.retry import Retry

from .store import RawStore

USER_AGENT = "bio_sborka-radar/0.1 (research prototype; contact: repo vengo72/bio_sborka)"


@dataclass
class FetchResult:
    status: int
    url: str
    text: str
    raw_path: str | None  # ссылка на сырой ответ (raw_ref)
    elapsed: float
    content: bytes = b""  # сырые байты (для бинарных выгрузок: xlsx, pdf)

    def json(self) -> object:
        return json.loads(self.text)


@dataclass
class ResponseMeta:
    status: int
    url: str
    bytes: int
    raw_path: str | None
    elapsed: float


class Fetcher:
    """Один Fetcher на прогон источника; владеет каталогом среза и складом сырья.

    Атрибуты для адаптера:
    - source_id — идентификатор источника, проставляется ядром;
    - scope — параметры прогона: sphere, text, terms, details, from_dir;
    - seen — сколько элементов источник отдал по запросу; адаптер выставляет перед
      фильтрацией и лимитом;
    - store — склад сырых ответов; для дневного кэша используйте store.loaded_today().
    """

    def __init__(
        self,
        snapshot_dir: Path,
        delay: float = 1.5,
        timeout: float = 30.0,
        retries: int = 3,
        store: RawStore | None = None,
    ) -> None:
        self.snapshot_dir = Path(snapshot_dir)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.store = store or RawStore(self.snapshot_dir)
        self.delay = delay
        self.timeout = timeout
        self._last_request_at: float | None = None
        self.last_raw_ref: str | None = None  # ссылка на последний сохранённый ответ
        self.source_id: str = ""
        self.scope: dict = {}
        self.seen: int | None = None
        self.responses: list[ResponseMeta] = []
        self.notes: list[str] = []

        retry = Retry(
            total=retries,
            backoff_factor=2.0,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET", "POST"),
            raise_on_status=False,
        )
        self.session = requests.Session()
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.mount("http://", HTTPAdapter(max_retries=retry))
        self.session.headers.update({"User-Agent": USER_AGENT})

    def _throttle(self) -> None:
        if self._last_request_at is not None:
            gap = time.monotonic() - self._last_request_at
            if gap < self.delay:
                time.sleep(self.delay - gap)

    def save_raw(self, content: bytes, suffix: str) -> str:
        """Кладёт сырой ответ на склад и возвращает ссылку raw_ref."""
        self.last_raw_ref = self.store.put(content, suffix)
        return self.last_raw_ref

    def note(self, text: str) -> None:
        """Замечание прогона: попадает в notes.txt среза и в отчёт."""
        self.notes.append(text.rstrip())
        with (self.snapshot_dir / "notes.txt").open("a", encoding="utf-8") as fh:
            fh.write(text.rstrip() + "\n")

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        data: dict | bytes | None = None,
        json_body: object | None = None,
        headers: dict | None = None,
        suffix: str = ".txt",
        save: bool = True,
        verify: bool = True,
    ) -> FetchResult:
        if params:
            url = f"{url}?{urlencode(params, doseq=True)}"
        self._throttle()
        started = time.monotonic()
        try:
            response = self.session.request(
                method, url, data=data, json=json_body, headers=headers,
                timeout=self.timeout, verify=verify,
            )
        except requests.exceptions.SSLError as exc:
            if not verify:
                raise
            # Часть госпорталов РФ отдаёт цепочку с самоподписанным корнем:
            # повторяем без проверки TLS и фиксируем это в срезе
            self.note(f"TLS: проверка сертификата не прошла ({type(exc).__name__}), повтор без проверки")
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", InsecureRequestWarning)
                return self._request(method, url, data=data, json_body=json_body, headers=headers,
                                     suffix=suffix, save=save, verify=False)
        self._last_request_at = time.monotonic()
        content = response.content
        raw_path = self.save_raw(content, suffix) if save else None
        if response.encoding is None:
            response.encoding = response.apparent_encoding
        elapsed = time.monotonic() - started
        self.responses.append(ResponseMeta(response.status_code, response.url, len(content), raw_path, elapsed))
        return FetchResult(
            status=response.status_code,
            url=response.url,
            text=response.text,
            raw_path=raw_path,
            elapsed=elapsed,
            content=content,
        )

    def get(self, url: str, *, params: dict | None = None, **kwargs) -> FetchResult:
        return self._request("GET", url, params=params, **kwargs)

    def post(self, url: str, *, data=None, json_body=None, headers=None, **kwargs) -> FetchResult:
        return self._request(
            "POST", url, data=data, json_body=json_body, headers=headers, **kwargs
        )

    def get_chunked(self, url: str, *, suffix: str = ".bin", chunk_size: int = 15_000,
                    max_chunks: int = 500) -> FetchResult:
        """Загрузка файла Range-запросами: часть серверов mhlw.go.jp обрывает
        соединение после ~16 КБ."""
        started = time.monotonic()
        chunks: list[bytes] = []
        offset = 0
        for _ in range(max_chunks):
            self._throttle()
            response = self.session.get(
                url,
                headers={"Range": f"bytes={offset}-{offset + chunk_size - 1}"},
                timeout=self.timeout,
            )
            self._last_request_at = time.monotonic()
            if response.status_code not in (200, 206):
                raise RuntimeError(f"GET {url}: HTTP {response.status_code} на смещении {offset}")
            data = response.content
            if not data:
                break
            chunks.append(data)
            offset += len(data)
            if response.status_code == 200 or len(data) < chunk_size:
                break
        content = b"".join(chunks)
        raw_path = self.save_raw(content, suffix)
        self.responses.append(ResponseMeta(200, url, len(content), raw_path, time.monotonic() - started))
        return FetchResult(
            status=200, url=url, text="", raw_path=raw_path,
            elapsed=time.monotonic() - started, content=content,
        )

    def get_file(self, url: str, *, suffix: str, chunked: bool = False) -> FetchResult:
        """Файл выгрузки с дневным кэшем на складе: повторные прогоны дня не скачивают его заново."""
        key = "file:" + hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]
        cached = self.store.loaded_today(key)
        if cached:
            content = self.store.path(cached).read_bytes()
            self.note(f"файл взят из склада за сегодня: {url.rsplit('/', 1)[-1]}")
            self.responses.append(ResponseMeta(200, url, len(content), cached, 0.0))
            return FetchResult(200, url, "", cached, 0.0, content)
        result = self.get_chunked(url, suffix=suffix) if chunked else self.get(url, suffix=suffix)
        if result.status == 200 and result.content:
            if not result.raw_path:
                result.raw_path = self.save_raw(result.content, suffix)
            self.store.remember(key, result.raw_path)
        return result
