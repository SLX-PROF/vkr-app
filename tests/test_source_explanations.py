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
