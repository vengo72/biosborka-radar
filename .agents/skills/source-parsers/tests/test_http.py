"""Склад сырых ответов и HTTP-слой: один экземпляр файла, дневной кэш загрузок."""

from parsers.http import Fetcher, FetchResult
from parsers.store import RawStore


def test_same_content_is_stored_once(tmp_path):
    store = RawStore(tmp_path)
    first = store.put(b"PDF-BYTES", ".pdf")
    second = store.put(b"PDF-BYTES", ".pdf")
    assert first == second and first.startswith("raw-store/")
    assert store.path(first).read_bytes() == b"PDF-BYTES"
    assert store.put(b"OTHER", ".pdf") != first


def test_index_remembers_what_was_loaded_today(tmp_path):
    store = RawStore(tmp_path)
    assert store.loaded_today("file:abc") is None
    ref = store.put(b"X", ".bin")
    store.remember("file:abc", ref)
    assert store.loaded_today("file:abc") == ref
    # запись индекса за прошлый день кэшем не считается
    import json
    index = store.index_file
    data = json.loads(index.read_text(encoding="utf-8"))
    data["file:abc"]["day"] = "2000-01-01"
    index.write_text(json.dumps(data), encoding="utf-8")
    assert store.loaded_today("file:abc") is None


def test_garbage_collection_keeps_referenced_and_cached(tmp_path):
    store = RawStore(tmp_path)
    used = store.put(b"used", ".bin")
    cached = store.put(b"cached", ".bin")
    orphan = store.put(b"orphan", ".bin")
    store.remember("file:k", cached)
    removed = store.collect_garbage({used})
    assert removed == 1
    assert store.path(used).exists() and store.path(cached).exists()
    assert not store.path(orphan).exists()


def file_fetcher(tmp_path, downloads: list, chunked=False) -> Fetcher:
    """Реальный Fetcher с подменённой загрузкой: сеть не используется, число закачек считается."""
    fetcher = Fetcher(tmp_path / "snapshots" / "x", delay=0, store=RawStore(tmp_path))

    def download(url, **kwargs):
        downloads.append(url)
        return FetchResult(200, url, "", None, 0.0, b"PDF-BYTES")

    fetcher.get = download
    fetcher.get_chunked = lambda url, **kw: download(url, **kw)
    return fetcher


def test_file_is_downloaded_once_per_day(tmp_path):
    downloads = []
    first = file_fetcher(tmp_path, downloads).get_file("https://x/a.pdf", suffix=".pdf")
    second_fetcher = file_fetcher(tmp_path, downloads)
    second = second_fetcher.get_file("https://x/a.pdf", suffix=".pdf")
    assert downloads == ["https://x/a.pdf"]  # второй прогон взял файл со склада
    assert first.content == second.content == b"PDF-BYTES"
    assert second.raw_path == first.raw_path  # ссылка та же — дублей нет
    assert "из склада" in second_fetcher.notes[0]


def test_different_files_have_separate_entries(tmp_path):
    downloads = []
    for url in ("https://x/a.pdf", "https://x/b.pdf", "https://x/a.pdf"):
        file_fetcher(tmp_path, downloads).get_file(url, suffix=".pdf")
    assert downloads == ["https://x/a.pdf", "https://x/b.pdf"]


def test_stale_cache_is_refreshed(tmp_path):
    downloads = []
    fetcher = file_fetcher(tmp_path, downloads)
    fetcher.get_file("https://x/a.pdf", suffix=".pdf")
    import json
    index = fetcher.store.index_file
    data = json.loads(index.read_text(encoding="utf-8"))
    for key in data:
        data[key]["day"] = "2000-01-01"
    index.write_text(json.dumps(data), encoding="utf-8")
    file_fetcher(tmp_path, downloads).get_file("https://x/a.pdf", suffix=".pdf")
    assert downloads == ["https://x/a.pdf", "https://x/a.pdf"]


def test_failed_download_is_not_remembered(tmp_path):
    downloads = []
    fetcher = file_fetcher(tmp_path, downloads)
    fetcher.get = lambda url, **kw: FetchResult(503, url, "", None, 0.0, b"")
    assert fetcher.get_file("https://x/a.pdf", suffix=".pdf").status == 503
    assert fetcher.store._index() == {}
