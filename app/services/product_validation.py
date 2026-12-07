from __future__ import annotations

import copy
import re
from difflib import SequenceMatcher
from typing import TYPE_CHECKING, Any

from app.models import (
    FinalProductIntegrityResponse,
    ProductCandidateAssignment,
    ProductCandidateAuditResponse,
    ProductHierarchyAssignment,
    ProductHierarchyResponse,
    ProductReconciliationDecision,
    ProductCharacteristic,
    ProductMatchItem,
    SpreadsheetCandidateReviewResponse,
    TenderPosition,
)
from app.services.product_hierarchy import apply_product_hierarchy

if TYPE_CHECKING:
    from app.services.llm import LlmClient


AUDIT_ACTION_CONFIDENCE = 0.85
AUDIT_REVIEW_CONFIDENCE = 0.65
_NON_PRODUCT_ROLES = {"characteristic", "address", "service", "header"}
_STANDALONE_SERVICE_PATTERN = re.compile(
    r"^\s*(?:аналоги?\s+рассматрива(?:ются|ется)|"
    r"эквиваленты?\s+(?:допуска(?:ются|ется)|разрешены?)|"
    r"аналог\s+допуска(?:ется|ются)|без\s+аналогов)\s*[.!;:]?\s*$",
    re.IGNORECASE,
)
_STANDALONE_HEADER_PATTERN = re.compile(
    r"^\s*(?:наименование(?:\s+(?:товара|продукции|изделия|показателя))?|"
    r"технические\s+характеристики|характеристики|описание|требования|"
    r"значение(?:\s+показателя)?|наименование\s+показателя|параметр|показатель|"
    r"комплектность|компоненты|состав\s+комплекта|преимущество)\s*[.!;:]?\s*$",
    re.IGNORECASE,
)
_STANDALONE_CHARACTERISTIC_PATTERN = re.compile(
    r"^\s*(?:(?:количество|число)\s+(?:полюсов|фаз|контактов|входов|выходов|"
    r"жил|модулей|секций|каналов)|(?:тип|вид|класс|категория|степень|"
    r"напряжение|ток|мощность|частота|габариты|материал|цвет|исполнение|"
    r"условное\s+обозначение)(?:\s+\S+){0,5})\s*[.!;:]?\s*$",
    re.IGNORECASE,
)
_NATIONAL_REGIME_CELL_PATTERN = re.compile(
    r"^\s*(?=.*\b(?:преимущество|ограничение|запрет)\b)"
    r"(?=.*\b(?:установлен[а-яё]*|не\s+установлен[а-яё]*|предоставля[а-яё]*|"
    r"не\s+предоставля[а-яё]*)\b).{3,500}$",
    re.IGNORECASE,
)
_MODEL_TOKEN_PATTERN = re.compile(
    r"\b(?=[a-zа-яё0-9./-]*[a-zа-яё])(?=[a-zа-яё0-9./-]*\d)"
    r"[a-zа-яё0-9]+(?:[-./][a-zа-яё0-9]+)+\b",
    re.IGNORECASE,
)


_COMPACT_MODEL_TOKEN_PATTERN = re.compile(
    r"(?<![a-zа-яё0-9])[a-zа-яё0-9]{5,}(?![a-zа-яё0-9])",
    re.IGNORECASE,
)


_DIMENSION_ONLY_PATTERN = re.compile(
    r"^\s*(?:[x\u0445\u00d7]\s*)?\d+(?:[.,]\d+)?\s*"
    r"(?:[x\u0445\u00d7]\s*\d+(?:[.,]\d+)?\s*)+(?:\D{0,12})?\s*$",
    re.IGNORECASE,
)
_CHARACTERISTIC_VALUE_PATTERN = re.compile(
    r"^\s*(?:\u043c\u043e\u0449\u043d\u043e\u0441\u0442\u044c|\u043d\u0430\u043f\u0440\u044f\u0436\u0435\u043d\u0438\u0435|"
    r"\u0442\u043e\u043a|\u0447\u0430\u0441\u0442\u043e\u0442\u0430|\u0434\u0438\u0430\u043c\u0435\u0442\u0440|\u0434\u043b\u0438\u043d\u0430|"
    r"\u0448\u0438\u0440\u0438\u043d\u0430|\u0442\u043e\u043b\u0449\u0438\u043d\u0430|\u0446\u0432\u0435\u0442|\u043c\u0430\u0442\u0435\u0440\u0438\u0430\u043b|"
    r"\u043d\u0430\u043b\u0438\u0447\u0438\u0435|\u0434\u0438\u0430\u043f\u0430\u0437\u043e\u043d)\s*:",
    re.IGNORECASE,
)
_NON_PRODUCT_SINGLE_WORDS = {
    "\u0442\u043e\u0447\u043d\u043e", "\u0434\u0430\u043b\u0435\u0435",
    "\u0438\u0442\u043e\u0433\u043e", "\u043f\u0440\u0438\u043c\u0435\u0447\u0430\u043d\u0438\u0435",
}

_ADDRESS_CHARACTERISTIC_PATTERN = re.compile(
    r"\b(?:\u043f\u043e\s+\u0430\u0434\u0440\u0435\u0441\u0443|\u0430\u0434\u0440\u0435\u0441|"
    r"\u0443\u043b(?:\u0438\u0446\u0430)?\.?|\u043e\u0431\u043b\u0430\u0441\u0442\u044c|"
    r"\u0440\u0430\u0439\u043e\u043d|\u043a\u043e\u0442\u0435\u043b\u044c\u043d\u0430\u044f|"
    r"\u0433\.\s*\S+|\u0434\.\s*\d+)\b",
    re.IGNORECASE,
)
_EMBEDDED_TECHNICAL_SPECIFICATION_PATTERN = re.compile(
    r"^\s*(?P<product>.+?)\s*[;:]\s*"
    r"(?:\u0442\u0435\u0445\u043d\u0438\u0447\u0435\u0441\u043a\u0438\u0435?\s+"
    r"\u0445\u0430\u0440\u0430\u043a\u0442\u0435\u0440\u0438\u0441\u0442\u0438\u043a\u0438?)\s*[:;]\s*"
    r"(?P<specification>.+)$",
    re.IGNORECASE | re.DOTALL,
)

def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _missing(value: Any) -> bool:
    return value is None or value == ""


def _is_address_characteristic(value: Any) -> bool:
    return bool(_ADDRESS_CHARACTERISTIC_PATTERN.search(_clean(value)))


def _sanitize_catalog_candidate(position: TenderPosition) -> TenderPosition:
    """Keep addresses and embedded specifications out of the retrieval query."""
    characteristics = [
        characteristic
        for characteristic in position.characteristics
        if not _is_address_characteristic(characteristic.value)
    ]
    product = _clean(position.product)
    requirements = _clean(position.requirements)
    match = _EMBEDDED_TECHNICAL_SPECIFICATION_PATTERN.fullmatch(product)
    if match:
        product = _clean(match.group("product")).strip(" ;:")
        specification = _clean(match.group("specification"))
        if product and specification:
            if not any(
                _identity(item.value) == _identity(specification)
                for item in characteristics
            ):
                characteristics.append(
                    ProductCharacteristic(
                        name="Технические характеристики",
                        value=specification,
                        associationMethod="same_row",
                        associationConfidence=0.98,
                        associationStatus="confirmed",
                    )
                )
            requirements = _clean(" ; ".join(filter(None, (requirements, specification))))
    if (
        product == position.product
        and characteristics == position.characteristics
        and requirements == position.requirements
    ):
        return position
    return position.model_copy(
        update={
            "product": product,
            "productQuery": product,
            "characteristics": characteristics,
            "requirements": requirements,
        }
    )


def _duplicate_source_scope(
    left: TenderPosition | None,
    right: TenderPosition,
) -> bool:
    if left is None or left.sourceReference is None or right.sourceReference is None:
        return False
    left_reference = left.sourceReference
    right_reference = right.sourceReference
    return (
        _identity(left_reference.fileName) != _identity(right_reference.fileName)
        or _identity(left_reference.table) != _identity(right_reference.table)
    )

def _deterministic_non_product_role(value: Any) -> str | None:
    text = _clean(value)
    if _DIMENSION_ONLY_PATTERN.fullmatch(text) or _CHARACTERISTIC_VALUE_PATTERN.match(text):
        return "characteristic"
    if text.casefold().strip(" .,:;-") in _NON_PRODUCT_SINGLE_WORDS:
        return "header"
    if _STANDALONE_SERVICE_PATTERN.fullmatch(text):
        return "service"
    if _STANDALONE_HEADER_PATTERN.fullmatch(text):
        return "header"
    if _STANDALONE_CHARACTERISTIC_PATTERN.fullmatch(text):
        return "characteristic"
    if _NATIONAL_REGIME_CELL_PATTERN.fullmatch(text):
        return "service"
    return None


def _identity(value: Any) -> str:
    text = _clean(value).casefold().replace("ё", "е")
    text = re.sub(
        r"\s*[([]?\s*(?:или\s+)?(?:аналог|эквивалент)\s*[)\]]?\s*$",
        "",
        text,
    )
    return re.sub(r"[^a-zа-я0-9]+", " ", text).strip()


def _model_tokens(position: TenderPosition) -> set[str]:
    text = " ".join(
        (
            position.product,
            position.productQuery or "",
            position.article,
            *(characteristic.value for characteristic in position.characteristics),
        )
    )
    tokens = {
        match.group(0).casefold()
        for match in _MODEL_TOKEN_PATTERN.finditer(text)
    }
    tokens.update(
        token
        for match in _COMPACT_MODEL_TOKEN_PATTERN.finditer(text)
        if (token := match.group(0).casefold())
        and sum(character.isalpha() for character in token) >= 2
        and sum(character.isdigit() for character in token) >= 2
    )
    return tokens


def _quantity_compatible(left: TenderPosition, right: TenderPosition) -> bool:
    return (
        left.quantity is None
        or right.quantity is None
        or left.quantity == right.quantity
    )


def _unit_compatible(left: TenderPosition, right: TenderPosition) -> bool:
    return not left.unit or not right.unit or left.unit.casefold() == right.unit.casefold()


def _is_structured_table_position(position: TenderPosition) -> bool:
    reference = position.sourceReference
    return bool(
        reference is not None
        and reference.row is not None
        and (reference.sheet or reference.table)
        and position.source == "excel_table_deterministic"
    )


def _structured_source_issue(position: TenderPosition) -> str | None:
    evidence = str(position.evidence or "")
    row_match = re.search(r"(?:^|\n)Строка\s+(\d+)\s*:\s*", evidence, re.IGNORECASE)
    if row_match is None:
        return None
    reference = position.sourceReference
    if reference is None:
        return "Для позиции из строки Excel отсутствуют координаты sourceReference"
    if reference.row is None or reference.row != int(row_match.group(1)):
        return "Номер строки sourceReference не совпадает с evidence"
    column = reference.productColumn.strip().upper()
    if not column:
        return "В sourceReference не указана колонка наименования товара"
    if re.search(rf"(?:^|\|)\s*{re.escape(column)}\s*:\s*", evidence) is None:
        return "Колонка товара sourceReference не подтверждена в evidence"
    return None


def _duplicate_supported(left: TenderPosition, right: TenderPosition) -> bool:
    if not _quantity_compatible(left, right) or not _unit_compatible(left, right):
        return False
    left_name = _identity(left.productQuery or left.product)
    right_name = _identity(right.productQuery or right.product)
    if not left_name or not right_name:
        return False
    left_reference = left.sourceReference
    right_reference = right.sourceReference
    if (
        left_reference is not None
        and right_reference is not None
        and _identity(left_reference.fileName) == _identity(right_reference.fileName)
        and _identity(left_reference.table) == _identity(right_reference.table)
    ):
        return False
    if left_name == right_name:
        return True
    left_article = _identity(left.article)
    right_article = _identity(right.article)
    if left_article and left_article == right_article:
        return True
    shared_models = _model_tokens(left) & _model_tokens(right)
    if shared_models:
        return True
    shorter, longer = sorted((left_name, right_name), key=len)
    if len(shorter) >= 18 and shorter in longer:
        return True
    return SequenceMatcher(None, left_name, right_name).ratio() >= 0.88


def _merge_duplicate(target: TenderPosition, duplicate: TenderPosition) -> TenderPosition:
    updates: dict[str, Any] = {}
    if target.quantity is None and duplicate.quantity is not None:
        updates["quantity"] = duplicate.quantity
    if not target.unit and duplicate.unit:
        updates["unit"] = duplicate.unit
    for field in (
        "brand",
        "article",
        "analogsAllowed",
        "documentUnitPriceRub",
        "documentLineTotalRub",
        "documentCurrency",
        "documentPriceEvidence",
        "documentPriceSource",
        "sourceReference",
        "sourceCells",
    ):
        if _missing(getattr(target, field)) and not _missing(getattr(duplicate, field)):
            updates[field] = getattr(duplicate, field)
    for field, limit in (("requirements", 6000), ("evidence", 1200)):
        current = _clean(getattr(target, field))
        candidate = _clean(getattr(duplicate, field))
        if candidate and candidate not in current:
            updates[field] = _clean(" | ".join(filter(None, (current, candidate))))[:limit]
    return target.model_copy(update=updates) if updates else target


def _base_debug(position_count: int) -> dict[str, Any]:
    return {
        "reviewRequested": position_count > 0,
        "applied": False,
        "requiresManualReview": False,
        "originalPositionCount": position_count,
        "validatedPositionCount": position_count,
        "rejectedPositionCount": 0,
        "duplicateCount": 0,
        "componentCount": 0,
        "rejectedPositions": [],
        "duplicates": [],
        "unresolved": [],
        "assignments": [],
        "hierarchy": {},
        "reconciliation": {
            "factCount": 0,
            "facts": [],
            "decisions": [],
            "confirmedFactIds": [],
            "conflicts": [],
            "unconfirmedFactIds": [],
        },
    }


def apply_product_candidate_audit(
    positions: list[TenderPosition],
    response: ProductCandidateAuditResponse,
) -> tuple[list[TenderPosition], list[str], dict[str, Any]]:
    debug = _base_debug(len(positions))
    warnings = list(response.warnings)
    if not positions:
        return [], warnings, debug

    working = list(positions)
    assignments: dict[int, ProductCandidateAssignment] = {}
    duplicate_assignment_indexes: set[int] = set()
    for assignment in response.assignments:
        if not 1 <= assignment.positionIndex <= len(positions):
            continue
        if assignment.positionIndex in assignments:
            duplicate_assignment_indexes.add(assignment.positionIndex)
            continue
        assignments[assignment.positionIndex] = assignment
        debug["assignments"].append(assignment.model_dump())

    unresolved: list[dict[str, Any]] = []

    def require_review(index: int, reason: str) -> None:
        item = {
            "positionIndex": index,
            "product": positions[index - 1].product,
            "reason": reason,
        }
        if item not in unresolved:
            unresolved.append(item)

    facts_by_id: dict[str, tuple[int, Any]] = {}
    for index, position in enumerate(positions, start=1):
        for fact in position.reconciliationFacts:
            if not fact.factId or fact.factId in facts_by_id:
                continue
            facts_by_id[fact.factId] = (index, fact)
            debug["reconciliation"]["facts"].append(
                {
                    "positionIndex": index,
                    **fact.model_dump(mode="json"),
                }
            )
    debug["reconciliation"]["factCount"] = len(facts_by_id)

    reconciliation_decisions: dict[str, ProductReconciliationDecision] = {}
    duplicate_reconciliation_fact_ids: set[str] = set()
    for decision in response.reconciliationDecisions:
        if decision.factId not in facts_by_id:
            continue
        if decision.factId in reconciliation_decisions:
            duplicate_reconciliation_fact_ids.add(decision.factId)
            continue
        reconciliation_decisions[decision.factId] = decision
        debug["reconciliation"]["decisions"].append(decision.model_dump(mode="json"))

    for fact_id, (index, _) in facts_by_id.items():
        decision = reconciliation_decisions.get(fact_id)
        if decision is None:
            # Absence of the optional confirmation never restores the detail
            # rows or blocks the tender. The deterministic equality remains
            # inspectable in debug and is retried on the next processing run.
            debug["reconciliation"]["unconfirmedFactIds"].append(fact_id)
            continue
        if fact_id in duplicate_reconciliation_fact_ids:
            require_review(index, "LLM-аудит вернул несколько решений по связи итоговой строки и размерной детализации")
            debug["reconciliation"]["conflicts"].append(
                {"factId": fact_id, "reason": "multiple LLM decisions"}
            )
            continue
        if (
            decision.action == "merge_to_total"
            and decision.confidence >= AUDIT_REVIEW_CONFIDENCE
        ):
            debug["reconciliation"]["confirmedFactIds"].append(fact_id)
            continue
        if decision.action == "conflict_needs_review":
            reason = decision.rationale or "LLM-аудит не подтвердил связь итоговой строки и размерной детализации"
            require_review(index, reason)
            debug["reconciliation"]["conflicts"].append(
                {
                    "factId": fact_id,
                    "confidence": decision.confidence,
                    "rationale": reason,
                }
            )
            warnings.append(
                "Связь итоговой товарной позиции с размерной детализацией требует ручной проверки: "
                f"{positions[index - 1].product[:200]}."
            )
            continue
        require_review(index, "LLM-аудит вернул недопустимое решение по связи итоговой строки и размерной детализации")
        debug["reconciliation"]["conflicts"].append(
            {
                "factId": fact_id,
                "confidence": decision.confidence,
                "rationale": decision.rationale or f"unsupported action: {decision.action}",
            }
        )

    for index in range(1, len(positions) + 1):
        if index not in assignments:
            require_review(index, "LLM-аудит не вернул назначение для позиции")
        elif index in duplicate_assignment_indexes:
            require_review(index, "LLM-аудит вернул несколько назначений для позиции")

    hierarchy_response = ProductHierarchyResponse(
        assignments=[
            ProductHierarchyAssignment(
                positionIndex=index,
                role=(
                    "component"
                    if assignment.role == "component"
                    else "purchase_item"
                    if assignment.role == "purchase_item"
                    else "ambiguous"
                ),
                parentPositionIndex=assignment.parentPositionIndex,
                confidence=assignment.confidence,
                rationale=assignment.rationale,
            )
            for index, assignment in assignments.items()
        ]
    )
    hierarchy_positions, hierarchy_warnings, hierarchy_debug = apply_product_hierarchy(
        working,
        hierarchy_response,
    )
    warnings.extend(hierarchy_warnings)
    debug["hierarchy"] = hierarchy_debug
    component_indexes = {
        int(item["positionIndex"])
        for item in hierarchy_debug.get("components", [])
        if isinstance(item, dict) and item.get("positionIndex") is not None
    }
    remaining_original_indexes = [
        index for index in range(1, len(working) + 1) if index not in component_indexes
    ]
    for index, updated_position in zip(remaining_original_indexes, hierarchy_positions):
        working[index - 1] = updated_position

    removed_indexes = set(component_indexes)
    debug["componentCount"] = len(component_indexes)
    for index, assignment in assignments.items():
        if assignment.role != "component":
            continue
        if index not in component_indexes:
            require_review(
                index,
                "Компонент не исключён: недостаточно подтверждён контекст комплектности",
            )

    for index, position in enumerate(working, start=1):
        if index in removed_indexes:
            continue
        assignment = assignments.get(index)
        if assignment is None:
            continue
        if assignment.role == "ambiguous":
            require_review(index, assignment.rationale or "Роль позиции неоднозначна")
            continue
        # Equal titles can be independent rows in one source table.  A duplicate
        # from a distinct table/file is processed below only after deterministic
        # confirmation of a shared model, article, or close name.
        if assignment.role == "duplicate" and not _duplicate_source_scope(
            working[assignment.duplicateOf - 1]
            if assignment.duplicateOf and assignment.duplicateOf < index
            else None,
            position,
        ):
            continue
        if assignment.role == "purchase_item":
            if assignment.confidence < AUDIT_REVIEW_CONFIDENCE:
                require_review(index, "Низкая уверенность, что строка является товаром")
            source_issue = _structured_source_issue(position)
            if source_issue:
                require_review(index, source_issue)
            continue
        if assignment.role in _NON_PRODUCT_ROLES:
            if assignment.confidence >= AUDIT_ACTION_CONFIDENCE:
                removed_indexes.add(index)
                debug["rejectedPositions"].append(
                    {
                        "positionIndex": index,
                        "product": position.product,
                        "role": assignment.role,
                        "confidence": assignment.confidence,
                        "rationale": assignment.rationale,
                        "sourceReference": (
                            position.sourceReference.model_dump()
                            if position.sourceReference is not None
                            else None
                        ),
                    }
                )
                warnings.append(
                    "Исключена строка, не являющаяся товаром: "
                    f"{position.product[:200]} ({assignment.role})."
                )
            else:
                require_review(
                    index,
                    f"Недостаточная уверенность для исключения роли {assignment.role}",
                )
            continue
        if assignment.role == "duplicate":
            target_index = assignment.duplicateOf
            valid_target = (
                target_index is not None
                and 1 <= target_index < index
                and target_index not in removed_indexes
            )
            if (
                assignment.confidence >= AUDIT_ACTION_CONFIDENCE
                and valid_target
                and _duplicate_supported(working[target_index - 1], position)
            ):
                working[target_index - 1] = _merge_duplicate(
                    working[target_index - 1],
                    position,
                )
                removed_indexes.add(index)
                debug["duplicates"].append(
                    {
                        "positionIndex": index,
                        "duplicateOf": target_index,
                        "product": position.product,
                        "confidence": assignment.confidence,
                        "rationale": assignment.rationale,
                    }
                )
                warnings.append(
                    "Объединён смысловой дубль товарной позиции: "
                    f"{position.product[:200]} -> позиция {target_index}."
                )
            else:
                reason = "Смысловой дубль не подтверждён детерминированным сравнением"
                if valid_target and not _quantity_compatible(working[target_index - 1], position):
                    reason = "Похожие позиции имеют конфликтующие количества"
                require_review(index, reason)

    validated = [
        position
        for index, position in enumerate(working, start=1)
        if index not in removed_indexes
    ]
    if not validated:
        require_review(1, "Аудит исключил все позиции; требуется проверить извлечение товаров")
        warnings.append(
            "Аудит товарных кандидатов исключил все позиции; ложные строки не переданы "
            "в поиск по каталогу и расчёт покрытия."
        )

    debug.update(
        {
            "applied": bool(removed_indexes),
            "requiresManualReview": bool(unresolved),
            "validatedPositionCount": len(validated),
            "rejectedPositionCount": len(debug["rejectedPositions"]),
            "duplicateCount": len(debug["duplicates"]),
            "unresolved": unresolved,
        }
    )
    if unresolved:
        warnings.append(
            "Аудит товарных позиций оставил неразрешённые случаи; "
            "они сохранены в диагностике, расчёт покрытия продолжен."
        )
    return validated, list(dict.fromkeys(warnings)), debug


def _spreadsheet_candidate_payload(position: TenderPosition) -> dict[str, Any]:
    return {
        "candidateId": position.candidateId,
        "product": position.product,
        "productQuery": position.productQuery,
        "quantity": position.quantity,
        "unit": position.unit,
        "sourceReference": (
            position.sourceReference.model_dump()
            if position.sourceReference is not None
            else None
        ),
        "sourceCells": position.sourceCells,
        "evidence": position.evidence[:300],
    }


def _spreadsheet_review_batches(
    settings: Any,
    positions: list[TenderPosition],
) -> list[list[TenderPosition]]:
    max_rows = max(1, int(getattr(settings, "spreadsheet_candidate_review_max_rows", 40)))
    max_chars = max(1_000, int(getattr(settings, "spreadsheet_candidate_review_max_chars", 24_000)))
    batches: list[list[TenderPosition]] = []
    current: list[TenderPosition] = []
    current_chars = 0
    for position in positions:
        candidate_chars = len(str(_spreadsheet_candidate_payload(position)))
        if current and (len(current) >= max_rows or current_chars + candidate_chars > max_chars):
            batches.append(current)
            current = []
            current_chars = 0
        current.append(position)
        current_chars += candidate_chars
    if current:
        batches.append(current)
    return batches


def apply_spreadsheet_candidate_review(
    positions: list[TenderPosition],
    response: SpreadsheetCandidateReviewResponse,
) -> tuple[list[TenderPosition], list[str], dict[str, Any]]:
    warnings = list(response.warnings)
    debug: dict[str, Any] = {
        "reviewRequested": bool(positions),
        "applied": False,
        "originalPositionCount": len(positions),
        "validatedPositionCount": len(positions),
        "removedCount": 0,
        "correctedCount": 0,
        "newCount": 0,
        "unresolved": [],
        "decisions": [],
    }
    by_id = {position.candidateId: index for index, position in enumerate(positions) if position.candidateId}
    decisions = {}
    for decision in response.decisions:
        if not decision.candidateId:
            continue
        decisions[decision.candidateId] = decision
        debug["decisions"].append(decision.model_dump())

    result: list[TenderPosition] = []
    removed_ids: set[str] = set()
    for position in positions:
        decision = decisions.get(position.candidateId)
        if decision is None:
            result.append(position)
            debug["unresolved"].append(
                {
                    "candidateId": position.candidateId,
                    "product": position.product,
                    "reason": "LLM review did not return a decision for candidateId",
                }
            )
            continue
        if decision.decision == "REMOVE":
            target_ok = not decision.duplicateOfCandidateId or decision.duplicateOfCandidateId in by_id
            duplicate_index = by_id.get(decision.duplicateOfCandidateId or "")
            duplicate_confirmed = (
                duplicate_index is not None
                and _duplicate_supported(positions[duplicate_index], position)
            )
            safe_non_product = (
                _deterministic_non_product_role(position.product) is not None
                or bool(re.fullmatch(r"\s*\d+(?:[.,]\d+)?\s*", position.product or ""))
            )
            if (
                decision.confidence >= AUDIT_ACTION_CONFIDENCE
                and target_ok
                and (not _is_structured_table_position(position) or duplicate_confirmed or safe_non_product)
            ):
                removed_ids.add(position.candidateId)
                warnings.append(
                    "Excel candidate исключён до Qdrant: "
                    f"{position.product[:200]} ({decision.reason[:200]})."
                )
                continue
            result.append(position)
            debug["unresolved"].append(
                {
                    "candidateId": position.candidateId,
                    "product": position.product,
                    "reason": decision.reason or "Недостаточная уверенность для REMOVE",
                }
            )
            continue
        if decision.decision == "CORRECT" and decision.normalizedProduct and decision.confidence >= AUDIT_REVIEW_CONFIDENCE:
            corrected_name = _clean(decision.normalizedProduct)
            if corrected_name and corrected_name != position.product:
                result.append(
                    position.model_copy(
                        update={
                            "product": corrected_name,
                            "productQuery": corrected_name,
                            "evidence": _clean(
                                " | ".join(
                                    filter(
                                        None,
                                        (
                                            position.evidence,
                                            f"Excel candidate review corrected name: {decision.reason[:300]}",
                                        ),
                                    )
                                )
                            )[:1200],
                        }
                    )
                )
                debug["correctedCount"] += 1
                continue
        result.append(position)

    existing_names = {_identity(position.productQuery or position.product) for position in result}
    for decision in response.decisions:
        if decision.decision != "NEW" or not decision.normalizedProduct:
            continue
        normalized = _clean(decision.normalizedProduct)
        if decision.confidence < AUDIT_ACTION_CONFIDENCE or not normalized:
            debug["unresolved"].append(
                {
                    "candidateId": decision.candidateId,
                    "product": normalized,
                    "reason": decision.reason or "Недостаточная уверенность для NEW",
                }
            )
            continue
        key = _identity(normalized)
        if key and key in existing_names:
            continue
        existing_names.add(key)
        result.append(
            TenderPosition(
                candidateId=f"llm:new:{decision.candidateId}",
                product=normalized,
                productQuery=normalized,
                evidence=decision.reason[:500],
                source="llm_excel_candidate_review",
            )
        )
        debug["newCount"] += 1
        warnings.append(f"LLM обнаружила пропущенную Excel-позицию: {normalized[:200]}.")

    debug["removedCount"] = len(removed_ids)
    debug["validatedPositionCount"] = len(result)
    debug["applied"] = bool(removed_ids or debug["correctedCount"] or debug["newCount"])
    return result, list(dict.fromkeys(warnings)), debug


def review_spreadsheet_candidate_positions(
    llm: LlmClient,
    positions: list[TenderPosition],
) -> tuple[list[TenderPosition], list[str], dict[str, Any]]:
    spreadsheet_positions = [position for position in positions if position.candidateId.startswith("xlsx:")]
    if not spreadsheet_positions:
        return positions, [], {
            "reviewRequested": False,
            "originalPositionCount": len(positions),
            "validatedPositionCount": len(positions),
        }

    max_positions = max(
        1,
        int(getattr(llm.settings, "spreadsheet_llm_max_positions", 500)),
    )
    if len(spreadsheet_positions) > max_positions:
        warning = (
            "Excel candidate review пропущен: "
            f"{len(spreadsheet_positions)} позиций превышают безопасный LLM-лимит "
            f"{max_positions}; deterministic Excel позиции сохранены."
        )
        return positions, [warning], {
            "reviewRequested": False,
            "skipped": "large_spreadsheet_deterministic_fallback",
            "positionLimit": max_positions,
            "originalPositionCount": len(positions),
            "spreadsheetPositionCount": len(spreadsheet_positions),
            "validatedPositionCount": len(positions),
        }

    current_by_id = {position.candidateId: position for position in positions if position.candidateId}
    all_warnings: list[str] = []
    combined_debug: dict[str, Any] = {
        "reviewRequested": True,
        "batchCount": 0,
        "originalPositionCount": len(positions),
        "validatedPositionCount": len(positions),
        "batches": [],
    }
    for batch in _spreadsheet_review_batches(llm.settings, spreadsheet_positions):
        combined_debug["batchCount"] += 1
        response = llm.review_spreadsheet_candidates(batch)
        reviewed_batch, warnings, debug = apply_spreadsheet_candidate_review(batch, response)
        all_warnings.extend(warnings)
        combined_debug["batches"].append(debug)
        batch_ids = {position.candidateId for position in batch}
        for candidate_id in batch_ids:
            current_by_id.pop(candidate_id, None)
        for position in reviewed_batch:
            if position.candidateId:
                current_by_id[position.candidateId] = position

    ordered: list[TenderPosition] = []
    emitted: set[str] = set()
    for position in positions:
        if position.candidateId and position.candidateId in current_by_id:
            ordered.append(current_by_id[position.candidateId])
            emitted.add(position.candidateId)
        elif not position.candidateId:
            ordered.append(position)
    for candidate_id, position in current_by_id.items():
        if candidate_id not in emitted and candidate_id.startswith("llm:new:"):
            ordered.append(position)

    combined_debug["validatedPositionCount"] = len(ordered)
    combined_debug["applied"] = any(batch.get("applied") for batch in combined_debug["batches"])
    return ordered, list(dict.fromkeys(all_warnings)), combined_debug


def validate_product_candidates(
    llm: LlmClient,
    positions: list[TenderPosition],
) -> tuple[list[TenderPosition], list[str], dict[str, Any]]:
    debug = _base_debug(len(positions))
    if not positions:
        return [], [], debug

    retained: list[TenderPosition] = []
    deterministic_rejections: list[dict[str, Any]] = []
    for index, position in enumerate(positions, start=1):
        position = _sanitize_catalog_candidate(position)
        rejected_role = _deterministic_non_product_role(position.product)
        if rejected_role:
            deterministic_rejections.append(
                {
                    "positionIndex": index,
                    "product": position.product,
                    "role": rejected_role,
                    "confidence": 1.0,
                    "rationale": (
                        "Заголовок, характеристика или служебная ячейка, "
                        "а не наименование товара"
                    ),
                }
            )
        else:
            retained.append(position)

    warnings = [
        f"Исключена служебная строка, не являющаяся товаром: {item['product'][:200]}."
        for item in deterministic_rejections
    ]
    if not retained:
        debug.update(
            {
                "applied": bool(deterministic_rejections),
                "requiresManualReview": True,
                "validatedPositionCount": 0,
                "rejectedPositions": deterministic_rejections,
                "rejectedPositionCount": len(deterministic_rejections),
                "unresolved": [
                    {
                        "positionIndex": 1,
                        "product": positions[0].product,
                        "reason": "После детерминированной проверки не осталось товаров",
                    }
                ],
            }
        )
        warnings.append(
            "После детерминированной проверки не осталось товарных позиций; "
            "ложные строки не переданы в поиск по каталогу и расчёт покрытия."
        )
        return [], warnings, debug

    audit_settings = getattr(llm, "settings", None)
    batch_size = max(
        1,
        min(
            200,
            int(getattr(audit_settings, "product_candidate_audit_batch_size", 200)),
        ),
    )
    audit_batches = [
        retained[start : start + batch_size]
        for start in range(0, len(retained), batch_size)
    ]
    validated: list[TenderPosition] = []
    audit_warnings: list[str] = []
    audit_debug = _base_debug(len(retained))
    audit_debug["batchSize"] = batch_size
    audit_debug["batchCount"] = len(audit_batches)
    audit_debug["batches"] = []
    for batch_number, batch in enumerate(audit_batches):
        response = llm.audit_product_candidates(batch)
        batch_validated, batch_warnings, batch_debug = apply_product_candidate_audit(
            batch,
            response,
        )
        start_index = batch_number * batch_size
        shifted_debug = _offset_candidate_audit_debug(batch_debug, start_index)
        audit_debug["batches"].append(
            {
                "startPositionIndex": start_index + 1,
                "endPositionIndex": start_index + len(batch),
                "debug": shifted_debug,
            }
        )
        _merge_candidate_audit_debug(audit_debug, shifted_debug)
        validated.extend(batch_validated)
        audit_warnings.extend(batch_warnings)

    audit_debug["rejectedPositions"] = (
        deterministic_rejections + audit_debug["rejectedPositions"]
    )
    audit_debug["rejectedPositionCount"] = len(audit_debug["rejectedPositions"])
    audit_debug["applied"] = audit_debug["applied"] or bool(deterministic_rejections)
    audit_debug["originalPositionCount"] = len(positions)
    return validated, list(dict.fromkeys(warnings + audit_warnings)), audit_debug


def _offset_candidate_audit_debug(debug: dict[str, Any], offset: int) -> dict[str, Any]:
    """Translate batch-local audit indexes back to indexes of the whole tender."""
    if not offset:
        return copy.deepcopy(debug)
    index_keys = {
        "positionIndex",
        "duplicateOf",
        "parentPositionIndex",
        "sameSourcePositionIndexes",
    }

    def visit(value: Any, key: str | None = None) -> Any:
        if isinstance(value, dict):
            return {
                item_key: visit(item_value, item_key)
                for item_key, item_value in value.items()
            }
        if isinstance(value, list):
            if key == "sameSourcePositionIndexes":
                return [item + offset if isinstance(item, int) else item for item in value]
            return [visit(item) for item in value]
        if key in index_keys and isinstance(value, int):
            return value + offset
        return value

    return visit(debug)


def _merge_candidate_audit_debug(target: dict[str, Any], batch: dict[str, Any]) -> None:
    """Keep the historical top-level debug contract while retaining batch detail."""
    target["applied"] = bool(target["applied"] or batch.get("applied"))
    target["requiresManualReview"] = bool(
        target["requiresManualReview"] or batch.get("requiresManualReview")
    )
    for key in ("rejectedPositions", "duplicates", "unresolved", "assignments"):
        target[key].extend(batch.get(key, []))
    target["componentCount"] += int(batch.get("componentCount") or 0)
    reconciliation = target["reconciliation"]
    batch_reconciliation = batch.get("reconciliation") or {}
    reconciliation["factCount"] += int(batch_reconciliation.get("factCount") or 0)
    for key in (
        "facts",
        "decisions",
        "confirmedFactIds",
        "conflicts",
        "unconfirmedFactIds",
    ):
        reconciliation[key].extend(batch_reconciliation.get(key, []))
    target["validatedPositionCount"] += int(
        batch.get("validatedPositionCount") or 0
    ) - int(batch.get("originalPositionCount") or 0)
    target["rejectedPositionCount"] = len(target["rejectedPositions"])
    target["duplicateCount"] = len(target["duplicates"])


def _same_original_match_position(left: ProductMatchItem, right: ProductMatchItem) -> bool:
    if left.positionKey and right.positionKey and left.positionKey == right.positionKey:
        return True
    left_reference = left.sourceReference
    right_reference = right.sourceReference
    if left_reference is None or right_reference is None:
        return False
    left_file = _identity(left_reference.fileName)
    right_file = _identity(right_reference.fileName)
    left_container = _identity(left_reference.sheet or left_reference.table)
    right_container = _identity(right_reference.sheet or right_reference.table)
    return bool(
        left_file
        and left_file == right_file
        and left_container
        and left_container == right_container
        and left_reference.row is not None
        and left_reference.row == right_reference.row
        and _identity(left_reference.productColumn)
        == _identity(right_reference.productColumn)
    )


def apply_final_product_integrity_audit(
    match_items: list[ProductMatchItem],
    response: FinalProductIntegrityResponse,
) -> tuple[list[ProductMatchItem], list[str], dict[str, Any]]:
    assignments: dict[int, Any] = {}
    repeated_assignments: set[int] = set()
    for assignment in response.assignments:
        if not 1 <= assignment.positionIndex <= len(match_items):
            continue
        if assignment.positionIndex in assignments:
            repeated_assignments.add(assignment.positionIndex)
            continue
        assignments[assignment.positionIndex] = assignment

    removed: set[int] = set()
    rejected: list[dict[str, Any]] = []
    duplicates: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    warnings = list(response.warnings)

    def require_review(index: int, reason: str) -> None:
        unresolved.append(
            {
                "positionIndex": index,
                "product": match_items[index - 1].product,
                "reason": reason,
            }
        )

    for index, item in enumerate(match_items, start=1):
        assignment = assignments.get(index)
        if assignment is None:
            require_review(index, "Final integrity audit returned no decision")
            continue
        if index in repeated_assignments:
            require_review(index, "Final integrity audit returned multiple decisions")
            continue
        if assignment.decision == "keep":
            continue
        if assignment.decision == "ambiguous":
            require_review(index, assignment.rationale or "Ambiguous final report row")
            continue
        if assignment.confidence < AUDIT_ACTION_CONFIDENCE:
            require_review(
                index,
                assignment.rationale or "Insufficient confidence for final row removal",
            )
            continue
        if assignment.decision == "non_product":
            removed.add(index)
            rejected.append(
                {
                    "positionIndex": index,
                    "product": item.product,
                    "confidence": assignment.confidence,
                    "rationale": assignment.rationale,
                }
            )
            warnings.append(
                f"Final report validation removed a non-product row: {item.product[:200]}."
            )
            continue
        target_index = assignment.duplicateOf
        target_is_valid = (
            target_index is not None
            and 1 <= target_index < index
            and target_index not in removed
        )
        if (
            assignment.decision == "duplicate"
            and target_is_valid
            and _same_original_match_position(match_items[target_index - 1], item)
        ):
            removed.add(index)
            duplicates.append(
                {
                    "positionIndex": index,
                    "duplicateOf": target_index,
                    "product": item.product,
                    "confidence": assignment.confidence,
                    "rationale": assignment.rationale,
                }
            )
            warnings.append(
                "Final report validation removed a row duplicated from the same source position: "
                f"{item.product[:200]} -> position {target_index}."
            )
        else:
            require_review(
                index,
                "LLM duplicate decision was not confirmed by positionKey or source coordinates",
            )

    if match_items and len(removed) == len(match_items):
        warnings.append(
            "Final integrity audit attempted to remove every product row; all rows were retained for safety."
        )
        removed.clear()
        rejected.clear()
        duplicates.clear()
        require_review(1, "Final integrity audit attempted to remove every product row")

    validated = [
        item
        for index, item in enumerate(match_items, start=1)
        if index not in removed
    ]
    debug = {
        "reviewRequested": bool(match_items),
        "applied": bool(removed),
        "requiresManualReview": bool(unresolved),
        "originalPositionCount": len(match_items),
        "validatedPositionCount": len(validated),
        "rejectedPositionCount": len(rejected),
        "duplicateCount": len(duplicates),
        "rejectedPositions": rejected,
        "duplicates": duplicates,
        "unresolved": unresolved,
        "assignments": [
            assignment.model_dump(mode="json")
            for assignment in assignments.values()
        ],
    }
    return validated, list(dict.fromkeys(warnings)), debug


def validate_final_product_matches(
    llm: LlmClient,
    match_items: list[ProductMatchItem],
) -> tuple[list[ProductMatchItem], list[str], dict[str, Any]]:
    if not match_items:
        return [], [], _empty_final_product_audit_debug()

    audit_settings = getattr(llm, "settings", None)
    batch_size = max(
        1,
        min(
            200,
            int(getattr(audit_settings, "product_candidate_audit_batch_size", 200)),
        ),
    )
    batches = [
        match_items[start : start + batch_size]
        for start in range(0, len(match_items), batch_size)
    ]
    validated: list[ProductMatchItem] = []
    warnings: list[str] = []
    debug = _empty_final_product_audit_debug()
    debug.update(
        {
            "reviewRequested": True,
            "originalPositionCount": len(match_items),
            "validatedPositionCount": len(match_items),
            "batchSize": batch_size,
            "batchCount": len(batches),
            "batches": [],
        }
    )
    for batch_number, batch in enumerate(batches):
        response = llm.validate_final_product_matches(batch)
        batch_validated, batch_warnings, batch_debug = apply_final_product_integrity_audit(
            batch,
            response,
        )
        offset = batch_number * batch_size
        shifted_debug = _offset_candidate_audit_debug(batch_debug, offset)
        debug["batches"].append(
            {
                "startPositionIndex": offset + 1,
                "endPositionIndex": offset + len(batch),
                "debug": shifted_debug,
            }
        )
        _merge_final_product_audit_debug(debug, shifted_debug)
        validated.extend(batch_validated)
        warnings.extend(batch_warnings)
    return validated, list(dict.fromkeys(warnings)), debug


def _empty_final_product_audit_debug() -> dict[str, Any]:
    return {
        "reviewRequested": False,
        "applied": False,
        "requiresManualReview": False,
        "originalPositionCount": 0,
        "validatedPositionCount": 0,
        "rejectedPositionCount": 0,
        "duplicateCount": 0,
        "rejectedPositions": [],
        "duplicates": [],
        "unresolved": [],
        "assignments": [],
    }


def _merge_final_product_audit_debug(target: dict[str, Any], batch: dict[str, Any]) -> None:
    target["applied"] = bool(target["applied"] or batch.get("applied"))
    target["requiresManualReview"] = bool(
        target["requiresManualReview"] or batch.get("requiresManualReview")
    )
    for key in ("rejectedPositions", "duplicates", "unresolved", "assignments"):
        target[key].extend(batch.get(key, []))
    target["validatedPositionCount"] += int(
        batch.get("validatedPositionCount") or 0
    ) - int(batch.get("originalPositionCount") or 0)
    target["rejectedPositionCount"] = len(target["rejectedPositions"])
    target["duplicateCount"] = len(target["duplicates"])
