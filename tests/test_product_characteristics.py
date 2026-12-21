from __future__ import annotations

from app.models import (
    DocumentCharacteristicSet,
    ProductCharacteristic,
    TenderPosition,
)
from app.services.product_characteristics import (
    associate_characteristic_sets,
    ensure_position_identity,
    finalize_position_characteristics,
    normalize_product_category,
)


def test_position_key_is_stable_and_source_row_specific() -> None:
    first = TenderPosition(
        product="Светильник",
        quantity=2,
        unit="шт",
        sourceReference={"fileName": "ТЗ.xlsx", "sheet": "Лист1", "row": 7},
    )
    same = ensure_position_identity(first, ordinal=99)
    repeated = ensure_position_identity(first, ordinal=1)
    second = ensure_position_identity(
        first.model_copy(
            update={
                "sourceReference": first.sourceReference.model_copy(update={"row": 8})
            }
        )
    )

    assert same.positionKey == repeated.positionKey
    assert same.positionKey.startswith("pos_")
    assert second.positionKey != same.positionKey


def test_characteristics_attach_by_article_with_high_confidence() -> None:
    positions = [
        TenderPosition(product="Светильник", article="A-100"),
        TenderPosition(product="Светильник", article="A-200"),
    ]
    characteristic_set = DocumentCharacteristicSet(
        productHint="Светильник",
        article="A-200",
        characteristics=[
            ProductCharacteristic(name="Мощность", value="40 Вт")
        ],
    )

    associated, unresolved, warnings, debug = associate_characteristic_sets(
        positions,
        [characteristic_set],
    )

    assert not unresolved
    assert not warnings
    assert not associated[0].characteristics
    characteristic = associated[1].characteristics[0]
    assert characteristic.associationMethod == "article"
    assert characteristic.associationConfidence == 0.99
    assert characteristic.targetPositionKey == associated[1].positionKey
    assert debug["attachedCharacteristicCount"] == 1


def test_same_name_does_not_attach_when_multiple_positions_are_possible() -> None:
    positions = [
        TenderPosition(
            product="Лампа настенная",
            sourceReference={"fileName": "ТЗ.docx", "table": "1", "row": 2},
        ),
        TenderPosition(
            product="Лампа настенная",
            sourceReference={"fileName": "ТЗ.docx", "table": "1", "row": 3},
        ),
    ]
    characteristic_set = DocumentCharacteristicSet(
        productHint="Лампа настенная",
        characteristics=[
            ProductCharacteristic(name="Мощность", value="20 Вт")
        ],
    )

    associated, unresolved, warnings, debug = associate_characteristic_sets(
        positions,
        [characteristic_set],
    )

    assert all(not position.characteristics for position in associated)
    assert len(unresolved) == 1
    assert unresolved[0].associationMethod == "unresolved"
    assert warnings
    assert debug["ambiguousSetCount"] == 1


def test_same_name_attaches_by_explicit_position_number_from_evidence() -> None:
    positions = [
        TenderPosition(product="Трансформатор силовой", evidence="1. Трансформатор силовой"),
        TenderPosition(product="Трансформатор силовой", evidence="2. Трансформатор силовой"),
    ]
    characteristic_set = DocumentCharacteristicSet(
        productHint="Трансформатор силовой",
        evidence="2. Трансформатор силовой. Номинальная мощность: 630 кВА.",
        characteristics=[
            ProductCharacteristic(name="Номинальная мощность", value="630 кВА")
        ],
    )

    associated, unresolved, warnings, debug = associate_characteristic_sets(
        positions,
        [characteristic_set],
    )

    assert not unresolved
    assert not warnings
    assert not associated[0].characteristics
    assert associated[1].characteristics[0].value == "630 кВА"
    assert associated[1].characteristics[0].associationMethod == "position_number"
    assert debug["attachedCharacteristicCount"] == 1


def test_conflicting_values_from_different_documents_are_marked() -> None:
    position = TenderPosition(
        product="Блок питания",
        characteristics=[
            ProductCharacteristic(
                name="Напряжение питания",
                value="220 В",
                sourceReference={"fileName": "ТЗ.docx"},
                associationConfidence=0.98,
                associationMethod="same_row",
                associationStatus="confirmed",
            ),
            ProductCharacteristic(
                name="Напряжение питания",
                value="380 В",
                sourceReference={"fileName": "Договор.pdf"},
                associationConfidence=0.97,
                associationMethod="model",
                associationStatus="confirmed",
            ),
        ],
    )

    finalized, warnings, debug = finalize_position_characteristics([position])

    assert len(finalized[0].characteristicConflicts) == 1
    assert {
        item.associationStatus for item in finalized[0].characteristics
    } == {"conflicting"}
    assert warnings
    assert debug["conflictCount"] == 1


def test_finalize_drops_nmc_calculation_fields_but_keeps_gost() -> None:
    position = TenderPosition(
        product="Клапан",
        characteristics=[
            ProductCharacteristic(name="Контрагент №1", value="12.06"),
            ProductCharacteristic(name="Метод сопоставления рыночных цен", value="12.55"),
            ProductCharacteristic(name="Кол-во гарантированный объем", value="100"),
            ProductCharacteristic(name="Стандарт", value="ГОСТ 19034-82"),
        ],
    )

    finalized, _, debug = finalize_position_characteristics([position])

    assert [(item.name, item.value) for item in finalized[0].characteristics] == [
        ("Стандарт", "ГОСТ 19034-82")
    ]
    assert debug["filteredPriceCalculationCharacteristicCount"] == 3


def test_finalize_drops_reference_only_technical_assignment_characteristics() -> None:
    position = TenderPosition(
        product="Трансформатор силовой",
        characteristics=[
            ProductCharacteristic(
                name="Характеристики",
                value="в соответствии с техническим заданием",
            ),
            ProductCharacteristic(
                name="Характеристики",
                value="Техническому заданию",
            ),
            ProductCharacteristic(name="Номинальная мощность", value="630 кВА"),
        ],
    )

    finalized, _, debug = finalize_position_characteristics([position])

    assert [(item.name, item.value) for item in finalized[0].characteristics] == [
        ("Номинальная мощность", "630 кВА")
    ]
    assert debug["filteredReferenceCharacteristicCount"] == 2


def test_category_normalization_covers_distant_assortment_groups() -> None:
    assert normalize_product_category("", "Болт М10") == "fasteners"
    assert normalize_product_category("", "Антифриз красный") == "lubricants_fluids"
    assert normalize_product_category("", "Ноутбук промышленный") == "it_multimedia"
    assert normalize_product_category("", "Каска защитная") == "ppe_workwear"
