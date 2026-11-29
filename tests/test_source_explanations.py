from apps.scrapers.disqualified import individual_name
from apps.scrapers.explain import missing_notes


def test_individual_entrepreneur_name_is_taken_from_full_name():
    egrul = {"full_name": "Индивидуальный предприниматель Образцов Пётр Сергеевич"}
    assert individual_name(egrul, "000000000018") == "Образцов Пётр Сергеевич"


def test_legal_entity_has_no_individual_name_fallback():
    assert individual_name({"full_name": 'ООО "Ромашка"'}, "0000000018") == ""


def test_missing_notes_are_russian_and_keep_unknown_fields():
    notes = missing_notes({"unavailable_fields": ["active_proceedings", "new_field"]})
    assert "производств" in notes[0] and "new_field" in notes[1]
    assert missing_notes({}) == []


def test_individual_name_requires_surname_and_given_name():
    assert individual_name({"full_name": "ИП Образцов"}, "000000000018") == ""
    assert individual_name({"full_name": "ИП Образцов Пётр"}, "000000000018") == "Образцов Пётр"
    assert individual_name({}, "000000000018") == ""


def test_card_shows_notes_for_partial_source(client, django_user_model):
    from apps.contractors.models import CheckSession, Contractor, SourceData
    user = django_user_model.objects.create_user("u", password="p", is_superuser=True, is_staff=True)
    contractor = Contractor.objects.create(inn="0000000018", short_name="ООО «Учебный пример»")
    check = CheckSession.objects.create(contractor=contractor, initiator=user, score=0, status="safe")
    SourceData.objects.create(session=check, source_name="ФССП", status="success", mode="api",
                              data={"unavailable_fields": ["active_proceedings"]})
    client.force_login(user)
    page = client.get(f"/contractors/{contractor.pk}/")
    assert "окончании исполнительных производств" in page.content.decode()
