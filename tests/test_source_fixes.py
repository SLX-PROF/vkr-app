"""Тесты исправлений источников: повторный запрос ЕГРЮЛ, ФИО из ИП, таймаут и повтор Офдаты, КАД."""
import threading
import time
from unittest.mock import Mock

import pytest
import requests

from apps.scrapers import base as scrapers_base
from apps.scrapers import ofdata
from apps.scrapers.base import BaseSource, SourceResult
from apps.scrapers.disqualified import DisqualifiedSource
from apps.scrapers.ofdata import KadSource

INN = "0000000018"
IP_INN = "000000000018"


class SlowSource(BaseSource):
    name, key, domain = "Медленный", "EGRUL", "example.test"

    def __init__(self, calls):
        super().__init__(mode="web")
        self.calls = calls

    def fetch_web(self, query):
        self.calls.append(query)
        time.sleep(0.2)
        return {"ok": 1}


def test_parallel_requests_for_same_inn_hit_source_once():
    calls = []
    results = []
    threads = [threading.Thread(target=lambda: results.append(SlowSource(calls).fetch(INN))) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(calls) == 1 and all(r.ok for r in results)


def test_disqualified_uses_ip_name_when_egrul_has_no_director(monkeypatch):
    egrul = SourceResult(ok=True, data={"full_name": "Индивидуальный предприниматель Образцов Пётр Сергеевич"})
    monkeypatch.setattr("apps.scrapers.disqualified.EgrulSource.fetch", lambda self, q: egrul)
    source = DisqualifiedSource(mode="web", source_modes={"EGRUL": "web"})
    http = Mock(return_value=Mock(json=lambda: {"data": [], "rowCount": 0}))
    monkeypatch.setattr(source, "http", http)
    assert source.fetch(IP_INN).ok
    assert http.call_args.kwargs["data"]["query"] == "Образцов Пётр Сергеевич"


def test_disqualified_without_any_name_is_unavailable(monkeypatch):
    monkeypatch.setattr("apps.scrapers.disqualified.EgrulSource.fetch",
                        lambda self, q: SourceResult(ok=True, data={"full_name": 'ООО "Ромашка"'}))
    result = DisqualifiedSource(mode="web", source_modes={"EGRUL": "web"}).fetch(INN)
    assert result.status == "unavailable" and "не указан руководитель" in result.error


def test_http_retries_timeout_once_then_succeeds(monkeypatch):
    monkeypatch.setattr(scrapers_base, "throttle", lambda domain: None)
    ok = Mock(raise_for_status=lambda: None)
    request = Mock(side_effect=[requests.Timeout(), ok])
    monkeypatch.setattr(requests, "request", request)
    assert SlowSource([]).http("GET", "https://example.test", retries=1) is ok
    assert request.call_count == 2


def test_http_gives_up_after_retries(monkeypatch):
    monkeypatch.setattr(scrapers_base, "throttle", lambda domain: None)
    request = Mock(side_effect=requests.ConnectionError())
    monkeypatch.setattr(requests, "request", request)
    with pytest.raises(requests.ConnectionError):
        SlowSource([]).http("GET", "https://example.test", retries=1)
    assert request.call_count == 1 + scrapers_base.CONNECT_RETRIES + 1  # сбои соединения повторяются дополнительно


def test_http_without_retries_fails_immediately(monkeypatch):
    request = Mock(side_effect=requests.Timeout())
    monkeypatch.setattr(requests, "request", request)
    monkeypatch.setattr(scrapers_base, "throttle", lambda domain: None)
    with pytest.raises(requests.Timeout):
        SlowSource([]).http("GET", "https://example.test")
    assert request.call_count == 1


def test_ofdata_request_uses_30s_timeout_and_one_retry(settings, monkeypatch):
    settings.OFDATA_API_KEY = "synthetic-private-key"
    settings.OFDATA_DAILY_LIMIT = 90
    source = KadSource(mode="api")
    payload = {"company": {"ИНН": INN}, "data": {}, "meta": {"status": "ok"}}
    http = Mock(return_value=Mock(json=lambda: payload))
    monkeypatch.setattr(source, "http", http)
    source.request_data("company", INN, time.monotonic() + 50)
    assert http.call_args.kwargs["timeout"] == ofdata.OFDATA_TIMEOUT == 30
    assert http.call_args.kwargs["retries"] == 1
    assert http.call_args.kwargs["retry_timeout"] is False


def test_timeout_message_is_user_friendly(monkeypatch):
    source = SlowSource([])
    monkeypatch.setattr(source, "fetch_web", Mock(side_effect=requests.Timeout()))
    result = source.fetch(INN)
    assert result.status == "timeout" and "повторите проверку" in result.error


def test_kad_reads_one_page_only():
    assert KadSource.max_pages == 1


def test_timeout_is_not_retried_when_disabled(monkeypatch):
    monkeypatch.setattr(scrapers_base, "throttle", lambda domain: None)
    request = Mock(side_effect=requests.Timeout())
    monkeypatch.setattr(requests, "request", request)
    with pytest.raises(requests.Timeout):
        SlowSource([]).http("GET", "https://example.test", retries=1, retry_timeout=False)
    assert request.call_count == 1


def test_connection_error_is_still_retried_when_timeout_retry_disabled(monkeypatch):
    monkeypatch.setattr(scrapers_base, "throttle", lambda domain: None)
    ok = Mock(raise_for_status=lambda: None)
    request = Mock(side_effect=[requests.ConnectionError(), ok])
    monkeypatch.setattr(requests, "request", request)
    assert SlowSource([]).http("GET", "https://example.test", retries=1, retry_timeout=False) is ok


def test_connect_timeout_is_retried_without_retries_setting(monkeypatch):
    monkeypatch.setattr(scrapers_base, "throttle", lambda domain: None)
    ok = Mock(raise_for_status=lambda: None)
    request = Mock(side_effect=[requests.ConnectTimeout(), requests.ConnectTimeout(), ok])
    monkeypatch.setattr(requests, "request", request)
    assert SlowSource([]).http("GET", "https://example.test") is ok
    assert request.call_args.kwargs["timeout"] == (scrapers_base.CONNECT_TIMEOUT, 15)


def test_read_timeout_is_not_treated_as_connect_failure(monkeypatch):
    monkeypatch.setattr(scrapers_base, "throttle", lambda domain: None)
    request = Mock(side_effect=requests.ReadTimeout())
    monkeypatch.setattr(requests, "request", request)
    with pytest.raises(requests.ReadTimeout):
        SlowSource([]).http("GET", "https://example.test")
    assert request.call_count == 1
