import datetime
from io import StringIO

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.models import Session
from django.core.files.base import ContentFile
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.contractors.models import CheckSession, Contractor, SourceData
from apps.documents.models import DocumentUpload, DocumentVerification, PrimaryDocument

pytestmark = pytest.mark.django_db

SECRET = "Секретный-Контрагент-123"


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path


@pytest.fixture
def work_data(media):
    user = get_user_model().objects.create_user("buh", password="x")
    user.groups.add(Group.objects.get(name="Бухгалтерия"))
    contractor = Contractor.objects.create(inn="7703317501", short_name=SECRET)
    session = CheckSession.objects.create(contractor=contractor, initiator=user, status="safe", score=0)
    SourceData.objects.create(session=session, source_name="ЕГРЮЛ", status="success", data={"a": 1})
    doc = PrimaryDocument(doc_type="upd", number="1", date=datetime.date(2026, 1, 1), inn="7703317501",
                          processing={"signature_checks": [{"signature_file": "document_signatures/a.sig"}]})
    doc.file.save("scan.pdf", ContentFile(b"pdf"), save=False)
    doc.save()
    DocumentVerification.objects.create(document=doc, contractor=contractor)
    upload = DocumentUpload(original_name="u.pdf", sha256="0" * 64, user=user, document=doc)
    upload.file.save("u.pdf", ContentFile(b"pdf"), save=True)
    (media / "document_signatures").mkdir()
    (media / "document_signatures" / "a.sig").write_bytes(b"sig")
    (media / "document_signatures" / "orphan.sig").write_bytes(b"sig")
    return user


def run(*args):
    out = StringIO()
    call_command("reset_work_data", *args, stdout=out)
    return out.getvalue()


def counts():
    return [m.objects.count() for m in (Contractor, CheckSession, SourceData, PrimaryDocument,
                                        DocumentVerification, DocumentUpload)]


def test_dry_run_counts_and_deletes_nothing(work_data, media):
    output = run()
    assert "Пробный запуск" in output and "Файлы: 4" in output
    assert counts() == [1] * 6
    assert len([p for p in media.rglob("*") if p.is_file()]) == 4


def test_yes_deletes_work_data_and_files(work_data, media):
    output = run("--yes")
    assert counts() == [0] * 6
    assert [p for p in media.rglob("*") if p.is_file()] == []
    assert "Удалено" in output


def test_yes_keeps_users_groups_and_sessions(work_data, client):
    client.force_login(work_data)
    run("--yes")
    assert get_user_model().objects.filter(username="buh").exists()
    assert Group.objects.filter(name="Бухгалтерия").exists()
    assert Session.objects.count() == 1


def test_output_has_no_data_content(work_data):
    assert SECRET not in run() and "7703317501" not in run("--yes")


def test_unknown_flag_value_is_rejected(work_data):
    with pytest.raises(CommandError):
        run("--yes=1")
    assert counts() == [1] * 6


def test_works_on_empty_database_and_missing_dirs(media):
    assert "Файлы: 0" in run("--yes")
