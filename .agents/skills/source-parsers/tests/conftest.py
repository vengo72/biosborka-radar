"""Приспособления pytest для тестов радара. Общие помощники — в helpers.py."""

from __future__ import annotations

import pytest

from helpers import FakeFetcher


@pytest.fixture
def fetcher() -> FakeFetcher:
    return FakeFetcher()
