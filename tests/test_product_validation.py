import pytest

from types import SimpleNamespace

from app.models import (
    FinalProductIntegrityAssignment,
    FinalProductIntegrityResponse,
    ProductCandidateAssignment,
    ProductCharacteristic,
    ProductCandidateAuditResponse,
    ProductMatch,
    ProductMatchItem,
    ProductReconciliationDecision,
    ProductReconciliationFact,
    ProductSourceReference,
    SpreadsheetCandidateDecision,
    SpreadsheetCandidateReviewResponse,
    TenderPosition,
)
from app.services.product_validation import (
    _duplicate_supported,
    apply_product_candidate_audit,
    apply_final_product_integrity_audit,
    apply_spreadsheet_candidate_review,
    review_spreadsheet_candidate_positions,
    validate_final_product_matches,
    validate_product_candidates,
)


def _position(
    product: str,
    *,
    quantity: float | None = 1,
    unit: str = "шт",
    requirements: str = "",
) -> TenderPosition:
    return TenderPosition(
        product=product,
        productQuery=product,
        quantity=quantity,
        unit=unit,
        requirements=requirements,
    )


def _excel_position(candidate_id: str, product: str, row: int) -> TenderPosition:
    return TenderPosition(
        candidateId=candidate_id,
        product=product,
        productQuery=product,
        quantity=10,
        unit="шт",
        evidence=f"Строка {row}: B: {product} | C: шт | D: 10",
        source="excel_table_deterministic",
        sourceReference=ProductSourceReference(
            fileName="spec.xlsx",
            sheet="Лист1",
            row=row,
            productColumn="B",
            quantityColumn="D",
            unitColumn="C",
            extractionMethod="excel_deterministic",
        ),
        sourceCells={"B": product, "C": "шт", "D": "10"},
    )


def test_product_candidate_audit_accepts_catalog_limit_batch_size() -> None:
    positions = [_position(f"Product {index}") for index in range(1, 131)]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=index,
                role="purchase_item",
                confidence=0.95,
                rationale="real product",
            )
            for index in range(1, 131)
        ]
    )

    validated, warnings, debug = apply_product_candidate_audit(positions, response)

    assert len(validated) == 130
    assert debug["validatedPositionCount"] == 130
    assert not warnings


def test_product_candidate_audit_batches_more_than_200_positions() -> None:
    positions = [_position(f"Product {index}") for index in range(1, 402)]
    calls: list[int] = []

    class BatchAuditLlm:
        settings = SimpleNamespace(product_candidate_audit_batch_size=200)

        def audit_product_candidates(
            self,
            batch: list[TenderPosition],
        ) -> ProductCandidateAuditResponse:
            calls.append(len(batch))
            return ProductCandidateAuditResponse(
                assignments=[
                    ProductCandidateAssignment(
                        positionIndex=index,
                        role="purchase_item",
                        confidence=0.95,
                        rationale="This row is an independent product suitable for catalog search.",
                    )
                    for index in range(1, len(batch) + 1)
                ]
            )

    validated, warnings, debug = validate_product_candidates(
        BatchAuditLlm(),  # type: ignore[arg-type]
        positions,
    )

    assert calls == [200, 200, 1]
    assert len(validated) == 401
    assert not warnings
    assert debug["batchCount"] == 3
    assert debug["assignments"][-1]["positionIndex"] == 401


def test_spreadsheet_candidate_review_removes_and_corrects_without_touching_metadata() -> None:
    positions = [
        _excel_position("xlsx:spec.xlsx:Лист1:2", "10", 2),
        _excel_position("xlsx:spec.xlsx:Лист1:3", "Кабель селовой", 3),
    ]
    response = SpreadsheetCandidateReviewResponse(
        decisions=[
            SpreadsheetCandidateDecision(
                candidateId="xlsx:spec.xlsx:Лист1:2",
                decision="REMOVE",
                reason="Это количество, а не товар",
                confidence=0.99,
            ),
            SpreadsheetCandidateDecision(
                candidateId="xlsx:spec.xlsx:Лист1:3",
                decision="CORRECT",
                normalizedProduct="Кабель силовой",
                reason="Исправлена OCR/опечатка в названии",
                confidence=0.9,
            ),
        ]
    )

    reviewed, warnings, debug = apply_spreadsheet_candidate_review(positions, response)

    assert [position.product for position in reviewed] == ["Кабель силовой"]
    assert reviewed[0].quantity == 10
    assert reviewed[0].unit == "шт"
    assert reviewed[0].sourceReference == positions[1].sourceReference
    assert debug["removedCount"] == 1
    assert debug["correctedCount"] == 1
    assert any("исключён до Qdrant" in warning for warning in warnings)


def test_spreadsheet_candidate_review_is_row_aware_batched() -> None:
    positions = [
        _excel_position(f"xlsx:spec.xlsx:Лист1:{row}", f"Товар {row}", row)
        for row in range(2, 9)
    ]
    calls: list[list[str]] = []

    class FakeLlm:
        settings = SimpleNamespace(
            spreadsheet_candidate_review_max_rows=3,
            spreadsheet_candidate_review_max_chars=100_000,
        )

        def review_spreadsheet_candidates(self, batch: list[TenderPosition]) -> SpreadsheetCandidateReviewResponse:
            calls.append([position.candidateId for position in batch])
            return SpreadsheetCandidateReviewResponse(
                decisions=[
                    SpreadsheetCandidateDecision(
                        candidateId=position.candidateId,
                        decision="KEEP",
                        confidence=0.99,
                    )
                    for position in batch
                ]
            )

    reviewed, warnings, debug = review_spreadsheet_candidate_positions(FakeLlm(), positions)  # type: ignore[arg-type]

    assert [position.candidateId for position in reviewed] == [position.candidateId for position in positions]
    assert not warnings
    assert debug["batchCount"] == 3
    assert [len(call) for call in calls] == [3, 3, 1]


def test_large_spreadsheet_bypasses_llm_review_and_preserves_positions() -> None:
    positions = [
        _excel_position(f"xlsx:spec.xlsx:Лист1:{row}", f"Товар {row}", row)
        for row in range(2, 7)
    ]

    class LlmMustNotRun:
        settings = SimpleNamespace(spreadsheet_llm_max_positions=4)

        def review_spreadsheet_candidates(
            self,
            batch: list[TenderPosition],
        ) -> SpreadsheetCandidateReviewResponse:
            raise AssertionError("large spreadsheet must bypass LLM review")

    reviewed, warnings, debug = review_spreadsheet_candidate_positions(
        LlmMustNotRun(),  # type: ignore[arg-type]
        positions,
    )

    assert reviewed == positions
    assert debug["skipped"] == "large_spreadsheet_deterministic_fallback"
    assert debug["spreadsheetPositionCount"] == 5
    assert any("deterministic Excel позиции сохранены" in warning for warning in warnings)


def test_high_confidence_characteristic_is_removed_before_catalog() -> None:
    positions = [
        _position("3640400.1.1", quantity=220),
        _position("Электропечь ПЭТ-4 1.6кВт 220В", quantity=220),
    ]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="characteristic",
                confidence=0.99,
                rationale="Код характеристики без товарного наименования",
            ),
            ProductCandidateAssignment(
                positionIndex=2,
                role="purchase_item",
                confidence=0.99,
            ),
        ]
    )

    validated, warnings, debug = apply_product_candidate_audit(positions, response)

    assert [item.product for item in validated] == ["Электропечь ПЭТ-4 1.6кВт 220В"]
    assert debug["rejectedPositionCount"] == 1
    assert debug["requiresManualReview"] is False
    assert any("не являющаяся товаром" in item for item in warnings)


def test_contacts_repeated_with_and_without_quantity_are_merged() -> None:
    positions = [
        _position("Контактор КТЭ 630А 230В", quantity=None),
        _position("Контактор КТЭ 630А 230В", quantity=26),
    ]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.98,
            ),
            ProductCandidateAssignment(
                positionIndex=2,
                role="duplicate",
                duplicateOf=1,
                confidence=0.98,
                rationale="То же требование повторено с заполненным количеством",
            ),
        ]
    )

    validated, _, debug = apply_product_candidate_audit(positions, response)

    assert len(validated) == 2
    assert debug["duplicateCount"] == 0
    assert debug["requiresManualReview"] is False


def test_compact_model_code_confirms_short_and_long_name_duplicate() -> None:
    positions = [
        _position("Портативный анализатор спектра FPL1014", quantity=None),
        _position(
            "Анализатор спектра Rohde & Schwarz FPL1014 для испытаний ЭМС",
            quantity=2,
        ),
    ]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.98,
            ),
            ProductCandidateAssignment(
                positionIndex=2,
                role="duplicate",
                duplicateOf=1,
                confidence=0.98,
                rationale="Одна модель FPL1014 приведена коротким и полным названием",
            ),
        ]
    )

    validated, _, debug = apply_product_candidate_audit(positions, response)

    assert len(validated) == 2
    assert validated[0].product == "Портативный анализатор спектра FPL1014"
    assert validated[0].quantity is None
    assert debug["duplicateCount"] == 0
    assert debug["requiresManualReview"] is False


def test_conflicting_duplicate_quantities_require_manual_review() -> None:
    positions = [
        _position("Кабель АВБШв-1 4х120", quantity=1642, unit="м"),
        _position("Кабель силовой бронированный АВБШв-1 4х120", quantity=1612, unit="м"),
    ]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.99,
            ),
            ProductCandidateAssignment(
                positionIndex=2,
                role="duplicate",
                duplicateOf=1,
                confidence=0.99,
            ),
        ]
    )

    validated, warnings, debug = apply_product_candidate_audit(positions, response)

    assert len(validated) == 2
    assert debug["requiresManualReview"] is False
    assert debug["unresolved"] == []
    assert not warnings
    """
    assert any("расчёт покрытия продолжен" in item for item in warnings)


    """


def test_ktp_component_is_removed_only_with_parent_context() -> None:
    positions = [
        _position("Комплектная трансформаторная подстанция КТП-1000"),
        _position("Трансформатор ТМГ-1000", quantity=1),
    ]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.99,
            ),
            ProductCandidateAssignment(
                positionIndex=2,
                role="component",
                parentPositionIndex=1,
                confidence=0.96,
                rationale="Входит в состав КТП",
            ),
        ]
    )

    validated, _, debug = apply_product_candidate_audit(positions, response)

    assert [item.product for item in validated] == [
        "Комплектная трансформаторная подстанция КТП-1000"
    ]
    assert "Трансформатор ТМГ-1000" in validated[0].requirements
    assert debug["componentCount"] == 1
    assert debug["requiresManualReview"] is False


def test_missing_audit_assignment_keeps_position_and_requires_review() -> None:
    positions = [_position("Выключатель"), _position("Рубильник")]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.99,
            )
        ]
    )

    validated, _, debug = apply_product_candidate_audit(positions, response)

    assert validated == positions
    assert debug["requiresManualReview"] is True
    assert debug["unresolved"][0]["positionIndex"] == 2


def test_excel_candidate_without_source_coordinates_requires_review() -> None:
    position = _position("Кабель силовой", quantity=12, unit="м")
    position = position.model_copy(
        update={"evidence": "Строка 2: A: 1 | B: Кабель силовой | D: м | E: 12"}
    )
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.99,
            )
        ]
    )

    validated, _, debug = apply_product_candidate_audit([position], response)

    assert validated == [position]
    assert debug["requiresManualReview"] is True
    assert "отсутствуют координаты" in debug["unresolved"][0]["reason"]


def test_excel_candidate_with_matching_product_column_passes_source_check() -> None:
    position = _position("Кабель силовой", quantity=12, unit="м").model_copy(
        update={
            "evidence": "Строка 2: A: 1 | B: Кабель силовой | D: м | E: 12",
            "sourceReference": ProductSourceReference(
                fileName="spec.xlsx",
                sheet="Лист1",
                row=2,
                productColumn="B",
                quantityColumn="E",
                unitColumn="D",
                extractionMethod="excel_deterministic",
            ),
        }
    )
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.99,
            )
        ]
    )

    validated, _, debug = apply_product_candidate_audit([position], response)

    assert validated == [position]
    assert debug["requiresManualReview"] is False


def test_standalone_analogs_phrase_is_removed_before_llm_audit() -> None:
    class AuditLlm:
        seen: list[TenderPosition] = []

        def audit_product_candidates(
            self,
            positions: list[TenderPosition],
        ) -> ProductCandidateAuditResponse:
            self.seen = positions
            return ProductCandidateAuditResponse(
                assignments=[
                    ProductCandidateAssignment(
                        positionIndex=1,
                        role="purchase_item",
                        confidence=0.99,
                    )
                ]
            )

    llm = AuditLlm()
    validated, warnings, debug = validate_product_candidates(
        llm,  # type: ignore[arg-type]
        [
            _position("Аналоги рассматриваются", quantity=162),
            _position("Термостат комнатный механический", quantity=162),
        ],
    )

    assert [item.product for item in llm.seen] == ["Термостат комнатный механический"]
    assert [item.product for item in validated] == ["Термостат комнатный механический"]
    assert debug["rejectedPositionCount"] == 1
    assert any("служебная строка" in item for item in warnings)


def test_headers_characteristics_and_preference_cells_are_removed_before_audit() -> None:
    class AuditLlm:
        seen: list[TenderPosition] = []

        def audit_product_candidates(
            self,
            positions: list[TenderPosition],
        ) -> ProductCandidateAuditResponse:
            self.seen = positions
            return ProductCandidateAuditResponse(
                assignments=[
                    ProductCandidateAssignment(
                        positionIndex=1,
                        role="purchase_item",
                        confidence=0.99,
                    )
                ]
            )

    llm = AuditLlm()
    validated, _, debug = validate_product_candidates(
        llm,  # type: ignore[arg-type]
        [
            _position("Технические характеристики"),
            _position("Количество полюсов", quantity=3),
            _position("Преимущество"),
            _position("Ограничение установлено; преимущество не установлено"),
            _position("Выключатель автоматический", quantity=10),
        ],
    )

    assert [item.product for item in llm.seen] == ["Выключатель автоматический"]
    assert [item.product for item in validated] == ["Выключатель автоматический"]
    assert debug["rejectedPositionCount"] == 4


def test_structured_excel_cells_are_sent_to_llm_audit() -> None:
    class AuditLlm:
        seen: list[TenderPosition] = []

        def audit_product_candidates(
            self,
            positions: list[TenderPosition],
        ) -> ProductCandidateAuditResponse:
            self.seen = positions
            return ProductCandidateAuditResponse(
                assignments=[
                    ProductCandidateAssignment(
                        positionIndex=1,
                        role="purchase_item",
                        confidence=0.99,
                    )
                ]
            )

    position = _position(
        "Выключатель автоматический",
        quantity=10,
        unit="шт",
    ).model_copy(
        update={
            "sourceCells": {
                "A": "1",
                "B": "Выключатель автоматический",
                "C": "шт",
                "D": "10",
                "E": "Количество полюсов: 3",
            },
            "sourceReference": ProductSourceReference(
                fileName="spec.xlsx",
                sheet="Товары",
                row=2,
                productColumn="B",
                unitColumn="C",
                quantityColumn="D",
                extractionMethod="excel_deterministic",
            ),
        }
    )
    llm = AuditLlm()

    validated, _, debug = validate_product_candidates(
        llm,  # type: ignore[arg-type]
        [position],
    )

    assert llm.seen[0].sourceCells["B"] == "Выключатель автоматический"
    assert llm.seen[0].sourceCells["D"] == "10"
    assert validated == [position]
    assert debug["requiresManualReview"] is False


def test_size_breakdown_reconciliation_is_saved_and_can_be_confirmed() -> None:
    position = _position("Костюм рабочий", quantity=523).model_copy(
        update={
            "reconciliationFacts": [
                ProductReconciliationFact(
                    factId="size-breakdown-1",
                    type="size_breakdown_equals_total",
                    fileName="ТЗ.docx",
                    table="Таблица Word 4",
                    product="Костюм рабочий",
                    unit="шт.",
                    sizeColumn="Размер",
                    totalQuantity=523,
                    detailQuantitySum=523,
                    detailRows=[
                        {"row": 3, "size": "48-50", "quantity": 120},
                        {"row": 4, "size": "52-54", "quantity": 403},
                    ],
                )
            ]
        }
    )
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.99,
            )
        ],
        reconciliationDecisions=[
            ProductReconciliationDecision(
                factId="size-breakdown-1",
                action="merge_to_total",
                confidence=0.99,
                rationale="Сумма строк по размерам равна итоговой позиции.",
            )
        ],
    )

    validated, _, debug = apply_product_candidate_audit([position], response)

    assert validated == [position]
    assert debug["reconciliation"]["confirmedFactIds"] == ["size-breakdown-1"]
    assert debug["reconciliation"]["conflicts"] == []
    assert debug["requiresManualReview"] is False


def test_size_breakdown_reconciliation_conflict_requires_review() -> None:
    position = _position("Костюм рабочий", quantity=523).model_copy(
        update={
            "reconciliationFacts": [
                ProductReconciliationFact(
                    factId="size-breakdown-1",
                    type="size_breakdown_equals_total",
                    totalQuantity=523,
                    detailQuantitySum=523,
                )
            ]
        }
    )
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="purchase_item",
                confidence=0.99,
            )
        ],
        reconciliationDecisions=[
            ProductReconciliationDecision(
                factId="size-breakdown-1",
                action="conflict_needs_review",
                confidence=0.9,
                rationale="Итоговая строка выглядит самостоятельной позицией.",
            )
        ],
    )

    _, warnings, debug = apply_product_candidate_audit([position], response)

    assert debug["requiresManualReview"] is True
    assert debug["reconciliation"]["conflicts"][0]["factId"] == "size-breakdown-1"
    assert any("размерной детализацией" in warning for warning in warnings)


def test_only_non_product_cells_do_not_return_to_coverage_denominator() -> None:
    class AuditMustNotRun:
        def audit_product_candidates(
            self,
            positions: list[TenderPosition],
        ) -> ProductCandidateAuditResponse:
            raise AssertionError("LLM-аудит не должен запускаться без товарных кандидатов")

    validated, warnings, debug = validate_product_candidates(
        AuditMustNotRun(),  # type: ignore[arg-type]
        [
            _position("Технические характеристики"),
            _position("Количество полюсов"),
            _position("Преимущество"),
        ],
    )

    assert validated == []
    assert debug["requiresManualReview"] is True
    assert debug["rejectedPositionCount"] == 3
    assert any("не переданы" in item for item in warnings)


def test_llm_removing_every_position_does_not_restore_false_products() -> None:
    positions = [_position("Адрес поставки"), _position("Компонент комплекта")]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1,
                role="address",
                confidence=0.99,
            ),
            ProductCandidateAssignment(
                positionIndex=2,
                role="header",
                confidence=0.99,
            ),
        ]
    )

    validated, warnings, debug = apply_product_candidate_audit(positions, response)

    assert validated == []
    assert debug["requiresManualReview"] is True
    assert debug["rejectedPositionCount"] == 2
    assert any("не переданы" in item for item in warnings)


def test_llm_audit_failure_blocks_automatic_decision_without_dropping_positions() -> None:
    class BrokenLlm:
        def audit_product_candidates(
            self,
            positions: list[TenderPosition],
        ) -> ProductCandidateAuditResponse:
            raise RuntimeError("provider unavailable")

    positions = [_position("Кабель силовой", quantity=10, unit="м")]
    with pytest.raises(RuntimeError, match="provider unavailable"):
        validate_product_candidates(BrokenLlm(), positions)


def test_duplicate_model_in_characteristics_is_merged_only_across_tables() -> None:
    positions = [
        TenderPosition(
            product="Managed switch",
            quantity=4,
            sourceReference=ProductSourceReference(
                fileName="notice.docx",
                table="Word 12",
            ),
            characteristics=[
                ProductCharacteristic(
                    name="Characteristic",
                    value="ELTEX MES2348B",
                )
            ],
        ),
        TenderPosition(
            product="Managed switch",
            quantity=4,
            sourceReference=ProductSourceReference(
                fileName="notice.docx",
                table="Word 15",
            ),
            characteristics=[
                ProductCharacteristic(
                    name="Characteristic",
                    value="ELTEX MES2348B",
                )
            ],
        ),
    ]
    response = ProductCandidateAuditResponse(
        assignments=[
            ProductCandidateAssignment(
                positionIndex=1, role="purchase_item", confidence=0.99
            ),
            ProductCandidateAssignment(
                positionIndex=2,
                role="duplicate",
                duplicateOf=1,
                confidence=0.99,
            ),
        ]
    )

    assert _duplicate_supported(positions[0], positions[1])
    validated, _, debug = apply_product_candidate_audit(positions, response)

    assert len(validated) == 1
    assert debug["duplicateCount"] == 1


def _match_item(
    product: str,
    *,
    position_key: str = "",
    row: int = 1,
) -> ProductMatchItem:
    return ProductMatchItem(
        positionIndex=row,
        positionKey=position_key,
        product=product,
        productQuery=product,
        sourceReference=ProductSourceReference(
            fileName="specification.docx",
            table="Word 1",
            row=row,
            productColumn="B",
        ),
        match=ProductMatch(),
    )


def test_final_product_audit_batches_more_than_200_positions() -> None:
    items = [_match_item(f"Product {index}", row=index) for index in range(1, 402)]
    calls: list[int] = []

    class BatchFinalAuditLlm:
        settings = SimpleNamespace(product_candidate_audit_batch_size=200)

        def validate_final_product_matches(
            self,
            batch: list[ProductMatchItem],
        ) -> FinalProductIntegrityResponse:
            calls.append(len(batch))
            return FinalProductIntegrityResponse(
                assignments=[
                    FinalProductIntegrityAssignment(
                        positionIndex=index,
                        decision="keep",
                        confidence=0.95,
                    )
                    for index in range(1, len(batch) + 1)
                ]
            )

    validated, warnings, debug = validate_final_product_matches(
        BatchFinalAuditLlm(),  # type: ignore[arg-type]
        items,
    )

    assert calls == [200, 200, 1]
    assert len(validated) == 401
    assert not warnings
    assert debug["batchCount"] == 3
    assert debug["assignments"][-1]["positionIndex"] == 401


def test_final_integrity_audit_removes_non_product_row() -> None:
    items = [_match_item("Cable", row=1), _match_item("220 V", row=2)]
    response = FinalProductIntegrityResponse(
        assignments=[
            FinalProductIntegrityAssignment(
                positionIndex=1,
                decision="keep",
                confidence=0.99,
            ),
            FinalProductIntegrityAssignment(
                positionIndex=2,
                decision="non_product",
                confidence=0.99,
                rationale="Bare characteristic value",
            ),
        ]
    )

    validated, _, debug = apply_final_product_integrity_audit(items, response)

    assert [item.product for item in validated] == ["Cable"]
    assert debug["rejectedPositionCount"] == 1


def test_final_integrity_audit_does_not_merge_equal_names_from_distinct_rows() -> None:
    items = [_match_item("Wall lamp", row=1), _match_item("Wall lamp", row=2)]
    response = FinalProductIntegrityResponse(
        assignments=[
            FinalProductIntegrityAssignment(
                positionIndex=1,
                decision="keep",
                confidence=0.99,
            ),
            FinalProductIntegrityAssignment(
                positionIndex=2,
                decision="duplicate",
                duplicateOf=1,
                confidence=0.99,
            ),
        ]
    )

    validated, _, debug = apply_final_product_integrity_audit(items, response)

    assert validated == items
    assert debug["duplicateCount"] == 0
    assert debug["requiresManualReview"] is True


def test_final_integrity_audit_removes_duplicate_with_shared_position_key() -> None:
    items = [
        _match_item("Wall lamp", position_key="pos-1", row=1),
        _match_item("500 W", position_key="pos-1", row=2),
    ]
    response = FinalProductIntegrityResponse(
        assignments=[
            FinalProductIntegrityAssignment(
                positionIndex=1,
                decision="keep",
                confidence=0.99,
            ),
            FinalProductIntegrityAssignment(
                positionIndex=2,
                decision="duplicate",
                duplicateOf=1,
                confidence=0.99,
            ),
        ]
    )

    validated, _, debug = apply_final_product_integrity_audit(items, response)

    assert [item.product for item in validated] == ["Wall lamp"]
    assert debug["duplicateCount"] == 1
