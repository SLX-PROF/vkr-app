"""Тесты ветвей обработки ошибок: деградация источников, файлов и подписей (синтетические данные)."""
import io
import json
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired

import pytest
from django.contrib.auth.models import Group
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from apps.documents import extraction, signatures
from apps.documents.extraction import ExtractionError, extract_fields, process_file
from apps.documents.models import PrimaryDocument
from apps.scrapers.base import SourceResult
from apps.scrapers.disqualified import DisqualifiedSource, normalize_registry, parse_date

INN = "0000000018"


# ---------- реестр дисквалифицированных ----------

def test_parse_date_formats_and_garbage():
    assert parse_date("31.12.2026").year == 2026
    assert parse_date("2026-12-31").month == 12
    assert parse_date("не дата") is None and parse_date(None) is None


def test_registry_bad_format_is_unavailable():
    from apps.scrapers.base import SourceUnavailable
    with pytest.raises(SourceUnavailable):
        normalize_registry({"data": "x"}, INN, "Иванов Иван Иванович")


def test_registry_truncated_results_are_marked():
    value = normalize_registry({"data": [], "rowCount": 99}, INN, "Иванов Иван Иванович")
    assert "full_search_results" in value["unavailable_fields"] and not value["found"]


def _source(mode):
    return DisqualifiedSource(mode="web", source_modes={"EGRUL": mode})


def test_web_mode_with_mock_egrul_is_unavailable():
    result = _source("mock").fetch(INN)
    assert not result.ok and result.status == "unavailable"


def test_web_mode_without_director_is_unavailable(monkeypatch):
    monkeypatch.setattr("apps.scrapers.disqualified.EgrulSource.fetch",
                        lambda self, q: SourceResult(ok=False, error="нет", status="unavailable"))
    result = _source("web").fetch(INN)
    assert not result.ok and "руководителе" in result.error and "нет" in result.error


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def json(self):
        return self.payload


def _web(monkeypatch, payload):
    monkeypatch.setattr("apps.scrapers.disqualified.EgrulSource.fetch",
                        lambda self, q: SourceResult(ok=True, data={"director_name": "Образцов Пётр Сергеевич"}))
    monkeypatch.setattr(DisqualifiedSource, "http", lambda self, *a, **kw: _Response(payload))
    return _source("web").fetch(INN)


def test_web_mode_captcha_is_unavailable(monkeypatch):
    result = _web(monkeypatch, {"captchaRequired": True})
    assert not result.ok and "CAPTCHA" in result.error


def test_web_mode_empty_registry_is_success(monkeypatch):
    result = _web(monkeypatch, {"data": [], "rowCount": 0})
    assert result.ok and result.data["found"] is False


# ---------- извлечение реквизитов ----------

def test_extract_fields_full_document():
    text = ("Универсальный передаточный документ № 17 от 20.05.2026\nИНН 0000000018\n"
            "Итого к оплате: 1 200 000,00\nГенеральный директор Образцов Пётр Сергеевич")
    fields, inns, notes = extract_fields(text)
    assert fields["doc_type"] == "upd" and fields["number"] == "17" and fields["date"] == "2026-05-20"
    assert fields["amount"] == "1200000.00" and fields["signer_name"] == "Образцов Пётр Сергеевич"
    assert inns == ["0000000018"] and notes


def test_extract_fields_several_inns_and_bad_date():
    text = "Счёт-фактура от 31.02.2026 ИНН 0000000018 ИНН 0000000025"
    fields, inns, notes = extract_fields(text)
    assert "inn" not in fields and "date" not in fields and len(inns) == 2
    assert any("несколько ИНН" in n for n in notes)


@pytest.mark.parametrize("text,kind", [("КС-2 акт", "ks2"), ("форма КС-3", "ks3"), ("ТОРГ-12", "torg12"),
                                        ("Счёт на оплату", "invoice")])
def test_extract_fields_document_types(text, kind):
    assert extract_fields(text)[0]["doc_type"] == kind


def test_run_errors(monkeypatch):
    def missing(*a, **kw):
        raise FileNotFoundError

    monkeypatch.setattr(extraction.subprocess, "run", missing)
    with pytest.raises(ExtractionError, match="не установлены"):
        extraction._run(["x"])

    def slow(*a, **kw):
        raise TimeoutExpired("x", 1)

    monkeypatch.setattr(extraction.subprocess, "run", slow)
    with pytest.raises(ExtractionError, match="не завершилось"):
        extraction._run(["x"])


def test_process_file_too_big(tmp_path, monkeypatch):
    monkeypatch.setattr(extraction, "MAX_BYTES", 5)
    path = tmp_path / "a.png"
    path.write_bytes(b"123456789")
    with pytest.raises(ExtractionError, match="6 МБ"):
        process_file(path)


def test_process_file_rejects_gif(tmp_path):
    path = tmp_path / "a.gif"
    Image.new("RGB", (10, 10)).save(path, "GIF")
    with pytest.raises(ExtractionError, match="PNG/JPEG"):
        process_file(path)


def test_process_file_png_uses_ocr(tmp_path, monkeypatch):
    path = tmp_path / "a.png"
    Image.new("RGB", (10, 10)).save(path, "PNG")
    monkeypatch.setattr(extraction, "_ocr", lambda p: "Счёт на оплату № 5 от 01.06.2026 ИНН 0000000018")
    result = process_file(path)
    assert result["method"] == "ocr" and result["fields"]["number"] == "5"


def test_process_file_empty_text(tmp_path, monkeypatch):
    path = tmp_path / "a.png"
    Image.new("RGB", (10, 10)).save(path, "PNG")
    monkeypatch.setattr(extraction, "_ocr", lambda p: "   ")
    with pytest.raises(ExtractionError, match="Текст не обнаружен"):
        process_file(path)


def test_process_file_text_pdf(tmp_path):
    from reportlab.pdfgen import canvas
    path = tmp_path / "a.pdf"
    pdf = canvas.Canvas(str(path))
    pdf.drawString(50, 800, "Invoice No 7 from 01.06.2026 INN 0000000018 total amount")
    pdf.save()
    result = process_file(path)
    assert result["method"] == "pdf_text" and result["pages"] == 1 and result["signature_fields"] == 0


def test_extract_file_wraps_subprocess_errors(monkeypatch):
    def broken(*a, **kw):
        raise TimeoutExpired("x", 1)

    monkeypatch.setattr(extraction.subprocess, "run", broken)
    with pytest.raises(ExtractionError, match="отведённое время"):
        extraction.extract_file("x")
    monkeypatch.setattr(extraction.subprocess, "run",
                        lambda *a, **kw: CompletedProcess(a, 0, stdout=json.dumps({"error": "плохо"}).encode()))
    with pytest.raises(ExtractionError, match="плохо"):
        extraction.extract_file("x")


# ---------- подписи ----------

def test_verify_cms_empty_signature():
    result = signatures.verify_cms(b"data", b"")
    assert result["integrity"] == "unknown" and "пуст" in result["message"]


def test_verify_cms_tool_missing(monkeypatch):
    def missing(*a, **kw):
        raise FileNotFoundError

    monkeypatch.setattr(signatures, "_command", missing)
    result = signatures.verify_cms(b"data", b"sig")
    assert result["integrity"] == "unknown" and "недоступна" in result["message"]


def test_verify_cms_pem_format_and_failure(monkeypatch):
    seen = []

    def fake(args, **kw):
        seen.append(args)
        return CompletedProcess(args, 4, stdout=b"", stderr=b"content verify error")

    monkeypatch.setattr(signatures, "_command", fake)
    result = signatures.verify_cms(b"data", b"-----BEGIN CMS-----\nAAAA\n-----END CMS-----")
    assert result["integrity"] == "invalid" and "PEM" in seen[0]


def test_verify_cms_other_content_signed(monkeypatch):
    # OpenSSL «успешно» вернулся, но файл с извлечённым содержимым не создан — это не валидная подпись
    monkeypatch.setattr(signatures, "_command", lambda args, **kw: CompletedProcess(args, 0, stdout=b"", stderr=b""))
    result = signatures.verify_cms(b"data", b"sig")
    assert result["integrity"] == "invalid" and "другое содержимое" in result["message"]


@pytest.mark.parametrize("stderr,trust,revocation", [
    (b"certificate revoked", "failed", "revoked"),
    (b"certificate has expired", "failed", "not_checked"),
    (b"something else", "unknown", "not_checked")])
def test_verify_cms_trust_outcomes(monkeypatch, settings, stderr, trust, revocation):
    settings.SIGNATURE_TRUST_BUNDLE = "/nonexistent/bundle.pem"

    def fake(args, **kw):
        if "-out" in args:
            Path(args[args.index("-out") + 1]).write_bytes(b"data")
            Path(args[args.index("-signer") + 1]).write_bytes(b"not a certificate")
            if "-CAfile" in args:
                return CompletedProcess(args, 2, stdout=b"", stderr=stderr)
            return CompletedProcess(args, 0, stdout=b"", stderr=b"")
        return CompletedProcess(args, 1, stdout=b"", stderr=b"")

    monkeypatch.setattr(signatures, "_command", fake)
    result = signatures.verify_cms(b"data", b"sig")
    assert result["integrity"] == "valid" and result["trust"] == trust and result["revocation"] == revocation


def test_verify_cms_trust_verified(monkeypatch, settings):
    settings.SIGNATURE_TRUST_BUNDLE = "/nonexistent/bundle.pem"

    def fake(args, **kw):
        if "-out" in args:
            Path(args[args.index("-out") + 1]).write_bytes(b"data")
            Path(args[args.index("-signer") + 1]).write_bytes(b"x")
        return CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(signatures, "_command", fake)
    result = signatures.verify_cms(b"data", b"sig")
    assert result["trust"] == "verified" and result["revocation"] == "verified"


def test_verify_pdf_without_signatures_and_with_garbage():
    from reportlab.pdfgen import canvas
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer)
    pdf.drawString(10, 10, "plain")
    pdf.save()
    assert signatures.verify_pdf(buffer.getvalue()) == []
    broken = signatures.verify_pdf(b"not a pdf")
    assert broken[0]["integrity"] == "unknown"


def test_verify_pdf_marks_appended_data(monkeypatch):
    monkeypatch.setattr(signatures, "pdf_signature_parts", lambda content: [(b"a", b"b", False)])
    monkeypatch.setattr(signatures, "verify_cms", lambda *a, **kw: {"integrity": "valid", "message": "ok"})
    result = signatures.verify_pdf(b"x")[0]
    assert result["covers_current_file"] is False and "добавлены данные" in result["message"]


# ---------- представления документов ----------

@pytest.fixture
def user_client(client, django_user_model):
    user = django_user_model.objects.create_user("sb", password="x")
    user.groups.add(Group.objects.get(name="СБ и юристы"))
    client.force_login(user)
    return client


@pytest.mark.django_db
def test_upload_form_rejects_bad_extension(user_client):
    response = user_client.post(reverse("documents:upload"),
                                {"file": SimpleUploadedFile("a.exe", b"MZ")})
    assert response.status_code == 200 and "Поддерживаются PDF" in response.content.decode()


@pytest.mark.django_db
def test_upload_extraction_error_removes_upload(user_client, monkeypatch):
    def fail(path):
        raise ExtractionError("Файл не годится")

    monkeypatch.setattr("apps.documents.views.extract_file", fail)
    response = user_client.post(reverse("documents:upload"),
                                {"file": SimpleUploadedFile("a.pdf", b"%PDF-1.4 x")})
    assert "Файл не годится" in response.content.decode()
    from apps.documents.models import DocumentUpload
    assert DocumentUpload.objects.count() == 0


@pytest.mark.django_db
def test_upload_then_confirm_creates_document(user_client, monkeypatch):
    extracted = {"method": "pdf_text", "pages": 1, "sha256": "0" * 64, "signature_fields": 0, "notes": [],
                 "fields": {"doc_type": "upd", "number": "9", "date": "2026-05-20", "inn": INN}}
    monkeypatch.setattr("apps.documents.views.extract_file", lambda path: extracted)
    response = user_client.post(reverse("documents:upload"),
                                {"file": SimpleUploadedFile("упд.pdf", b"%PDF-1.4 x")})
    assert response.status_code == 302
    review = response["Location"]
    assert user_client.get(review).status_code == 200
    answer = user_client.post(review, {"doc_type": "upd", "number": "9", "date": "2026-05-20", "inn": INN,
                                       "amount": "100", "signer_name": "Образцов П.С.",
                                       "signer_position": "Генеральный директор", "confirmed": "on"})
    assert answer.status_code == 302
    document = PrimaryDocument.objects.get()
    assert document.processing["original_name"] == "упд.pdf"
    # повторное открытие подтверждённой загрузки ведёт на результат
    assert user_client.get(review)["Location"] == reverse("documents:result", args=[document.pk])
    download = user_client.get(reverse("documents:file", args=[document.pk]))
    assert download.status_code == 200 and download["Cache-Control"] == "private, no-store"


@pytest.mark.django_db
def test_file_without_attachment_is_404(user_client):
    document = PrimaryDocument.objects.create(doc_type="upd", number="1", date="2026-05-20", inn=INN)
    assert user_client.get(reverse("documents:file", args=[document.pk])).status_code == 404
    answer = user_client.post(reverse("documents:signature", args=[document.pk]), {"kind": "embedded"})
    assert answer.status_code == 302
