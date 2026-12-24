from app.models import (
    DocumentPriceSource,
    ProductCharacteristic,
    ProductMatchItem,
    ProductSourceReference,
    TenderPosition,
    TenderPositionsResponse,
)
from app.services.products import (
    extract_deterministic_positions,
    extract_seldon_positions,
    merge_positions,
    parse_quantity,
)


def test_quantity_parsing() -> None:
    assert parse_quantity("16 шт.") == 16
    assert parse_quantity("2,5") == 2.5
    assert parse_quantity(None) is None


def test_declared_quantity_column_beats_adjacent_unit_price() -> None:
    position = TenderPosition(
        product="Кабель силовой",
        quantity=1,
        unit="шт",
        evidence="Строка 27: C: Кабель силовой | G: шт | H: 6871.41 | J: 1",
        source="excel_table_deterministic",
        sourceCells={"C": "Кабель силовой", "G": "шт", "H": "6871.41", "J": "1"},
        sourceReference=ProductSourceReference(
            fileName="Ценовое предложение.xlsx",
            sheet="Лист1",
            row=27,
            productColumn="C",
            unitColumn="G",
            quantityColumn="J",
            extractionMethod="excel_deterministic",
        ),
    )

    merged, warnings = merge_positions([position], None)

    assert [item.quantity for item in merged] == [1]
    assert not any("Количество позиции исправлено" in warning for warning in warnings)


def test_numeric_decimal_row_is_not_a_product() -> None:
    response = TenderPositionsResponse(
        products=[
            TenderPosition(product="10.0", quantity=1, unit="шт"),
            TenderPosition(product="Кабель", quantity=1, unit="шт"),
        ]
    )

    merged, warnings = merge_positions([], response)

    assert [item.product for item in merged] == ["Кабель"]
    assert any("служебная строка" in warning for warning in warnings)


def test_equivalent_suffix_and_missing_quantity_remain_separate_positions() -> None:
    response = TenderPositionsResponse(
        products=[
            TenderPosition(product="Кабель или аналог", quantity=None, unit="шт"),
            TenderPosition(product="Кабель", quantity=12, unit="шт"),
        ]
    )

    merged, _ = merge_positions([], response)

    assert [item.quantity for item in merged] == [None, 12]


def test_blank_okpd_offer_form_is_dropped_when_aligned_technical_table_exists() -> None:
    quantities = (0.15, 0.14, 100, 325)
    template_rows = [
        TenderPosition(
            product=f"Cable (\u041e\u041a\u041f\u0414 27.32.14.11{index})",
            quantity=quantity,
            unit="km" if index < 2 else "pcs",
            source="llm",
            sourceReference=ProductSourceReference(
                fileName="Documentation.docx",
                table="Offer form",
                row=index + 2,
                sectionRole="other",
            ),
        )
        for index, quantity in enumerate(quantities)
    ]
    technical_rows = [
        TenderPosition(
            product=product,
            quantity=quantity,
            unit="km" if index < 2 else "pcs",
            source="llm",
            sourceReference=ProductSourceReference(
                fileName="Technical specification.docx",
                table="Technical specification",
                row=index + 3,
                sectionRole="technical_specification",
            ),
        )
        for index, (product, quantity) in enumerate(
            zip(
                (
                    "Cable AABl-10 3x120",
                    "Cable AABl-10 3x240",
                    "Cable joint 3STP-10-70/120",
                    "Cable joint 3STP-10-150/240",
                ),
                quantities,
            )
        )
    ]

    merged, warnings = merge_positions(
        [],
        TenderPositionsResponse(products=template_rows + technical_rows),
    )

    assert [position.product for position in merged] == [
        position.product for position in technical_rows
    ]
    assert any("blank offer-form table" in warning for warning in warnings)


def test_blank_okpd_offer_form_is_retained_without_aligned_technical_table() -> None:
    template_rows = [
        TenderPosition(
            product=f"Cable (\u041e\u041a\u041f\u0414 27.32.14.11{index})",
            quantity=quantity,
            unit="pcs",
            source="llm",
            sourceReference=ProductSourceReference(
                fileName="Documentation.docx",
                table="Offer form",
                row=index + 2,
                sectionRole="other",
            ),
        )
        for index, quantity in enumerate((1, 2, 3, 4))
    ]

    merged, warnings = merge_positions([], TenderPositionsResponse(products=template_rows))

    assert [position.product for position in merged] == [
        position.product for position in template_rows
    ]
    assert not any("blank offer-form table" in warning for warning in warnings)


def test_llm_category_without_quantity_is_skipped_when_structured_rows_exist() -> None:
    deterministic = [
        TenderPosition(
            product="Cable APvBShp 4x25",
            productQuery="Cable APvBShp 4x25",
            quantity=559,
            unit="m",
            source="excel_table_deterministic",
        )
    ]
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product="Power cables with aluminum conductors up to 1 kV",
                quantity=None,
                unit="",
            )
        ]
    )

    merged, warnings = merge_positions(deterministic, llm)

    assert [item.product for item in merged] == ["Cable APvBShp 4x25"]
    assert any("without quantity" in warning for warning in warnings)


def test_unreferenced_llm_category_without_unit_is_skipped_when_table_exists() -> None:
    deterministic = [
        TenderPosition(
            product="LED lamp E27 10W",
            quantity=None,
            unit="pcs",
            source="excel_table_deterministic",
        )
    ]
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product="Lighting",
                quantity=80.29,
                unit="",
                source="llm",
            )
        ]
    )

    merged, warnings = merge_positions(deterministic, llm)

    assert [item.product for item in merged] == ["LED lamp E27 10W"]
    assert any("category without a unit" in warning for warning in warnings)


def test_merge_filters_tender_conditions_misread_as_products() -> None:
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(product="Согласно Техническому заданию", quantity=26, unit="шт"),
            TenderPosition(product="не менее 12 месяцев", quantity=26, unit="шт"),
            TenderPosition(product="Аналоги рассматриваются. Допуск габаритов ±5%", quantity=12, unit="шт"),
            TenderPosition(product="Аналоги рассматриваются. Допуск по толщине ±15%", quantity=10, unit="шт"),
            TenderPosition(product="Кабель АПвБШп 4х25 мм2", quantity=559, unit="м"),
        ]
    )

    merged, warnings = merge_positions([], llm)

    assert [item.product for item in merged] == ["Кабель АПвБШп 4х25 мм2"]
    assert len([warning for warning in warnings if "служебная строка" in warning]) == 4


def test_excel_like_position_extraction_preserves_quantity() -> None:
    positions = extract_deterministic_positions(
        "№ п/п Наименование товара Ед. изм. Кол-во 1 Моноблок штука 16 тип моноблок"
    )
    assert len(positions) == 1
    assert positions[0].product == "Моноблок"
    assert positions[0].quantity == 16
    assert positions[0].unit.lower() == "штука"


def test_characteristic_labels_do_not_replace_excel_header_columns() -> None:
    positions = extract_deterministic_positions(
        "\n".join(
            (
                "Лист: Спецификация",
                "Строка 1: A: Наименование товара | B: Ед. изм. | C: Количество",
                "Строка 2: A: Выключатель автоматический | B: шт | C: 10 | "
                "D: Количество полюсов | E: Наименование показателя",
            )
        )
    )

    assert [(item.product, item.quantity, item.unit) for item in positions] == [
        ("Выключатель автоматический", 10.0, "шт")
    ]


def test_word_table_quantity_unit_header_extracts_positions() -> None:
    positions = extract_deterministic_positions(
        "\n".join(
            (
                "Строка 1: A: № | B: Наименование | C: Кол-во/шт. | D: Поставщик №1",
                "Строка 2: A: 1 | B: Выключатель автоматический модульный ВА 47-60М 1п 3А С | C: 1 | D: 157,69",
                "Строка 3: A: 2 | B: Выключатель автоматический модульный ВА 47-60М3п 25А С | C: 1 | D: 547,81",
            )
        )
    )

    assert [(item.product, item.quantity, item.unit) for item in positions] == [
        ("Выключатель автоматический модульный ВА 47-60М 1п 3А С", 1.0, "шт"),
        ("Выключатель автоматический модульный ВА 47-60М3п 25А С", 1.0, "шт"),
    ]


def test_word_rows_with_same_name_remain_separate_positions() -> None:
    positions = extract_deterministic_positions(
        "\n".join(
            (
                "Таблица Word 1",
                "Строка 1: A: № | B: Наименование товара/ Код ОКПД2 | C: Кол-во, шт.",
                "Строка 2: A: 1 | B: Выключатель автоматический ВА 47-60М 1п 3А С или эквивалент Код ОКПД2: 27.12.23.190 | C: 1",
                "Таблица Word 2",
                "Строка 1: A: № | B: Наименование | C: Кол-во/шт. | D: Цена за ед., руб. | E: Сумма, руб.",
                "Строка 2: A: 1 | B: Выключатель автоматический ВА 47-60М 1п 3А С | C: 1 | D: 274,01 | E: 274,01",
            )
        )
    )

    assert len(positions) == 2
    assert positions[0].product == "Выключатель автоматический ВА 47-60М 1п 3А С"
    assert positions[0].quantity == 1
    assert positions[0].unit == "шт"
    assert positions[1].documentUnitPriceRub == 274.01


def test_word_companion_characteristics_are_stored_without_prebuilding_query() -> None:
    positions = extract_deterministic_positions(
        "\n".join(
            (
                "\u0422\u0430\u0431\u043b\u0438\u0446\u0430 Word 1",
                "\u0421\u0442\u0440\u043e\u043a\u0430 1: A: \u2116 \u043f/\u043f | B: \u041d\u0430\u0438\u043c\u0435\u043d\u043e\u0432\u0430\u043d\u0438\u0435 | C: \u0415\u0434. \u0438\u0437\u043c. | D: \u041a\u043e\u043b-\u0432\u043e",
                "\u0421\u0442\u0440\u043e\u043a\u0430 2: A: 1 | B: \u042d\u043b\u0435\u043a\u0442\u0440\u043e\u0434\u044b \u0441\u0432\u0430\u0440\u043e\u0447\u043d\u044b\u0435 \u0442\u0438\u043f 1 | C: \u043a\u0433 | D: 10",
                "\u0422\u0430\u0431\u043b\u0438\u0446\u0430 Word 2",
                "\u0421\u0442\u0440\u043e\u043a\u0430 1: A: \u2116 \u043f/\u043f | B: \u041d\u0430\u0438\u043c\u0435\u043d\u043e\u0432\u0430\u043d\u0438\u0435 | C: \u0422\u0435\u0445\u043d\u0438\u0447\u0435\u0441\u043a\u0438\u0435 \u0445\u0430\u0440\u0430\u043a\u0442\u0435\u0440\u0438\u0441\u0442\u0438\u043a\u0438",
                "\u0421\u0442\u0440\u043e\u043a\u0430 2: A: 1 | B: \u042d\u043b\u0435\u043a\u0442\u0440\u043e\u0434\u044b \u0441\u0432\u0430\u0440\u043e\u0447\u043d\u044b\u0435 \u0442\u0438\u043f 1 | C: \u041c\u0430\u0440\u043a\u0430: \u042d42; \u0434\u0438\u0430\u043c\u0435\u0442\u0440: 3,0 \u043c\u043c; \u043f\u043e\u043a\u0440\u044b\u0442\u0438\u0435: \u0440\u0443\u0442\u0438\u043b\u043e\u0432\u043e\u0435",
            )
        )
    )

    assert len(positions) == 1
    assert "\u041c\u0430\u0440\u043a\u0430: \u042d42" in positions[0].requirements
    assert positions[0].productQuery == (
        "\u042d\u043b\u0435\u043a\u0442\u0440\u043e\u0434\u044b "
        "\u0441\u0432\u0430\u0440\u043e\u0447\u043d\u044b\u0435 \u0442\u0438\u043f 1"
    )
    assert positions[0].characteristics
    assert "\u0422\u0430\u0431\u043b\u0438\u0446\u0430 Word 2" in positions[0].evidence


def test_word_rows_align_from_right_and_split_companion_characteristics() -> None:
    positions = extract_deterministic_positions(
        "\n".join(
            (
                "Таблица Word 1",
                "Строка 1: A: № п/п | B: ОКПД-2 | C: Ограничения | "
                "D: Основание | E: Наименование продукции | "
                "F: Предложение эквивалентного товара | G: Кол-во | H: Ед. изм.",
                "Строка 2: A: 1 | B: 2 | C: 3 | D: 4 | E: 5 | F: 6 | G: 7",
                "Строка 3: A:  | B: 27.33.13.110 | C: х | "
                "D: Вилка промышленная 32А 380В IP44 или эквивалент | "
                "E: допускается | F: 10 | G: шт.",
                "Таблица Word 2",
                "Строка 1: A: № п/п | B: Наименование продукции | "
                "C: Технические характеристики",
                "Строка 2: A: 1 | B: 2 | C: 4",
                "Строка 3: A:  | "
                "B: Вилка промышленная 32А 380В IP44 или эквивалент | "
                "C: Номинальный ток: 32 А; Номинальное напряжение: 380 В; "
                "Степень защиты: IP44",
            )
        )
    )

    assert len(positions) == 1
    assert positions[0].product == "Вилка промышленная 32А 380В IP44"
    assert positions[0].quantity == 10
    assert positions[0].unit == "шт."
    assert [(item.name, item.value) for item in positions[0].characteristics] == [
        ("Номинальный ток", "32 А"),
        ("Номинальное напряжение", "380 В"),
        ("Степень защиты", "IP44"),
    ]


def test_word_companion_blank_name_uses_matching_source_row() -> None:
    positions = extract_deterministic_positions(
        "\n".join(
            (
                "Таблица Word 1",
                "Строка 1: A: Наименование | B: Кол-во | C: Ед. изм.",
                "Строка 2: A: Автомат 50А | B: 1 | C: шт",
                "Строка 3: A: Автомат 63А | B: 1 | C: шт",
                "Таблица Word 2",
                "Строка 1: A: Наименование | B: Технические характеристики",
                "Строка 2: A: Автомат 50А | B: Номинальный ток: 50 А",
                "Строка 3: A:  | B: Номинальный ток: 63 А",
            )
        )
    )

    assert len(positions) == 2
    assert positions[0].characteristics[0].value == "50 А"
    assert positions[1].characteristics[0].value == "63 А"
    assert positions[1].characteristics[0].associationMethod == "same_row"


def test_merge_drops_unreferenced_llm_clothing_size_breakdown() -> None:
    deterministic = [
        TenderPosition(
            product=(
                "\u041a\u043e\u0441\u0442\u044e\u043c \u043c\u0443\u0436\u0441\u043a\u043e\u0439 \u0437\u0438\u043c\u043d\u0438\u0439, "
                "\u0442\u0435\u043c\u043d\u043e-\u0441\u0438\u043d\u0438\u0439"
            ),
            quantity=102,
            sourceReference={
                "fileName": "spec.doc",
                "row": 2,
                "productColumn": "A",
                "extractionMethod": "llm",
            },
        )
    ]
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product=(
                    "\u041a\u043e\u0441\u0442\u044e\u043c\u044b \u0437\u0438\u043c\u043d\u0438\u0435 \u043c\u0443\u0436\u0441\u043a\u0438\u0435 "
                    "\u0440\u0430\u0437\u043c\u0435\u0440 44-62"
                ),
                quantity=95,
            ),
            TenderPosition(
                product=(
                    "\u041a\u043e\u0441\u0442\u044e\u043c\u044b \u0437\u0438\u043c\u043d\u0438\u0435 \u043c\u0443\u0436\u0441\u043a\u0438\u0435 "
                    "\u0440\u0430\u0437\u043c\u0435\u0440 64-70"
                ),
                quantity=7,
            ),
        ]
    )

    merged, warnings = merge_positions(deterministic, llm)

    assert [(position.product, position.quantity) for position in merged] == [
        (deterministic[0].product, 102)
    ]
    assert any("size breakdown" in warning for warning in warnings)


def test_merge_keeps_llm_total_over_source_apparel_size_breakdown() -> None:
    deterministic = [
        TenderPosition(
            product="Work trousers",
            quantity=2,
            unit="pcs",
            source="word_table_deterministic",
            sourceReference={
                "fileName": "clothing-specification.docx",
                "table": "Table 1",
                "row": 3,
                "productColumn": "B",
            },
            characteristics=[ProductCharacteristic(name="Размер", value="48-50")],
        ),
        TenderPosition(
            product="Work trousers",
            quantity=3,
            unit="pcs",
            source="word_table_deterministic",
            sourceReference={
                "fileName": "clothing-specification.docx",
                "table": "Table 1",
                "row": 4,
                "productColumn": "B",
            },
            characteristics=[ProductCharacteristic(name="Размер", value="52-54")],
        ),
    ]
    llm = TenderPositionsResponse(
        products=[TenderPosition(product="Work trousers", quantity=5, unit="pcs")]
    )

    merged, warnings = merge_positions(deterministic, llm)

    assert [(position.product, position.quantity) for position in merged] == [
        ("Work trousers", 5)
    ]
    assert any("source size breakdown" in warning for warning in warnings)
    facts = merged[0].reconciliationFacts
    assert len(facts) == 1
    assert facts[0].type == "size_breakdown_equals_total"
    assert facts[0].detailQuantitySum == 5
    assert facts[0].totalQuantity == 5
    assert [row["size"] for row in facts[0].detailRows] == ["48-50", "52-54"]


def test_merge_keeps_same_file_rows_and_prefers_nmck_copy_across_files() -> None:
    contract_positions = [
        TenderPosition(
            product="\u0421\u0432\u0435\u0442\u0438\u043b\u044c\u043d\u0438\u043a \u043d\u0430\u0441\u0442\u0435\u043d\u043d\u044b\u0439",
            quantity=1,
            unit="\u0448\u0442",
            sourceReference={
                "fileName": "\u041f\u0440\u043e\u0435\u043a\u0442 \u0434\u043e\u0433\u043e\u0432\u043e\u0440\u0430.docx",
                "row": 2,
                "productColumn": "A",
            },
        ),
        TenderPosition(
            product="\u0421\u0432\u0435\u0442\u0438\u043b\u044c\u043d\u0438\u043a \u043d\u0430\u0441\u0442\u0435\u043d\u043d\u044b\u0439",
            quantity=1,
            unit="\u0448\u0442",
            sourceReference={
                "fileName": "\u041f\u0440\u043e\u0435\u043a\u0442 \u0434\u043e\u0433\u043e\u0432\u043e\u0440\u0430.docx",
                "row": 3,
                "productColumn": "A",
            },
        ),
    ]
    nmck_positions = [
        TenderPosition(
            product=position.product,
            quantity=position.quantity,
            unit=position.unit,
            sourceReference={
                    "fileName": "\u041e\u0431\u043e\u0441\u043d\u043e\u0432\u0430\u043d\u0438\u0435 \u041d\u041c\u0426\u0414.xlsx",
                    "row": row,
                    "productColumn": "B",
            },
        )
        for row, position in enumerate(contract_positions, start=2)
    ]

    merged, warnings = merge_positions(contract_positions + nmck_positions, None)

    assert len(merged) == 2
    assert all(
        position.sourceReference is not None
        and "\u041d\u041c\u0426" in position.sourceReference.fileName
        for position in merged
    )
    assert any("partial copies" in warning for warning in warnings)


def test_merge_uses_price_list_and_adds_characteristics_from_technical_section() -> None:
    technical = TenderPosition(
        product="Светильник промышленный",
        quantity=2,
        unit="шт",
        requirements="Мощность: 40 Вт",
        characteristics=[
            ProductCharacteristic(
                name="Мощность",
                value="40 Вт",
                associationConfidence=0.98,
                associationMethod="same_row",
                associationStatus="confirmed",
            )
        ],
        sourceReference={
            "fileName": "Извещение.doc",
            "row": 20,
            "sectionRole": "technical_specification",
        },
    )
    price = TenderPosition(
        product="Светильник промышленный",
        quantity=2,
        unit="шт",
        sourceReference={
            "fileName": "Извещение.doc",
            "row": 80,
            "sectionRole": "price_justification",
        },
    )

    merged, warnings = merge_positions([technical, price], None)

    assert len(merged) == 1
    assert merged[0].sourceReference is not None
    assert merged[0].sourceReference.sectionRole == "technical_specification"
    assert [item.value for item in merged[0].characteristics] == ["40 Вт"]
    assert any("replicated product rows" in warning for warning in warnings)


def test_partial_copies_keep_technical_position_and_price_details() -> None:
    technical = TenderPosition(
        product="Fuse link PN2-100 / 31.5 A copper blades",
        quantity=30,
        unit="pcs",
        characteristics=[ProductCharacteristic(name="Current", value="31.5 A")],
        sourceReference={
            "fileName": "technical.docx",
            "table": "Table 1",
            "row": 16,
            "sectionRole": "technical_specification",
        },
    )
    price = TenderPosition(
        product="Fuse link; PN2-100/31.5A; copper blades",
        quantity=30,
        unit="pcs",
        documentUnitPriceRub=123.45,
        sourceReference={
            "fileName": "nmcd.xlsx",
            "sheet": "Prices",
            "row": 24,
            "sectionRole": "price_justification",
        },
    )
    contract = TenderPosition(
        product=(
            "Fuse link PN2-100/31.5 A copper blades; "
            "(\u0438\u043b\u0438 \u044d\u043a\u0432\u0438\u0432\u0430\u043b\u0435\u043d\u0442); "
            "(*\u0434\u043e\u043f\u0443\u0441\u0442\u0438\u043c\u043e \u0438\u0437\u043c\u0435\u043d\u0435\u043d\u0438\u0435 "
            "\u043d\u0430\u0438\u043c\u0435\u043d\u043e\u0432\u0430\u043d\u0438\u044f \u0442\u043e\u0432\u0430\u0440\u0430)"
        ),
        quantity=30,
        unit="pcs",
        sourceReference={
            "fileName": "contract.docx",
            "table": "Table 1",
            "row": 16,
            "sectionRole": "contract",
        },
    )
    note = TenderPosition(
        product=(
            "\u0412 \u0441\u043e\u043e\u0442\u0432\u0435\u0442\u0441\u0442\u0432\u0438\u0438 \u0441 \u043f\u043e\u0434\u0430\u043d\u043d\u043e\u0439 "
            "\u0437\u0430\u044f\u0432\u043a\u043e\u0439 \u0443\u0447\u0430\u0441\u0442\u043d\u0438\u043a\u0430 \u0438 \u041f\u0440\u0438\u043b\u043e\u0436\u0435\u043d\u0438\u0435\u043c \u21161"
        ),
        quantity=30,
        unit="pcs",
        sourceReference={"fileName": "contract.docx", "table": "Table 4", "row": 16},
    )

    merged, warnings = merge_positions([technical, price, contract, note], None)

    assert len(merged) == 1
    assert merged[0].product == technical.product
    assert merged[0].documentUnitPriceRub == 123.45
    assert [item.value for item in merged[0].characteristics] == ["31.5 A"]
    assert len(merged[0].sourceReferences) == 3
    assert any("partial copies" in warning for warning in warnings)
    assert any("служебная строка" in warning for warning in warnings)


def test_model_variants_with_cyrillic_and_latin_letters_merge_across_documents() -> None:
    technical = TenderPosition(
        product="\u0410\u0432\u0442\u043e\u043c\u0430\u0442\u0438\u0447\u0435\u0441\u043a\u0438\u0439 \u0432\u044b\u043a\u043b\u044e\u0447\u0430\u0442\u0435\u043b\u044c BA57-35-340010-100A-500",
        quantity=23,
        unit="\u0448\u0442",
        characteristics=[ProductCharacteristic(name="Execution", value="UHL3")],
        sourceReference={
            "fileName": "technical.pdf",
            "table": "Items",
            "row": 2,
            "sectionRole": "technical_specification",
        },
    )
    price = TenderPosition(
        product="\u0412\u042b\u041a\u041b\u042e\u0427\u0410\u0422\u0415\u041b\u042c \u0410\u0412\u0422\u041e\u041c\u0410\u0422\u0418\u0427\u0415\u0421\u041a\u0418\u0419 \u0412\u041057-35-340010-100\u0410-500",
        quantity=23,
        unit="\u0448\u0442",
        documentUnitPriceRub=10_500,
        sourceReference={
            "fileName": "nmcd.xlsx",
            "sheet": "Prices",
            "row": 8,
            "sectionRole": "price_justification",
        },
    )

    merged, warnings = merge_positions([technical, price], None)

    assert len(merged) == 1
    assert merged[0].product == technical.product
    assert merged[0].documentUnitPriceRub == 10_500
    assert [item.value for item in merged[0].characteristics] == ["UHL3"]


def test_repeated_names_are_paired_between_price_and_technical_sections() -> None:
    price_positions = [
        TenderPosition(
            product="Лампа настенная",
            quantity=1,
            unit="шт",
            sourceReference={
                "fileName": "Извещение.doc",
                "row": row,
                "sectionRole": "price_justification",
            },
        )
        for row in (80, 81)
    ]
    technical_positions = [
        TenderPosition(
            product="Лампа настенная",
            quantity=1,
            unit="шт",
            characteristics=[
                ProductCharacteristic(
                    name="Мощность",
                    value=value,
                    associationMethod="same_row",
                )
            ],
            sourceReference={
                "fileName": "Извещение.doc",
                "row": row,
                "sectionRole": "technical_specification",
            },
        )
        for row, value in ((20, "20 Вт"), (21, "40 Вт"))
    ]

    merged, _ = merge_positions(technical_positions + price_positions, None)

    assert len(merged) == 2
    assert [[item.value for item in position.characteristics] for position in merged] == [
        ["20 Вт"],
        ["40 Вт"],
    ]


def test_technical_table_overrides_mirrored_offer_and_nmcd_copies() -> None:
    names = [
        "Transformer TTK-150/5",
        "Transformer TTK-200/5",
        "Transformer TTK-250/5",
        "Transformer TTK-300/5",
    ]
    technical_quantities = [12, 54, 21, 12]
    technical = [
        TenderPosition(
            product=name,
            quantity=quantity,
            unit="pcs",
            sourceReference=ProductSourceReference(
                fileName="Appendix to technical specification.xlsx",
                sheet="Items",
                row=index + 7,
                sectionRole="technical_specification",
                quantityColumn="F",
                quantityHeader="Quantity",
                extractionMethod="excel_deterministic",
            ),
        )
        for index, (name, quantity) in enumerate(zip(names, technical_quantities))
    ]
    offer_form = [
        TenderPosition(
            product=name,
            quantity=1,
            unit="pcs",
            sourceReference=ProductSourceReference(
                fileName="\u0424\u043e\u0440\u043c\u0430 2.1 \u043a \u0426\u0435\u043d\u043e\u0432\u043e\u043c\u0443 \u043f\u0440\u0435\u0434\u043b\u043e\u0436\u0435\u043d\u0438\u044e.xlsx",
                sheet="Items",
                row=index + 8,
                sectionRole="other",
                quantityColumn="D",
                quantityHeader="Quantity",
                extractionMethod="excel_deterministic",
            ),
        )
        for index, name in enumerate(names)
    ]
    nmcd = [
        TenderPosition(
            product=name,
            quantity=price,
            unit="pcs",
            sourceCells={"C": "1", "E": str(price)},
            sourceReference=ProductSourceReference(
                fileName="NMC justification.xlsx",
                sheet="Items",
                row=index + 12,
                sectionRole="price_justification",
                quantityColumn="E",
                quantityHeader="KP1",
                extractionMethod="excel_deterministic",
            ),
        )
        for index, (name, price) in enumerate(zip(names, (1852, 1649, 1550, 1546)))
    ]

    merged, warnings = merge_positions(technical + offer_form + nmcd, None)

    assert [position.product for position in merged] == names
    assert [position.quantity for position in merged] == technical_quantities
    assert any("mirrored offer-form/NMC" in warning for warning in warnings)


def test_aligned_sections_merge_a_small_number_of_different_product_labels() -> None:
    price_names = [
        "Лампа A",
        "Лампа B",
        "Светильник ЭРА 80 Вт",
        "Лампа D",
        "Лампа E",
    ]
    technical_names = [
        "Лампа A",
        "Лампа B",
        "Светильник LEDCRAFT 100 Вт",
        "Лампа D",
        "Лампа E",
    ]
    price_positions = [
        TenderPosition(
            product=name,
            quantity=index,
            unit="шт",
            sourceReference={
                "fileName": "Извещение.doc",
                "row": index + 70,
                "sectionRole": "price_justification",
            },
        )
        for index, name in enumerate(price_names, start=1)
    ]
    technical_positions = [
        TenderPosition(
            product=name,
            quantity=index,
            unit="шт",
            characteristics=[
                ProductCharacteristic(
                    name="Мощность",
                    value=f"{index * 10} Вт",
                    associationMethod="same_row",
                )
            ],
            sourceReference={
                "fileName": "Извещение.doc",
                "row": index + 10,
                "sectionRole": "technical_specification",
            },
        )
        for index, name in enumerate(technical_names, start=1)
    ]

    merged, warnings = merge_positions(technical_positions + price_positions, None)

    assert [position.product for position in merged] == technical_names
    assert [
        position.characteristics[0].value for position in merged
    ] == ["10 Вт", "20 Вт", "30 Вт", "40 Вт", "50 Вт"]
    assert any("aligned position order" in warning for warning in warnings)


def test_identical_tables_in_one_document_are_collapsed_without_losing_rows() -> None:
    source_rows = [
        ("Lamp", "20 W"),
        ("Lamp", "40 W"),
        ("Pump", "1.5 kW"),
        ("Sensor", "24 V"),
    ]
    positions = [
        TenderPosition(
            product=product,
            quantity=1,
            unit="pcs",
            characteristics=[
                ProductCharacteristic(name="Value", value=value, associationMethod="same_row")
            ],
            sourceReference={
                "fileName": "specification.docx",
                "table": table,
                "row": row,
                "sectionRole": "other",
            },
        )
        for table in ("Table A", "Table B")
        for row, (product, value) in enumerate(source_rows, start=2)
    ]

    merged, warnings = merge_positions(positions, None)

    assert [position.product for position in merged] == [
        "Lamp",
        "Lamp",
        "Pump",
        "Sensor",
    ]
    assert [
        position.characteristics[0].value for position in merged
    ] == ["20 W", "40 W", "1.5 kW", "24 V"]
    assert any("replicated table" in warning for warning in warnings)


def test_replicated_tables_allow_unit_alias_and_shortened_product_name() -> None:
    detailed_rows = [
        ("Power distribution block", 4),
        ("Monitor bracket", 2),
        ("USB charging station", 2),
        ("USB charging cable", 20),
    ]
    short_rows = [
        ("Power distribution", 4),
        ("Monitor bracket", 2),
        ("USB charging station", 2),
        ("USB charging cable", 20),
    ]
    positions = [
        TenderPosition(
            product=product,
            quantity=quantity,
            unit="\u0448\u0442.",
            characteristics=[
                ProductCharacteristic(name="Requirement", value="present")
            ],
            sourceReference={
                "fileName": "specification.docx",
                "table": "Table 1",
                "row": index,
                "sectionRole": "technical_specification",
            },
        )
        for index, (product, quantity) in enumerate(detailed_rows, start=2)
    ] + [
        TenderPosition(
            product=product,
            quantity=quantity,
            unit="\u0448\u0442\u0443\u043a\u0430",
            sourceReference={
                "fileName": "specification.docx",
                "table": "Table 2",
                "row": index,
                "sectionRole": "other",
            },
        )
        for index, (product, quantity) in enumerate(short_rows, start=2)
    ]

    merged, warnings = merge_positions(positions, None)

    assert [position.product for position in merged] == [row[0] for row in detailed_rows]
    assert all(position.characteristics for position in merged)
    assert any("replicated table" in warning for warning in warnings)


def test_aligned_table_copies_across_documents_merge_into_one_canonical_position() -> None:
    price_rows = [
        ("Transformer TMGF-1000/10-11", 2, 123_000),
        ("Transformer TMG-250/10-11", 1, 55_000),
    ]
    technical_rows = [
        ("Power transformer TMGF 1000 kVA UHL1", 2, "sealed"),
        ("Power transformer TMG 250 kVA UHL1", 1, "oil"),
    ]
    positions = [
        TenderPosition(
            product=name,
            quantity=quantity,
            unit="pcs",
            documentUnitPriceRub=price,
            documentPriceSource={"fileName": "nmcd.xlsx", "sheet": "Prices", "row": index},
            sourceReference={
                "fileName": "nmcd.xlsx",
                "sheet": "Prices",
                "row": index,
                "sectionRole": "price_justification",
            },
        )
        for index, (name, quantity, price) in enumerate(price_rows, start=2)
    ] + [
        TenderPosition(
            product=name,
            quantity=quantity,
            unit="pcs",
            characteristics=[ProductCharacteristic(name="Execution", value=execution)],
            sourceReference={
                "fileName": "technical.docx",
                "table": "Table 1",
                "row": index,
                "sectionRole": "technical_specification",
            },
        )
        for index, (name, quantity, execution) in enumerate(technical_rows, start=2)
    ]

    merged, warnings = merge_positions(positions, None)

    assert len(merged) == 2
    assert [position.product for position in merged] == [row[0] for row in technical_rows]
    assert [position.documentUnitPriceRub for position in merged] == [123_000, 55_000]
    assert [position.characteristics[0].value for position in merged] == ["sealed", "oil"]
    assert all(len(position.sourceReferences) == 2 for position in merged)
    assert any("replicated table copies" in warning for warning in warnings)


def test_branch_allocations_are_collapsed_into_a_technical_master() -> None:
    technical = TenderPosition(
        product="Pump X100",
        quantity=10,
        unit="pcs",
        sourceReference={
            "fileName": "technical-specification.docx",
            "table": "Items",
            "row": 2,
            "sectionRole": "technical_specification",
        },
    )
    allocations = [
        TenderPosition(
            product="Pump X100",
            quantity=quantity,
            unit="pcs",
            sourceReference={
                "fileName": "nmcd.xlsx",
                "sheet": "Allocation by branch",
                "row": row,
                "sectionRole": "price_justification",
            },
            sourceCells={"Product": "Pump X100", "Address": address},
        )
        for row, quantity, address in ((2, 4, "Branch A"), (3, 6, "Branch B"))
    ]
    unrelated_price_row = TenderPosition(
        product="Valve V10",
        quantity=1,
        unit="pcs",
        sourceReference={
            "fileName": "nmcd.xlsx",
            "sheet": "Allocation by branch",
            "row": 4,
            "sectionRole": "price_justification",
        },
    )

    merged, warnings = merge_positions(
        [technical, *allocations, unrelated_price_row],
        None,
    )

    assert [(item.product, item.quantity) for item in merged] == [
        ("Pump X100", 10),
        ("Valve V10", 1),
    ]
    assert merged[0].sourceReference is not None
    assert merged[0].sourceReference.sectionRole == "technical_specification"
    assert {reference.row for reference in merged[0].sourceReferences} == {2, 3}
    assert merged[0].reconciliationFacts[0].type == "allocation_breakdown_equals_total"
    assert merged[0].reconciliationFacts[0].detailQuantitySum == 10
    assert any("branch/address allocation" in warning for warning in warnings)


def test_branch_allocation_quantity_conflict_keeps_technical_total_for_review() -> None:
    technical = TenderPosition(
        product="Pump X100",
        quantity=10,
        unit="pcs",
        sourceReference={
            "fileName": "technical-specification.docx",
            "table": "Items",
            "row": 2,
            "sectionRole": "technical_specification",
        },
    )
    allocations = [
        TenderPosition(
            product="Pump X100",
            quantity=quantity,
            unit="pcs",
            sourceReference={
                "fileName": "nmcd.xlsx",
                "sheet": "Allocation by branch",
                "row": row,
                "sectionRole": "price_justification",
            },
        )
        for row, quantity in ((2, 4), (3, 5))
    ]

    merged, _ = merge_positions([technical, *allocations], None)

    assert len(merged) == 1
    assert merged[0].quantity == 10
    fact = merged[0].reconciliationFacts[0]
    assert fact.type == "allocation_breakdown_conflicts_with_total"
    assert fact.totalQuantity == 10
    assert fact.detailQuantitySum == 9


def test_repeated_price_rows_without_a_technical_master_are_not_collapsed() -> None:
    price_rows = [
        TenderPosition(
            product="Pump X100",
            quantity=quantity,
            unit="pcs",
            sourceReference={
                "fileName": "nmcd.xlsx",
                "sheet": "Allocation by branch",
                "row": row,
                "sectionRole": "price_justification",
            },
        )
        for row, quantity in ((2, 4), (3, 6))
    ]

    merged, _ = merge_positions(price_rows, None)

    assert [(item.product, item.quantity) for item in merged] == [
        ("Pump X100", 4),
        ("Pump X100", 6),
    ]


def test_technical_table_subset_keeps_all_nmcd_rows_canonical() -> None:
    nmcd_positions = [
        TenderPosition(
            product=f"Catalog item {index:03d}",
            quantity=1,
            unit="pcs",
            requirements="NMC requirement",
            evidence="NMC evidence",
            sourceReference={
                "fileName": "nmcd.xlsx",
                "sheet": "NMC",
                "row": index + 1,
                "sectionRole": "price_justification",
            },
        )
        for index in range(1, 96)
    ]
    technical_indexes = (3, 48, 95)
    technical_positions = [
        TenderPosition(
            product=f"Catalog item {index:03d}",
            quantity=1,
            unit="pcs",
            requirements="Technical requirement that must not replace NMC",
            evidence="Technical evidence that must not replace NMC",
            characteristics=[
                ProductCharacteristic(name="Power", value=f"{index} W")
            ],
            sourceReference={
                "fileName": "technical-specification.docx",
                "table": "Technical requirements",
                "row": index + 10,
                "sectionRole": "technical_specification",
            },
        )
        for index in technical_indexes
    ]

    merged, warnings = merge_positions(nmcd_positions + technical_positions, None)

    assert len(merged) == 95
    assert [position.product for position in merged] == [
        f"Catalog item {index:03d}" for index in range(1, 96)
    ]
    for index in technical_indexes:
        position = merged[index - 1]
        assert position.sourceReference is not None
        assert position.sourceReference.fileName == "nmcd.xlsx"
        assert [item.value for item in position.characteristics] == [f"{index} W"]
        assert position.requirements == "NMC requirement"
        assert position.evidence == "NMC evidence"
        assert {reference.fileName for reference in position.sourceReferences} == {
            "nmcd.xlsx",
            "technical-specification.docx",
        }
    assert any("subset of the NMC table" in warning for warning in warnings)


def test_repeated_names_in_one_table_remain_separate_positions() -> None:
    positions = [
        TenderPosition(
            product="Lamp",
            quantity=1,
            unit="pcs",
            characteristics=[ProductCharacteristic(name="Power", value=value)],
            sourceReference={
                "fileName": "technical.docx",
                "table": "Table 1",
                "row": row,
                "sectionRole": "technical_specification",
            },
        )
        for row, value in ((2, "20 W"), (3, "40 W"))
    ]

    merged, _ = merge_positions(positions, None)

    assert len(merged) == 2
    assert [position.characteristics[0].value for position in merged] == ["20 W", "40 W"]


def test_short_replicated_power_transformer_tables_are_merged_by_series_and_capacity() -> None:
    positions = [
        TenderPosition(
            product="Трансформатор ТМГФ-1000/10-11 УХЛ1 D/Yн-11",
            quantity=1,
            unit="шт",
            sourceReference={
                "fileName": "price.xls",
                "sheet": "Лист3",
                "row": 10,
                "sectionRole": "price_justification",
            },
        ),
        TenderPosition(
            product="Трансформатор ТМГ-250/10-11 УХЛ1 Y/Yн-0",
            quantity=1,
            unit="шт",
            sourceReference={
                "fileName": "price.xls",
                "sheet": "Лист3",
                "row": 11,
                "sectionRole": "price_justification",
            },
        ),
        TenderPosition(
            product="Трансформатор ТМГФ 1000 кВА",
            quantity=1,
            unit="шт",
            characteristics=[ProductCharacteristic(name="Исполнение", value="герметичный")],
            sourceReference={
                "fileName": "technical.docx",
                "table": "Таблица Word 1",
                "row": 3,
                "sectionRole": "technical_specification",
            },
        ),
        TenderPosition(
            product="Силовой трансформатор ТМГ 250 кВА",
            quantity=1,
            unit="шт",
            sourceReference={
                "fileName": "technical.docx",
                "table": "Таблица Word 1",
                "row": 36,
                "sectionRole": "technical_specification",
            },
        ),
        TenderPosition(
            product="Силовой трансформатор ТМГ 250 кВА",
            quantity=1,
            unit="шт",
            sourceReference={
                "fileName": "contract.docx",
                "table": "Таблица Word 4",
                "row": 2,
                "sectionRole": "contract",
            },
        ),
    ]

    merged, warnings = merge_positions(positions, None)

    assert len(merged) == 2
    assert {position.product for position in merged} == {
        positions[2].product,
        positions[3].product,
    }
    assert any("replicated table" in warning for warning in warnings)


def test_variants_from_same_source_row_are_merged_when_product_stems_match() -> None:
    positions = [
        TenderPosition(
            product="Однофазный многотарифный счетчик электрической энергии прямого включения",
            quantity=445,
            unit="шт",
            sourceReference={"fileName": "spec.docx", "row": 2},
        ),
        TenderPosition(
            product="Однофазный многотарифный счетчик учета электроэнергии прямого включения CE207",
            quantity=445,
            unit="шт",
            characteristics=[ProductCharacteristic(name="Ток", value="80 А")],
            sourceReference={"fileName": "spec.docx", "table": "Таблица Word 1", "row": 2},
        ),
    ]

    merged, warnings = merge_positions(positions, None)

    assert len(merged) == 1
    assert merged[0].product.endswith("CE207")
    assert merged[0].characteristics[0].value == "80 А"
    assert any("same source row" in warning for warning in warnings)


def test_generic_short_table_copy_is_merged_into_detailed_table() -> None:
    positions = [
        TenderPosition(
            product="Коммутатор",
            quantity=1,
            unit="шт",
            sourceReference={"fileName": "technical.pdf", "row": 1},
        ),
        TenderPosition(
            product="Коммутатор",
            quantity=1,
            unit="шт",
            sourceReference={"fileName": "technical.pdf", "row": 2},
        ),
        TenderPosition(
            product="Коммутатор агрегации 10G MES5310-48",
            quantity=1,
            unit="шт",
            sourceReference={"fileName": "prices.xlsx", "sheet": "НМЦД", "row": 8},
        ),
        TenderPosition(
            product="Коммутатор доступа PoE MES2300-48P",
            quantity=1,
            unit="шт",
            sourceReference={"fileName": "prices.xlsx", "sheet": "НМЦД", "row": 14},
        ),
    ]

    merged, warnings = merge_positions(positions, None)

    assert [position.product for position in merged] == [
        "Коммутатор агрегации 10G MES5310-48",
        "Коммутатор доступа PoE MES2300-48P",
    ]
    assert any("generic product-table copy" in warning for warning in warnings)


def test_repeated_merged_word_row_is_not_extracted_as_a_product() -> None:
    text = "\n".join(
        (
            "4. ТЕХНИЧЕСКОЕ ЗАДАНИЕ",
            "Таблица Word 1",
            "Строка 1: A: Наименование товара | B: Ед. изм. | C: Количество",
            "Строка 2: A: ИС-618 | B: ИС-618 | C: ИС-618",
            "Строка 3: A: Лампа светодиодная | B: шт | C: 80",
        )
    )

    positions = extract_deterministic_positions(text)

    assert [(item.product, item.quantity) for item in positions] == [
        ("Лампа светодиодная", 80)
    ]


def test_country_of_origin_column_does_not_replace_product_column() -> None:
    text = "\n".join(
        (
            "4. ТЕХНИЧЕСКОЕ ЗАДАНИЕ",
            "Таблица Word 1",
            (
                "Строка 1: A: № п/п | B: Наименование товара | "
                "C: Технические и качественные характеристики товара | "
                "D: Ед. изм. | E: Кол-во | F: Код ОКПД2 | "
                "G: Наименование страны происхождения товара"
            ),
            (
                "Строка 2: A: 1 | B: Генератор дыма | "
                "C: Вид: генератор тумана; Мощность: не менее 550 Вт | "
                "D: шт. | E: 2 | F: 27.11.32.120 | G: "
            ),
            (
                "Строка 3: A: 2 | B: Жидкость для генератора дыма | "
                "C: Объем: не менее 1 л; Время использования: не менее 35 ч | "
                "D: л | E: 10 | F: 20.59.59.900 | G: "
            ),
        )
    )

    positions = extract_deterministic_positions(text)

    assert [position.product for position in positions] == [
        "Генератор дыма",
        "Жидкость для генератора дыма",
    ]
    assert [position.quantity for position in positions] == [2, 10]
    assert all(position.sourceReference is not None for position in positions)
    assert all(position.characteristics for position in positions)
    assert "550 Вт" in positions[0].requirements
    assert "не менее 1 л" in positions[1].requirements


def test_equal_product_names_receive_characteristics_from_their_own_rows() -> None:
    text = "\n".join(
        (
            "4. ТЕХНИЧЕСКОЕ ЗАДАНИЕ",
            "Таблица Word 1",
            (
                "Строка 1: A: № п/п | B: Наименование товара | "
                "C: Технические характеристики товара | D: Ед. изм. | "
                "E: Кол-во | F: Наименование страны происхождения товара"
            ),
            (
                "Строка 2: A: 1 | B: Прожектор | "
                "C: Мощность: не менее 500 Вт | D: шт. | E: 8 | F: "
            ),
            (
                "Строка 3: A: 2 | B: Прожектор | "
                "C: Мощность: не менее 760 Вт | D: шт. | E: 7 | F: "
            ),
        )
    )

    positions = extract_deterministic_positions(text)

    assert [position.product for position in positions] == ["Прожектор", "Прожектор"]
    assert [position.quantity for position in positions] == [8, 7]
    assert "500 Вт" in positions[0].requirements
    assert "760 Вт" in positions[1].requirements
    assert "760 Вт" not in positions[0].requirements
    assert "500 Вт" not in positions[1].requirements


def test_repeated_parameter_rows_are_one_numbered_purchase_position() -> None:
    text = "\n".join(
        (
            "Таблица Word 1",
            (
                "Строка 1: A: № п/п | B: Наименование товара | "
                "C: Ед. изм. | D: Кол-во | Требуемый параметр | F: Значение"
            ),
            "Строка 2: A: 1 | B: Прожектор | C: шт. | D: 4 | E: Мощность | F: 100-240 Вт",
            "Строка 3: A: 1 | B: Прожектор | C: шт. | D: 4 | E: CRI | F: не менее 98",
            "Строка 4: A: 2 | B: Стойка | C: шт. | D: 2 | E: Высота | F: 2 м",
        )
    )

    positions = extract_deterministic_positions(text)

    assert [(item.product, item.quantity) for item in positions] == [
        ("Прожектор", 4),
        ("Стойка", 2),
    ]


def test_delivery_schedule_rows_are_not_purchase_positions() -> None:
    text = "\n".join(
        (
            "Таблица Word 1",
            "Строка 1: A: Наименование | B: Диаметр, мм | C: Коли- чество, кг | D: Технические характеристики",
            "Строка 2: A: УОНИ-13/55 | B: 5 | C: 2904 | D: ГОСТ 9466-75",
            "Строка 3: A: ОЗН-400М | B: 4 | C: 2040 | D: ГОСТ 10051-75",
            "График поставки (планируемый): ежемесячный объем поставки",
            "Таблица Word 2",
            "Строка 1: A: Наименование поставляемого товара | B: Срок поставки | C: Количество, кг",
            "Строка 2: A: УОНИ-13/55 x5 мм | B: Ноябрь 2026 | C: 242",
            "Строка 3: A: УОНИ-13/55 x5 мм | B: Декабрь 2026 | C: 242",
            "Строка 4: A: ОЗН-400М x4 мм | B: Ноябрь 2026 | C: 170",
        )
    )

    positions = extract_deterministic_positions(text)

    assert [(item.product, item.quantity) for item in positions] == [
        ("УОНИ-13/55", 2904),
        ("ОЗН-400М", 2040),
    ]


def test_deterministic_word_row_wins_over_llm_characteristic_as_product() -> None:
    reference = {
        "fileName": "Извещение.doc",
        "table": "Таблица Word 4",
        "row": 4,
        "sectionRole": "technical_specification",
    }
    deterministic = [
        TenderPosition(
            candidateId="table:Извещение.doc:Таблица Word 4:4:B",
            product="Генератор дыма",
            productQuery="Генератор дыма; Мощность 550 Вт",
            quantity=2,
            unit="шт.",
            requirements="Мощность: не менее 550 Вт",
            characteristics=[
                ProductCharacteristic(
                    name="Мощность",
                    value="не менее 550 Вт",
                    associationMethod="same_row",
                )
            ],
            source="excel_table_deterministic",
            sourceReference=reference,
        )
    ]
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product="Вид: генератор тумана; Мощность: не менее 550 Вт",
                quantity=2,
                unit="шт.",
                source="llm",
                sourceReference=reference,
            )
        ]
    )

    merged, _ = merge_positions(deterministic, llm)

    assert len(merged) == 1
    assert merged[0].product == "Генератор дыма"
    assert merged[0].quantity == 2
    assert [item.value for item in merged[0].characteristics] == [
        "не менее 550 Вт"
    ]


def test_aligned_llm_copy_without_references_does_not_double_table_rows() -> None:
    deterministic = [
        TenderPosition(
            product=name,
            quantity=index,
            unit="шт",
            source="excel_table_deterministic",
            sourceReference={
                "fileName": "Извещение.doc",
                "table": "Таблица Word 4",
                "row": index + 1,
            },
        )
        for index, name in enumerate(
            (
                "Прожектор",
                "Генератор дыма",
                "Жидкость для генератора дыма",
                "Струбцина",
                "Кабель",
            ),
            start=1,
        )
    ]
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product=(
                    "Мощность: 550 Вт"
                    if index == 3
                    else source_position.product
                ),
                quantity=source_position.quantity,
                unit=source_position.unit,
                source="llm",
            )
            for index, source_position in enumerate(deterministic, start=1)
        ]
    )

    merged, warnings = merge_positions(deterministic, llm)

    assert len(merged) == 5
    assert [position.product for position in merged] == [
        position.product for position in deterministic
    ]
    assert any("aligned LLM copy" in warning for warning in warnings)


def test_unreferenced_llm_table_copy_after_extra_candidates_is_dropped() -> None:
    deterministic = [
        TenderPosition(
            product=name,
            quantity=1,
            unit="pcs",
            source="excel_table_deterministic",
            sourceReference=ProductSourceReference(
                fileName="Price offer.xlsx",
                sheet="Sheet1",
                row=index + 10,
            ),
        )
        for index, name in enumerate(("STP-25/10/0.4", "MTP-40/10/0.4", "KTPK-63/10/0.4", "KTPK-100/10"))
    ]
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product="\u041a\u0422\u041f, \u0421\u0422\u041f, \u041c\u0422\u041f \u0431\u0435\u0437 \u0441\u0438\u043b\u043e\u0432\u044b\u0445 \u0442\u0440\u0430\u043d\u0441\u0444\u043e\u0440\u043c\u0430\u0442\u043e\u0440\u043e\u0432",
                quantity=1,
                unit="pcs",
                source="llm",
            ),
            TenderPosition(
                product="Kiosk transformer substation",
                quantity=1,
                unit="pcs",
                source="llm",
                sourceReference=ProductSourceReference(
                    fileName="\u041e\u041b \u2116 4 \u041a\u0422\u041f-63.xls",
                    row=4,
                ),
            ),
            *[
                TenderPosition(
                    product=position.product,
                    quantity=position.quantity,
                    unit=position.unit,
                    source="llm",
                )
                for position in deterministic
            ],
        ]
    )

    merged, warnings = merge_positions(deterministic, llm)

    assert [position.product for position in merged] == [
        position.product for position in deterministic
    ]
    assert any("unreferenced LLM copy" in warning for warning in warnings)


def test_tender_subject_and_llm_survey_title_are_not_products() -> None:
    response = TenderPositionsResponse(
        products=[
            TenderPosition(
                product="\u041a\u0422\u041f, \u0421\u0422\u041f, \u041c\u0422\u041f \u0431\u0435\u0437 \u0441\u0438\u043b\u043e\u0432\u044b\u0445 \u0442\u0440\u0430\u043d\u0441\u0444\u043e\u0440\u043c\u0430\u0442\u043e\u0440\u043e\u0432",
                quantity=1,
                unit="pcs",
                source="llm",
            ),
            TenderPosition(
                product="Kiosk transformer substation",
                quantity=1,
                unit="pcs",
                source="llm",
                sourceReference=ProductSourceReference(
                    fileName="\u041e\u041b \u2116 4 \u041a\u0422\u041f-63.xls",
                    row=4,
                ),
            ),
            TenderPosition(product="KTPK-63/10/0.4", quantity=1, unit="pcs"),
        ]
    )

    merged, _ = merge_positions([], response)

    assert [position.product for position in merged] == ["KTPK-63/10/0.4"]


def test_invalid_structured_table_falls_back_to_text_extraction() -> None:
    text = chr(10).join(
        (
            "Лист: Спецификация",
            "Строка 1: A: Наименование товара | B: Ед. изм. | C: Количество",
            "Строка 2: A: Кабель силовой | B: м | C: 25",
        )
    )
    invalid_tables = [
        {
            "sheet": "Повреждённый лист",
            "rows": [{"row": 0, "cells": "not-an-object"}],
        }
    ]

    positions = extract_deterministic_positions(
        text,
        invalid_tables,  # type: ignore[arg-type]
    )

    assert [(item.product, item.quantity, item.unit) for item in positions] == [
        ("Кабель силовой", 25.0, "м")
    ]


def test_malformed_llm_source_cells_are_normalized_without_failure() -> None:
    position = TenderPosition.model_validate(
        {
            "product": "Кабель силовой",
            "sourceCells": ["B: Кабель", "C: м", "D: 25"],
        }
    )

    assert position.sourceCells == {}


def test_merge_preserves_deterministic_document_price_on_llm_position() -> None:
    deterministic = [
        TenderPosition(
            product="Кабель",
            productQuery="Кабель",
            quantity=5,
            unit="шт",
            documentUnitPriceRub=100,
            documentLineTotalRub=500,
            documentCurrency="RUB",
            documentPriceSource=DocumentPriceSource(
                fileName="spec.xlsx",
                sheet="Лист1",
                row=2,
                unitPriceColumn="E",
                lineTotalColumn="F",
                extractionMethod="excel_deterministic",
            ),
        )
    ]
    llm = TenderPositionsResponse(
        products=[TenderPosition(product="Кабель", productQuery="Кабель", quantity=5, unit="шт")]
    )

    merged, warnings = merge_positions(deterministic, llm)

    assert not warnings
    assert len(merged) == 2
    priced = next(item for item in merged if item.documentPriceSource is not None)
    assert priced.documentUnitPriceRub == 100
    assert priced.documentLineTotalRub == 500
    assert priced.documentPriceSource.extractionMethod == "excel_deterministic"


def test_seldon_structured_quantity_has_priority_over_excel_and_llm() -> None:
    seldon = extract_seldon_positions(
        {
            "lotsList": [
                {
                    "productsList": [
                        {
                            "name": "Люк чугунный круглый",
                            "quantity": "200",
                            "okei": {"name": "шт"},
                        }
                    ]
                }
            ]
        }
    )
    excel = [
        TenderPosition(
            product="Люк чугунный круглый",
            productQuery="Люк чугунный круглый",
            quantity=70,
            unit="комплект",
            source="excel_table_deterministic",
        )
    ]
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product="Люк чугунный круглый",
                productQuery="Люк чугунный круглый",
                quantity=1,
                unit="ед",
            )
        ]
    )

    merged, _ = merge_positions(excel, llm, seldon)

    assert [item.quantity for item in merged] == [1, 200, 70]

def test_llm_source_reference_null_strings_are_normalized() -> None:
    position = TenderPosition.model_validate(
        {
            "product": "Cable",
            "sourceReference": {
                "fileName": None,
                "sheet": None,
                "row": 1,
                "productColumn": None,
                "quantityColumn": None,
                "unitColumn": None,
                "productHeader": None,
                "quantityHeader": None,
                "unitHeader": None,
                "extractionMethod": "llm",
            },
        }
    )

    assert position.sourceReference is not None
    assert position.sourceReference.sheet == ""
    assert position.sourceReference.productColumn == ""

def test_empty_llm_document_price_source_is_normalized_to_null() -> None:
    position = TenderPosition.model_validate(
        {
            "product": "Таль электрическая",
            "documentPriceSource": {
                "row": None,
                "sheet": "",
                "fileName": "",
                "lineTotalColumn": "",
                "unitPriceColumn": "",
                "extractionMethod": "llm",
            },
        }
    )

    assert position.documentPriceSource is None


def test_excel_extraction_method_alias_is_normalized() -> None:
    position = TenderPosition.model_validate(
        {
            "product": "?????????????",
            "documentPriceSource": {
                "fileName": "????????????.xlsx",
                "sheet": "????1",
                "row": 37,
                "extractionMethod": "excel",
            },
        }
    )

    assert position.documentPriceSource is not None
    assert position.documentPriceSource.extractionMethod == "excel_deterministic"


def test_product_match_item_discards_non_numeric_diagnostic_price() -> None:
    item = ProductMatchItem.model_validate(
        {
            "positionIndex": 37,
            "product": "Кабель силовой",
            "productQuery": "Кабель силовой",
            "documentLineTotalRub": "Кабель силовой ВВГнг(A) 1х95/25 - 10",
            "match": {},
        }
    )

    assert item.documentLineTotalRub is None


def test_merge_filters_row_numbers_classifier_codes_and_service_phrases() -> None:
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(product="1"),
            TenderPosition(product="28.14.11.121"),
            TenderPosition(product="Национальный режим не предоставляется – ограничение"),
            TenderPosition(product="Клапан регулирующий", quantity=2, unit="шт"),
        ]
    )

    merged, warnings = merge_positions([], llm)

    assert [item.product for item in merged] == ["Клапан регулирующий"]
    assert len([item for item in warnings if "служебная строка" in item]) == 3


def test_merge_filters_auxiliary_ol_codes_and_example_rows() -> None:
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(product="ОЛ-5"),
            TenderPosition(product="OL-7"),
            TenderPosition(product="Пример"),
            TenderPosition(product="Клапан регулирующий", quantity=1, unit="шт"),
        ]
    )

    merged, warnings = merge_positions([], llm)

    assert [item.product for item in merged] == ["Клапан регулирующий"]
    assert len([item for item in warnings if "служебная строка" in item]) == 3


def test_excel_adjacent_quantity_overrides_price_copied_by_llm() -> None:
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product="Клапан регулирующий",
                quantity=33636.4004,
                unit="шт",
                evidence=(
                    "Строка 12: A: 1 | B: Клапан регулирующий | "
                    "D: шт | E: 1 | O: 33636.4004"
                ),
            )
        ]
    )

    merged, warnings = merge_positions([], llm)

    assert merged[0].quantity == 1
    assert any("исправлено по соседним ячейкам Excel" in item for item in warnings)


def test_merge_filters_delivery_address_and_deduplicates_tz_and_specification() -> None:
    deterministic = [
        TenderPosition(
            product=(
                'производственное предприятие "Предприятие тепловых сетей" филиала '
                '«Самарский», 443082, г. Самара, ул. 1-й переулок, д. 55'
            ),
            quantity=1,
            unit="шт",
            evidence="Строка 8, колонка K — адрес поставки",
            source="excel_table_deterministic",
        )
    ]
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product=(
                    "ВЕНТИЛЯТОР ОСЕВОЙ ВОГД 4.0 (или эквивалент): "
                    "Назначение: проветривание колодцев. Технические характеристики: "
                    "гидравлический привод"
                ),
                quantity=1,
                unit="шт",
                evidence="ТЗ, строка 10",
            ),
            TenderPosition(
                product=(
                    "СТАНЦИЯ ГИДРАВЛИЧЕСКАЯ для подключения до 4-ех инструментов "
                    "одновременно с электростартером (или эквивалент): "
                    "Назначение: питание четырёх гидравлических инструментов"
                ),
                quantity=2,
                unit="шт",
                evidence="ТЗ, строка 11",
            ),
            TenderPosition(
                product="ВЕНТИЛЯТОР ОСЕВОЙ ВОГД 4.0 (или эквивалент)",
                quantity=1,
                unit="шт",
                evidence="Спецификация, строка 8",
            ),
            TenderPosition(
                product=(
                    "СТАНЦИЯ ГИДРАВЛИЧЕСКАЯ для подключения до 4-ех инструментов "
                    "одновременно с электростартером (или эквивалент)"
                ),
                quantity=2,
                unit="шт",
                evidence="Спецификация, строка 9",
            ),
        ]
    )

    merged, warnings = merge_positions(deterministic, llm)

    assert len(merged) == 4
    """
        "ВЕНТИЛЯТОР ОСЕВОЙ ВОГД 4.0 (или эквивалент)",
        (
            "СТАНЦИЯ ГИДРАВЛИЧЕСКАЯ для подключения до 4-ех инструментов "
            "одновременно с электростартером (или эквивалент)"
        ),
    ]
    assert [item.quantity for item in merged] == [1, 2]
    assert "Назначение: проветривание колодцев" in merged[0].requirements
    assert "ТЗ, строка 10" in merged[0].evidence
    assert "Спецификация, строка 8" in merged[0].evidence
    assert any("адрес" in warning.lower() for warning in warnings)
    assert len([warning for warning in warnings if "повторно извлечённая" in warning]) == 2


    """


def test_address_word_inside_real_product_name_is_not_filtered() -> None:
    llm = TenderPositionsResponse(
        products=[TenderPosition(product="Извещатель пожарный адресный", quantity=5, unit="шт")]
    )

    merged, _ = merge_positions([], llm)

    assert [item.product for item in merged] == ["Извещатель пожарный адресный"]


def test_initial_tender_price_is_not_kept_as_position_price() -> None:
    llm = TenderPositionsResponse(
        products=[
            TenderPosition(
                product="Трансформатор",
                quantity=2,
                documentLineTotalRub=1_100_000,
                documentCurrency="RUB",
                documentPriceEvidence=(
                    "Начальная максимальная цена договора: 1 100 000 рублей."
                ),
            )
        ]
    )

    merged, _ = merge_positions([], llm)

    assert merged[0].documentUnitPriceRub is None
    assert merged[0].documentLineTotalRub is None
    assert merged[0].documentPriceEvidence == ""


def test_deterministic_excel_and_merge_preserve_2500_positions() -> None:
    rows = [
        {
            "row": 1,
            "cells": {
                "A": "Наименование товара",
                "B": "Ед. изм.",
                "C": "Количество",
            },
        }
    ]
    rows.extend(
        {
            "row": index + 1,
            "cells": {
                "A": f"Уникальный товар {index}",
                "B": "шт",
                "C": "1",
            },
        }
        for index in range(1, 2501)
    )

    deterministic = extract_deterministic_positions(
        "",
        [{"fileName": "large.xlsx", "sheet": "Лист1", "rows": rows}],
        max_positions=5_000,
    )
    merged, _ = merge_positions(
        deterministic,
        TenderPositionsResponse(),
        max_positions=5_000,
    )

    assert len(deterministic) == 2500
    assert len(merged) == 2500
    assert merged[-1].product == "Уникальный товар 2500"


def test_excel_characteristics_are_extracted_from_arbitrary_columns() -> None:
    positions = extract_deterministic_positions(
        "",
        [
            {
                "fileName": "spec.xlsx",
                "sheet": "Лист1",
                "rows": [
                    {
                        "row": 3,
                        "cells": {
                            "B": "Количество",
                            "D": "Напряжение питания",
                            "F": "Наименование товара",
                            "H": "Ед. изм.",
                            "K": "Частота",
                        },
                    },
                    {
                        "row": 4,
                        "cells": {
                            "B": "2",
                            "D": "220 В",
                            "F": "БУРС-1В",
                            "H": "шт",
                            "K": "50 Гц",
                        },
                    },
                ],
            }
        ],
    )

    assert len(positions) == 1
    assert [(item.name, item.value) for item in positions[0].characteristics] == [
        ("Напряжение питания", "220 В"),
        ("Частота", "50 Гц"),
    ]
    assert "Напряжение питания: 220 В" in positions[0].requirements


def test_word_companion_uses_nazvanie_materiala_as_product_column() -> None:
    positions = extract_deterministic_positions(
        "\n".join(
            (
                "\u0422\u0430\u0431\u043b\u0438\u0446\u0430 Word 1",
                "\u0421\u0442\u0440\u043e\u043a\u0430 1: A: \u2116 | B: \u041d\u0430\u0438\u043c\u0435\u043d\u043e\u0432\u0430\u043d\u0438\u0435 | C: \u0415\u0434. \u0438\u0437\u043c. | D: \u041a\u043e\u043b-\u0432\u043e",
                "\u0421\u0442\u0440\u043e\u043a\u0430 2: A: 1 | B: \u041b\u0430\u043c\u043f\u0430 LED E27 | C: \u0448\u0442 | D: 10",
                "\u0422\u0430\u0431\u043b\u0438\u0446\u0430 Word 2",
                "\u0421\u0442\u0440\u043e\u043a\u0430 1: A: \u2116 | B: \u041d\u0430\u0437\u0432\u0430\u043d\u0438\u0435 \u043c\u0430\u0442\u0435\u0440\u0438\u0430\u043b\u0430 | C: \u0422\u0440\u0435\u0431\u043e\u0432\u0430\u043d\u0438\u0435",
                "\u0421\u0442\u0440\u043e\u043a\u0430 2: A: 1 | B: \u041b\u0430\u043c\u043f\u0430 LED E27 | C: \u041c\u043e\u0449\u043d\u043e\u0441\u0442\u044c: 10 \u0412\u0442",
            )
        )
    )

    assert len(positions) == 1
    assert [(item.name, item.value) for item in positions[0].characteristics] == [
        ("\u041c\u043e\u0449\u043d\u043e\u0441\u0442\u044c", "10 \u0412\u0442")
    ]


def test_price_list_uses_brief_material_text_and_keeps_price_out_of_quantity() -> None:
    positions = extract_deterministic_positions(
        "",
        [
            {
                "fileName": "price_list.xlsx",
                "sheet": "Sheet1",
                "rows": [
                    {
                        "row": 6,
                        "cells": {
                            "B": "\u041c\u0430\u0442\u0435\u0440\u0438\u0430\u043b",
                            "C": "\u041a\u0440\u0430\u0442\u043a\u0438\u0439 \u0442\u0435\u043a\u0441\u0442 \u043c\u0430\u0442\u0435\u0440\u0438\u0430\u043b\u0430",
                            "G": "\u0411\u0430\u0437\u0438\u0441\u043d\u0430\u044f \u0415\u0418",
                            "H": "\u0426\u0435\u043d\u0430, \u0440\u0443\u0431. \u0431\u0435\u0437 \u041d\u0414\u0421",
                        },
                    },
                    {
                        "row": 7,
                        "cells": {
                            "B": "3466190042",
                            "C": "\u041b\u0430\u043c\u043f\u0430 LED E27 10\u0412\u0442 \u041060 220\u0412 1000\u043b\u043c",
                            "G": "\u0428\u0422",
                            "H": "80.29",
                        },
                    },
                ],
            }
        ],
    )

    assert len(positions) == 1
    assert positions[0].product == "\u041b\u0430\u043c\u043f\u0430 LED E27 10\u0412\u0442 \u041060 220\u0412 1000\u043b\u043c"
    assert positions[0].quantity is None
    assert positions[0].unit == "\u0428\u0422"
    assert positions[0].documentUnitPriceRub == 80.29
    assert positions[0].sourceReference is not None
    assert positions[0].sourceReference.productColumn == "C"
    assert positions[0].sourceReference.quantityColumn == ""


def test_price_calculation_reference_to_technical_assignment_is_not_a_product() -> None:
    positions = extract_deterministic_positions(
        "",
        [
            {
                "fileName": "Расчет МЦД.xlsx",
                "sheet": "Расчет",
                "tableRole": "price_list",
                "headerRows": [1],
                "headerMap": {"product": "C", "unit": "D", "unit_price": "F"},
                "headerLabels": {
                    "product": "Наименование товара",
                    "unit": "Ед. изм.",
                    "unit_price": "Цена предложения поставщика",
                },
                "rows": [
                    {
                        "row": 1,
                        "cells": {
                            "C": "Наименование товара",
                            "D": "Ед. изм.",
                            "F": "Цена",
                        },
                    },
                    {
                        "row": 2,
                        "cells": {
                            "C": "в соответствии с техническим заданием",
                            "D": "шт",
                            "F": "863011.91",
                        },
                    },
                ],
            }
        ],
    )

    assert positions == []


def test_price_list_does_not_turn_calculation_columns_into_characteristics() -> None:
    positions = extract_deterministic_positions(
        "",
        [
            {
                "fileName": "nmc.xlsx",
                "sheet": "Расчет НМЦ",
                "tableRole": "price_list",
                "headerRows": [1],
                "headerMap": {"product": "B", "unit": "C", "quantity": "D"},
                "headerLabels": {
                    "product": "Наименование товара",
                    "unit": "Ед. изм.",
                    "quantity": "Количество",
                    "E": "Цена предложения поставщика",
                    "F": "Однородность совокупности цен",
                },
                "rows": [
                    {"row": 1, "cells": {"B": "Наименование товара", "C": "Ед. изм.", "D": "Количество", "E": "Цена", "F": "Однородность"}},
                    {"row": 2, "cells": {"B": "Реле", "C": "шт", "D": "2", "E": "76265.81", "F": "13.36"}},
                ],
            }
        ],
    )

    assert len(positions) == 1
    assert positions[0].characteristics == []
    assert positions[0].quantity == 2


def test_nmc_calculation_table_does_not_supply_characteristics_when_misclassified() -> None:
    positions = extract_deterministic_positions(
        "",
        [
            {
                "fileName": "НМЦД.xlsx",
                "sheet": "Расчет НМЦД",
                "tableRole": "purchase_items",
                "headerRows": [1],
                "headerMap": {"product": "C", "unit": "D", "quantity": "E"},
                "headerLabels": {
                    "product": "Наименование предмета закупки",
                    "unit": "Ед. изм.",
                    "quantity": "Кол-во",
                    "A": "Объект закупки",
                    "F": "Коммерческое предложение №1",
                    "J": "Средняя цена",
                    "N": "Н(М)ЦД",
                },
                "rows": [
                    {
                        "row": 1,
                        "cells": {
                            "A": "Объект закупки",
                            "C": "Наименование предмета закупки",
                            "D": "Ед. изм.",
                            "E": "Кол-во",
                            "F": "Коммерческое предложение №1",
                            "J": "Средняя цена",
                            "N": "Н(М)ЦД",
                        },
                    },
                    {
                        "row": 2,
                        "cells": {
                            "A": "1",
                            "C": "Насос дренажный",
                            "D": "шт",
                            "E": "1",
                            "F": "26635.04",
                            "J": "28002.35",
                            "N": "28002.35",
                        },
                    },
                ],
            }
        ],
    )

    assert len(positions) == 1
    assert positions[0].characteristics == []
    assert positions[0].quantity == 1


def test_nmc_and_technical_name_variant_merge_into_one_position() -> None:
    nmc_position = TenderPosition(
        product="Агрегат насосный Гном 10-10 Д",
        quantity=1,
        unit="шт",
        source="excel_table_deterministic",
        sourceReference=ProductSourceReference(
            fileName="НМЦД.xlsx",
            sheet="Расчет НМЦД",
            row=10,
            sectionRole="price_justification",
        ),
    )
    technical_position = TenderPosition(
        product="Агрегат насосный; Гном 10-10Д или эквивалент;",
        quantity=1,
        unit="шт",
        source="excel_table_deterministic",
        sourceReference=ProductSourceReference(
            fileName="Техническое задание.docx",
            sheet="Таблица Word 1",
            row=3,
            sectionRole="technical_specification",
        ),
        characteristics=[ProductCharacteristic(name="Напряжение", value="220 В")],
    )

    merged, _ = merge_positions([nmc_position, technical_position], None)

    assert len(merged) == 1
    assert [(item.name, item.value) for item in merged[0].characteristics] == [
        ("Напряжение", "220 В")
    ]


def test_excel_continuation_row_enriches_previous_position() -> None:
    positions = extract_deterministic_positions(
        "",
        [
            {
                "fileName": "spec.xlsx",
                "sheet": "Лист1",
                "headerRows": [1],
                "headerMap": {
                    "product": "B",
                    "unit": "C",
                    "quantity": "D",
                },
                "headerLabels": {
                    "product": "Наименование",
                    "unit": "Ед. изм.",
                    "quantity": "Количество",
                },
                "rows": [
                    {
                        "row": 1,
                        "cells": {
                            "B": "Наименование",
                            "C": "Ед. изм.",
                            "D": "Количество",
                            "E": "Параметр",
                        },
                    },
                    {
                        "row": 2,
                        "cells": {
                            "B": "Насос центробежный",
                            "C": "шт",
                            "D": "1",
                            "E": "Подача 20 м3/ч",
                        },
                    },
                    {
                        "row": 3,
                        "cells": {
                            "E": "Напор 30 м",
                        },
                    },
                ],
            }
        ],
    )

    assert len(positions) == 1
    assert [item.value for item in positions[0].characteristics] == [
        "Подача 20 м3/ч",
        "Напор 30 м",
    ]
    assert positions[0].characteristics[1].associationMethod == "continuation_row"
