"""Оркестратор проверки: опрос всех источников параллельно, скоринг, сохранение результата."""
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import date

from django.db import connection, transaction
from django.utils import timezone

from apps.core.validators import validate_inn
from apps.reports.scoring import SCORING_CONFIG, calculate_risk_score, config_from_env
from apps.scrapers.base import SourceResult
from apps.scrapers.sources import ALL_SOURCES

from .models import CheckSession, Contractor, SourceData

log = logging.getLogger("scrapers")

FAST_KEYS = {"EGRUL", "TRANSPARENT", "CBR"}  # отвечают за 1–4 с: из них строится карточка сразу
TOTAL_BUDGET = 60  # секунд на все источники — проектное ограничение, фактическое время см. docs/testing_report.md

EGRUL_STATUS = {
    "active": Contractor.Status.ACTIVE,
    "liquidating": Contractor.Status.LIQUIDATING,
    "liquidated": Contractor.Status.LIQUIDATED,
    "bankrupt": Contractor.Status.BANKRUPT,
}


def fetch_all(inn: str, source_modes=None, keys=None) -> dict:
    """Запускает источники (все или только с ключами из keys) параллельно;
    не успевшие за TOTAL_BUDGET получают статус «таймаут»."""
    sources = [cls(mode=source_modes[cls.key], source_modes=source_modes) if source_modes else cls()
               for cls in ALL_SOURCES if keys is None or getattr(cls, "key", None) in keys]
    pool = ThreadPoolExecutor(max_workers=len(sources))
    futures = {pool.submit(source.fetch, inn): source for source in sources}
    done, _ = wait(futures, timeout=TOTAL_BUDGET)
    pool.shutdown(wait=False, cancel_futures=True)
    results = {}
    for future, source in futures.items():
        if future not in done:
            result = SourceResult(ok=False, error=f"Превышен общий лимит времени {TOTAL_BUDGET} с",
                                  elapsed=TOTAL_BUDGET, status="timeout")
        else:
            try:
                result = future.result()
            except Exception as exc:  # noqa: BLE001 — защита оркестратора от ошибки реализации провайдера
                result = SourceResult(ok=False, error=f"Ошибка провайдера: {type(exc).__name__}", status="error")
        results[source] = result
    return results


def update_contractor(inn: str, egrul: dict | None, bankrupt: bool) -> Contractor:
    """Создаёт или обновляет карточку; если ЕГРЮЛ не ответил, прежние данные не затираются."""
    contractor, _ = Contractor.objects.get_or_create(inn=inn)
    if egrul:
        for name in ("ogrn", "full_name", "short_name", "director_name", "director_position", "address"):
            if egrul.get(name):
                setattr(contractor, name, egrul[name])
        contractor.okved = egrul.get("okved_main") or contractor.okved
        if egrul.get("registration_date"):
            contractor.registration_date = date.fromisoformat(egrul["registration_date"])
        contractor.status = EGRUL_STATUS.get(egrul.get("status"), Contractor.Status.ACTIVE)
        contractor.egrul_updated_at = timezone.now()
    if bankrupt:
        contractor.status = Contractor.Status.BANKRUPT
    contractor.save()
    return contractor


def _spawn(func, *args):
    """Запуск фоновой доработки проверки (в тестах подменяется синхронным вызовом)."""
    def target():
        try:
            func(*args)
        finally:
            connection.close()  # соединение потока с БД не должно оставаться открытым

    threading.Thread(target=target, daemon=True).start()


def _score(results: dict):
    """Скоринг по имеющимся результатам; источники, которых ещё нет, считаются неполученными."""
    data = {source.key: (result.data if result.ok else None) for source, result in results.items()}
    for cls in ALL_SOURCES:
        data.setdefault(cls.key, None)
    config = {**SCORING_CONFIG, **config_from_env()}
    return data, config, calculate_risk_score(data, config)


def _save_sources(session, results: dict) -> None:
    SourceData.objects.bulk_create(
        SourceData(session=session, source_name=source.name, data=result.data,
                   status=result.status, elapsed=result.elapsed, mode=source.mode, error=result.error)
        for source, result in results.items()
    )


def run_check(inn: str, user=None, source_modes=None, defer_slow=False) -> CheckSession:
    """Полная проверка контрагента по ИНН. Неверный ИНН — ValidationError.

    defer_slow=True: сеанс создаётся по быстрым источникам (ЕГРЮЛ, Прозрачный бизнес, ЦБ), а медленные
    (ФССП, ЕФРСБ, КАД, дисквалифицированные) опрашиваются в фоне и дописываются в тот же сеанс.
    """
    validate_inn(inn)
    started_at = timezone.now()
    if defer_slow:
        results = fetch_all(inn, source_modes, keys=FAST_KEYS)
    else:
        results = fetch_all(inn, source_modes) if source_modes else fetch_all(inn)
    data, config, score = _score(results)
    bankrupt = bool((data["EFRSB"] or {}).get("bankruptcy"))
    with transaction.atomic():
        contractor = update_contractor(inn, data["EGRUL"], bankrupt)
        transparent = data["TRANSPARENT"] or {}
        registered = transparent.get("registration_date")
        if registered:
            contractor.registration_date = date.fromisoformat(registered)
            contractor.save(update_fields=["registration_date"])
        for target, field in (("address", "address"), ("okved", "okved_main")):
            if transparent.get(field):
                setattr(contractor, target, transparent[field])
                contractor.save(update_fields=[target])
        session = CheckSession.objects.create(
            contractor=contractor, initiator=user, status=score.status, score=score.score,
            factors=score.factors_as_dicts(), is_partial=score.partial,
            started_at=started_at, is_complete=not defer_slow,
            scoring_config=config, is_demo=any(s.mode == "mock" for s in results),
        )
        _save_sources(session, results)
    if defer_slow:
        _spawn(finish_check, session.pk, inn, source_modes)
    return session


def finish_check(session_id: int, inn: str, source_modes=None) -> None:
    """Опрашивает медленные источники и пересчитывает результат сеанса; всегда помечает сеанс завершённым."""
    try:
        session = CheckSession.objects.select_related("contractor").get(pk=session_id)
        slow = fetch_all(inn, source_modes, keys={c.key for c in ALL_SOURCES} - FAST_KEYS)
        by_name = {c.name: c for c in ALL_SOURCES}
        fast = {}
        for stored in session.sources.all():
            cls = by_name[stored.source_name]
            source = cls(mode=stored.mode, source_modes=source_modes)
            fast[source] = SourceResultView(stored)
        data, config, score = _score({**fast, **slow})
        with transaction.atomic():
            _save_sources(session, slow)
            if (data["EFRSB"] or {}).get("bankruptcy"):
                session.contractor.status = Contractor.Status.BANKRUPT
                session.contractor.save(update_fields=["status"])
            session.status, session.score = score.status, score.score
            session.factors, session.is_partial = score.factors_as_dicts(), score.partial
            session.is_demo = session.is_demo or any(s.mode == "mock" for s in slow)
            session.is_complete = True
            session.save()
    except Exception:  # noqa: BLE001 — фоновый поток не должен оставлять сеанс «в процессе»
        log.exception("finish_check session=%s failed", session_id)
        CheckSession.objects.filter(pk=session_id).update(is_complete=True)


class SourceResultView:
    """Сохранённый SourceData в виде, пригодном для скоринга (ok, data)."""

    def __init__(self, stored):
        self.ok = stored.status == "success"
        self.data = stored.data
