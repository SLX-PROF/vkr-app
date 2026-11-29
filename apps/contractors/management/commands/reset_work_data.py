"""Очистка рабочих данных: проверки, контрагенты, документы и загруженные файлы."""
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.contractors.models import CheckSession, Contractor, SourceData
from apps.documents.models import DocumentUpload, DocumentVerification, PrimaryDocument

# Каталоги хранилища, в которые приложение сохраняет загруженные файлы.
FILE_DIRS = ("documents", "document_uploads", "document_signatures")


def _list_files(directory):
    """Все файлы каталога хранилища, включая вложенные; нет каталога — пустой список."""
    try:
        subdirs, files = default_storage.listdir(directory)
    except (FileNotFoundError, NotADirectoryError):
        return []
    found = [f"{directory}/{name}" for name in files]
    for sub in subdirs:
        found += _list_files(f"{directory}/{sub}")
    return found


def collect_files():
    """Имена файлов: сохранённые в БД (в том числе подписи) и лежащие в каталогах без записи."""
    names = set()
    for model in (PrimaryDocument, DocumentUpload):
        names.update(model.objects.exclude(file="").values_list("file", flat=True))
    for processing in PrimaryDocument.objects.values_list("processing", flat=True):
        for check in (processing or {}).get("signature_checks", []):
            if check.get("signature_file"):
                names.add(check["signature_file"])
    for directory in FILE_DIRS:
        names.update(_list_files(directory))
    return sorted(names)


class Command(BaseCommand):
    help = ("Удалить рабочие данные: проверки, источники, контрагентов, документы, загрузки и файлы. "
            "Пользователи, группы, сессии и настройки не затрагиваются. Без --yes — только подсчёт.")

    def add_arguments(self, parser):
        parser.add_argument("--yes", action="store_true",
                            help="Подтвердить безвозвратное удаление (без флага выполняется пробный запуск)")

    def handle(self, *args, **options):
        models = [("Данные источников", SourceData), ("Проверки", CheckSession),
                  ("Контрагенты", Contractor), ("Сверки документов", DocumentVerification),
                  ("Загрузки", DocumentUpload), ("Документы", PrimaryDocument)]
        counts = [(label, model.objects.count()) for label, model in models]
        files = collect_files()
        for label, count in counts:
            self.stdout.write(f"{label}: {count}")
        self.stdout.write(f"Файлы: {len(files)}")

        if not options["yes"]:
            self.stdout.write("Пробный запуск: ничего не удалено. Для удаления добавьте --yes.")
            return

        try:
            with transaction.atomic():
                # Порядок важен: загрузки ссылаются на документы с защитой от удаления.
                DocumentUpload.objects.all().delete()
                PrimaryDocument.objects.all().delete()
                Contractor.objects.all().delete()
        except Exception as error:
            raise CommandError(f"Данные не удалены, файлы не тронуты: {type(error).__name__}") from error

        failed = 0
        for name in files:
            try:
                default_storage.delete(name)
            except OSError:
                failed += 1
        self.stdout.write(f"Удалено записей: {sum(count for _, count in counts)}; "
                          f"файлов: {len(files) - failed}.")
        if failed:
            raise CommandError(f"Не удалось удалить файлов: {failed}. Повторите команду с --yes.")
