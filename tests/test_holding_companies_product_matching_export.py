from io import BytesIO

from openpyxl import load_workbook

from holding_companies.product_matching_export import (
    HEADERS,
    MATCHING_NOTE_HINT,
    build_holding_product_matching_workbook,
)


def test_holding_product_matching_export_is_simplified_and_safe_for_import() -> None:
    workbook_bytes = build_holding_product_matching_workbook(
        {
            "details": [
                {
                    "sourceProduct": "Двигатель; модель A",
                    "quantity": 2,
                    "unit": "шт",
                    "productId": "12345",
                    "link": "https://example.test/12345",
                    "medianUnitPriceRub": 100.5,
                    "positionTotalPriceRub": 201,
                    "sourceCharacteristics": [{"name": "Не выводить", "value": "Да"}],
                    "result": {
                        "Наименование": "Двигатель ЭТМ",
                        "Производитель": "ETM",
                        "Валюта": "RUB",
                        "Обоснование": "Совпадает модель; требуется ручная проверка.",
                    },
                }
            ]
        },
        selected_catalog_params=[{"Мощность": "5 кВт", "Страна": "Россия"}],
    )

    sheet = load_workbook(BytesIO(workbook_bytes)).active

    assert sheet.title == "Автоподбор"
    assert [cell.value for cell in sheet[1]] == HEADERS
    assert "Характеристики из документации" not in HEADERS
    assert "Характеристики выбранного товара ЭТМ" in HEADERS
    assert sheet.max_column == 15
    assert sheet["B2"].value == "Двигатель: модель A"
    assert sheet["H2"].value == "шт"
    assert sheet["L2"].value == "Мощность: 5 кВт\nСтрана: Россия"
    assert sheet["M2"].value == "Совпадает модель: требуется ручная проверка."
    assert sheet["N2"].value == "да / нет"
    assert sheet["N2"].fill.fgColor.rgb == "00FFFF00"
    assert sheet["O2"].value == MATCHING_NOTE_HINT
    assert all(";" not in str(cell.value) for row in sheet.iter_rows() for cell in row)
