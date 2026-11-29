"""Показ карточки по быстрым источникам и дописывание медленных в фоне."""
import pytest

from apps.contractors import services
from apps.scrapers.explain import SOURCE_HELP
from apps.scrapers.sources import ALL_SOURCES

pytestmark = pytest.mark.django_db

INN = "0000000025"  # синтетическая ликвидированная компания


def test_deferred_check_starts_with_fast_sources_only(monkeypatch):
    started = []
    monkeypatch.setattr(services, "_spawn", lambda func, *args: started.append((func, args)))
    session = services.run_check(INN, defer_slow=True)
    names = set(session.sources.values_list("source_name", flat=True))
    assert names == {c.name for c in ALL_SOURCES if c.key in services.FAST_KEYS}
    assert not session.is_complete and session.in_progress and session.is_partial
    assert started == [(services.finish_check, (session.pk, INN, None))]


def test_finish_check_adds_slow_sources_and_matches_full_check(monkeypatch):
    monkeypatch.setattr(services, "_spawn", lambda func, *args: func(*args))
    session = services.run_check(INN, defer_slow=True)
    session.refresh_from_db()
    full = services.run_check(INN)
    assert session.is_complete and not session.in_progress
    assert session.sources.count() == len(ALL_SOURCES)
    assert (session.status, session.score, session.is_partial) == (full.status, full.score, full.is_partial)
    assert [f["code"] for f in session.factors] == [f["code"] for f in full.factors]


def test_finish_check_failure_still_completes_session(monkeypatch):
    monkeypatch.setattr(services, "_spawn", lambda func, *args: None)
    session = services.run_check(INN, defer_slow=True)
    monkeypatch.setattr(services, "fetch_all", lambda *a, **k: 1 / 0)
    services.finish_check(session.pk, INN)
    session.refresh_from_db()
    assert session.is_complete and session.is_partial


def test_card_shows_progress_and_explanations(client, django_user_model, monkeypatch):
    from django.contrib.auth.models import Group

    from apps.core.roles import SECURITY
    monkeypatch.setattr(services, "_spawn", lambda func, *args: None)
    session = services.run_check(INN, defer_slow=True)
    user = django_user_model.objects.create_user("progress", password="x")
    user.groups.add(Group.objects.get(name=SECURITY))
    client.force_login(user)
    page = client.get(f"/contractors/{session.contractor.pk}/").content.decode()
    assert "Предварительный результат" in page and "опрашивается" in page and "location.reload" in page
    assert "Почему «получены не все показатели»" in page


def test_every_source_has_help_text():
    assert {c.name for c in ALL_SOURCES} <= set(SOURCE_HELP)
