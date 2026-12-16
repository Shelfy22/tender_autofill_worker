from __future__ import annotations

from io import BytesIO
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


HEADERS = [
    "N",
    "Название товара в тендере",
    "Наименование товара ЭТМ",
    "Код ЭТМ",
    "Ссылка ЭТМ",
    "Производитель",
    "Количество",
    "Ед. изм.",
    "Медианная цена",
    "Валюта",
    "Сумма",
    "Характеристики выбранного товара ЭТМ",
    "Обоснование (почему товар подобран)",
    "Корректность подбора",
    "Примечание о подборе",
]

MATCHING_NOTE_HINT = "В случае ошибки в подборе товара опишите подробности"
CORRECTNESS_CHOICE = "да / нет"


def _value(value: Any) -> Any:
    if value is None:
        return ""
    if isinstance(value, str):
        # The target import treats semicolons as a column separator.
        return value.replace(";", ":")
    return value


def _catalog_characteristics_label(value: Any) -> str:
    if not isinstance(value, dict):
        return ""
    return "\n".join(
        f"{key}: {item}"
        for key, item in value.items()
        if str(key).strip() and item is not None and str(item).strip()
    )


def build_holding_product_matching_workbook(
    product_check: dict[str, Any],
    *,
    selected_catalog_params: list[dict[str, Any]] | None = None,
) -> bytes:
    """Create the simplified product-matching file for holding-company tenders.

    Unlike public tenders, holding-company e-mails usually contain only a
    product name or article.  The report therefore intentionally excludes the
    source characteristics and does not imply their comparison.  It does retain
    the selected ETM-product characteristics as employee reference data.
    """

    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Автоподбор"
    worksheet.append(HEADERS)

    header_fill = PatternFill("solid", fgColor="D9EAF7")
    for cell in worksheet[1]:
        cell.font = Font(bold=True)
        cell.fill = header_fill

    details = product_check.get("details")
    if not isinstance(details, list):
        details = []

    first_exported_position = True
    for index, detail in enumerate(details, start=1):
        if not isinstance(detail, dict):
            continue
        result = detail.get("result") if isinstance(detail.get("result"), dict) else {}
        catalog_params = (
            selected_catalog_params[index - 1]
            if selected_catalog_params is not None and index <= len(selected_catalog_params)
            else {}
        )
        product_id = detail.get("productId") or result.get("ID товара") or detail.get("article") or ""
        worksheet.append(
            [
                _value(value)
                for value in [
                    index,
                    detail.get("sourceProduct") or detail.get("productQuery"),
                    result.get("Наименование"),
                    product_id,
                    detail.get("link") or result.get("Ссылка"),
                    result.get("Производитель"),
                    detail.get("quantity"),
                    detail.get("unit"),
                    detail.get("medianUnitPriceRub"),
                    detail.get("priceCurrency") or result.get("Валюта"),
                    detail.get("positionTotalPriceRub"),
                    _catalog_characteristics_label(catalog_params),
                    result.get("Обоснование"),
                    CORRECTNESS_CHOICE if first_exported_position else "",
                    MATCHING_NOTE_HINT if first_exported_position else "",
                ]
            ]
        )
        first_exported_position = False

    # The employee-facing file intentionally contains a manual choice, not a
    # dropdown. The first row shows the accepted values as a visible hint.
    if worksheet.max_row >= 2:
        worksheet.cell(row=2, column=14).fill = PatternFill("solid", fgColor="FFFF00")

    worksheet.freeze_panes = "A2"
    worksheet.auto_filter.ref = worksheet.dimensions
    widths = [8, 48, 52, 16, 34, 24, 14, 12, 16, 10, 16, 65, 72, 28, 58]
    for index, width in enumerate(widths, start=1):
        worksheet.column_dimensions[get_column_letter(index)].width = width

    for row in worksheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(wrap_text=True, vertical="top")

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
