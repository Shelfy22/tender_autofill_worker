from app.models import DecisionReason, LlmDecision, NormalizedJob
from app.services.decision import (
    CONSIGNMENT_REASON,
    COVERAGE_REASON,
    DELIVERY_DEADLINE_REASON,
    DOCUMENTATION_REASON,
    HIGH_VOLTAGE_REASON,
    MARKET_RESEARCH_REASON,
    ORGANIZER_CANCELLATION_REASON,
    PAYMENT_DEPENDENCY_REASON,
    PAYMENT_DELAY_REASON,
    PRICE_REASON,
    REPAIR_KIT_REASON,
    REMOTE_TERRITORY_REASON,
    REMOTE_TERRITORY_REVIEW_REASON,
    SUPPLY_WORK_REASON,
    HardReason,
    apply_final_decision,
    build_decision_prompt,
    calculate_hard_reasons,
)


def _reason_names(reasons: list[HardReason]) -> set[str]:
    return {item.reason for item in reasons}


def job(remaining_days: float | None = 5, report_id: int = 1) -> NormalizedJob:
    return NormalizedJob(
        job_record_key="daily:b:1:1",
        batch_id="b",
        report_id=report_id,
        seldon_id="1",
        remaining_days=remaining_days,
        report_fields={},
        seldon_purchase={},
    )


def product_check(**overrides: object) -> dict[str, object]:
    value: dict[str, object] = {
        "hardReject": False,
        "coveragePercent": 100.0,
        "coverageApproved": True,
        "supplyValueHardReject": False,
        "supplyValueThresholdApplicable": False,
        "priceEvaluationComplete": False,
        "supplyTotalPriceRub": 0,
        "summary": "Покрытие 100%",
        "statusNoteSummary": "Покрытие 100%",
    }
    value.update(overrides)
    return value


def test_conditional_mounting_heading_is_not_supply_with_works() -> None:
    text = (
        "Требования по сопутствующему монтажу "
        "(если монтаж осуществляется поставщиком). Дополнительные требования не указаны."
    )

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert SUPPLY_WORK_REASON not in _reason_names(reasons)


def test_optional_advance_cap_is_not_payment_dependency() -> None:
    text = (
        "Авансирование может быть предусмотрено по соглашению сторон. "
        "Размер аванса не более суммы, полученной от Госзаказчика."
    )

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert PAYMENT_DEPENDENCY_REASON not in _reason_names(reasons)


def test_direct_payment_after_state_customer_is_rejected() -> None:
    text = (
        "Оплата поставленного товара производится только после получения денежных "
        "средств от Госзаказчика."
    )

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert PAYMENT_DEPENDENCY_REASON in _reason_names(reasons)


def test_participant_refusal_from_postqualification_is_not_organizer_cancellation() -> None:
    text = "Участник отказался от проведения постквалификации и дальнейшего участия."

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert ORGANIZER_CANCELLATION_REASON not in _reason_names(reasons)


def test_standard_cancellation_right_is_not_organizer_cancellation() -> None:
    texts = [
        'Заказчик вправе отменить его проведение до наступления даты и времени окончания срока подачи заявок.',
        'В случае отказа заказчика от проведения закупки участники не вправе требовать возмещения убытков.',
    ]

    for text in texts:
        reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)
        assert ORGANIZER_CANCELLATION_REASON not in _reason_names(reasons)


def test_standard_cancellation_section_heading_is_not_organizer_cancellation() -> None:
    text = (
        "9. Отказ заказчика от проведения закупки. "
        "9.1. Заказчик, разместивший извещение о проведении закупки, "
        "вправе отказаться от ее проведения до наступления даты и времени "
        "окончания срока подачи заявок на участие в закупке. "
        "9.2. Извещение об отказе от проведения закупки размещается "
        "организатором в день принятия соответствующего решения."
    )

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert ORGANIZER_CANCELLATION_REASON not in _reason_names(reasons)


def test_explicit_procurement_cancellation_is_detected() -> None:
    text = "Организатор отказался от проведения закупки."

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert ORGANIZER_CANCELLATION_REASON in _reason_names(reasons)


def test_short_procurement_cancelled_phrase_is_detected() -> None:
    text = 'Закупка отменена.'

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert ORGANIZER_CANCELLATION_REASON in _reason_names(reasons)


def test_substation_voltage_in_housing_module_name_is_not_product_voltage() -> None:
    check = product_check(
        details=[
            {
                "positionIndex": 1,
                "sourceProduct": "Жилой модуль для ПС 500/330/220 кВ",
                "productQuery": "Модульное здание для подстанции 500 кВ",
                "sourceRequirements": "",
                "sourceEvidence": "",
            }
        ]
    )

    reasons, checks = calculate_hard_reasons(job(), {}, check, "")

    assert HIGH_VOLTAGE_REASON not in _reason_names(reasons)
    assert checks["highVoltageCheck"]["triggered"] is False


def test_initial_price_missing_or_zero_does_not_reject() -> None:
    for value in (None, "", 0, "0 руб."):
        reasons, _ = calculate_hard_reasons(
            job(), {"initialPrice": value}, product_check(), ""
        )
        assert PRICE_REASON not in [reason.reason for reason in reasons]


def test_positive_initial_price_below_one_million_rejects() -> None:
    for report_id in (1, 2):
        reasons, _ = calculate_hard_reasons(
            job(report_id=report_id),
            {"initialPrice": "999 999,00 рублей"},
            product_check(),
            "",
        )
        assert PRICE_REASON in [reason.reason for reason in reasons]


def test_commercial_initial_price_does_not_drive_one_million_rule() -> None:
    reasons, checks = calculate_hard_reasons(
        job(report_id=3),
        {"initialPrice": "100 000,00 рублей"},
        product_check(),
        "",
    )

    assert PRICE_REASON not in [reason.reason for reason in reasons]
    assert checks["priceThresholdCheck"]["mode"] == "calculated_qdrant_price_times_quantity"


def test_calculated_supply_price_reject_requires_complete_evaluation() -> None:
    complete, _ = calculate_hard_reasons(
        job(report_id=3),
        {"initialPrice": 0},
        product_check(
            supplyValueHardReject=True,
            supplyValueThresholdApplicable=True,
            priceEvaluationComplete=True,
            supplyTotalPriceRub=999_999,
        ),
        "",
    )
    incomplete, _ = calculate_hard_reasons(
        job(report_id=3),
        {"initialPrice": 0},
        product_check(
            supplyValueHardReject=False,
            supplyValueThresholdApplicable=False,
            priceEvaluationComplete=False,
            supplyTotalPriceRub=10,
        ),
        "",
    )
    assert PRICE_REASON in [reason.reason for reason in complete]
    assert PRICE_REASON not in [reason.reason for reason in incomplete]


def test_calculated_supply_price_is_informational_for_223_and_44() -> None:
    calculated_below_threshold = product_check(
        supplyValueHardReject=True,
        supplyValueThresholdApplicable=True,
        priceEvaluationComplete=True,
        supplyTotalPriceRub=13_830.33,
    )

    for report_id in (1, 2):
        reasons, checks = calculate_hard_reasons(
            job(report_id=report_id),
            {"initialPrice": "2 000 000 рублей"},
            calculated_below_threshold,
            "",
        )
        assert PRICE_REASON not in [reason.reason for reason in reasons]
        assert checks["priceThresholdCheck"]["mode"] == "initial_price_only"
        assert checks["priceThresholdCheck"]["calculatedValueInformationalOnly"] is True


def test_expertise_mounting_costs_are_not_supply_with_work() -> None:
    text = (
        "Оплата услуг эксперта, экспертной организации, а также всех расходов, "
        "в том числе связанных с транспортировкой, монтажом (демонтажем) Товара "
        "для экспертизы, осуществляется Поставщиком."
    )

    reasons, _ = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=2),
        text,
    )

    assert SUPPLY_WORK_REASON not in [reason.reason for reason in reasons]


def test_direct_supplier_mounting_obligation_is_supply_with_work() -> None:
    text = "Поставщик обязан выполнить монтаж и пусконаладочные работы на объекте заказчика."

    reasons, _ = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=2),
        text,
    )

    matching = [reason for reason in reasons if reason.reason == SUPPLY_WORK_REASON]
    assert len(matching) == 1
    assert "Поставщик обязан выполнить монтаж" in matching[0].evidence


def test_mounting_cost_or_documentation_is_not_supply_with_work() -> None:
    false_contexts = (
        "Начальная цена включает расходы на монтаж и установку оборудования.",
        "Поставщик передает заказчику руководство и документацию по монтажу оборудования.",
        "Поставщик обязан предоставить инструкцию по монтажу оборудования.",
        "Поставщик должен предоставить документацию по наладке и пуску оборудования.",
        (
            "По всем видам оборудования Поставщик должен предоставить полный комплект "
            "технической и эксплуатационной документации на русском языке по монтажу, "
            "наладке, пуску, сдаче в эксплуатацию, обеспечению правильной и безопасной "
            "эксплуатации, технического обслуживания поставляемого оборудования."
        ),
        "В комплект поставки входит руководство по монтажу и пусконаладке.",
    )

    for text in false_contexts:
        reasons, _ = calculate_hard_reasons(
            job(),
            {"initialPrice": 2_000_000},
            product_check(total=1),
            text,
        )
        assert SUPPLY_WORK_REASON not in [reason.reason for reason in reasons]


def test_mounting_components_and_connection_cables_are_not_supply_with_work() -> None:
    text = (
        "Поставщик обязан выполнить поставку оборудования, включая монтажные комплекты "
        "для стоек 19 дюймов, направляющие для монтажа в стойку и кабели питания "
        "для подключения блоков питания."
    )

    reasons, _ = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=1),
        text,
    )

    assert SUPPLY_WORK_REASON not in [reason.reason for reason in reasons]


def test_direct_mounting_duty_remains_supply_with_work_with_mounting_kit() -> None:
    text = (
        "В состав поставки входит монтажный комплект. Поставщик обязан выполнить "
        "монтаж оборудования на объекте заказчика."
    )

    reasons, _ = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=1),
        text,
    )

    assert SUPPLY_WORK_REASON in [reason.reason for reason in reasons]


def test_generic_subject_phrase_without_supplier_duty_is_not_supply_with_work() -> None:
    text = (
        "\u0412 \u0442\u0438\u043f\u043e\u0432\u044b\u0445 \u0443\u0441\u043b\u043e\u0432\u0438\u044f\u0445 \u043f\u0440\u0435\u0434\u043c\u0435\u0442 \u043f\u043e\u0441\u0442\u0430\u0432\u043a\u0438 \u043c\u043e\u0436\u0435\u0442 \u0432\u043a\u043b\u044e\u0447\u0430\u0442\u044c \u043c\u043e\u043d\u0442\u0430\u0436 \u0438 \u043f\u0443\u0441\u043a\u043e\u043d\u0430\u043b\u0430\u0434\u043a\u0443. "
        "\u041f\u0440\u0435\u0434\u043c\u0435\u0442 \u043d\u0430\u0441\u0442\u043e\u044f\u0449\u0435\u0439 \u0437\u0430\u043a\u0443\u043f\u043a\u0438 — \u043f\u043e\u0441\u0442\u0430\u0432\u043a\u0430 \u043a\u043e\u043c\u043c\u0443\u0442\u0430\u0442\u043e\u0440\u043e\u0432."
    )

    reasons, _ = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=1),
        text,
    )

    assert SUPPLY_WORK_REASON not in [reason.reason for reason in reasons]


def test_documentation_does_not_hide_separate_direct_work_obligation() -> None:
    text = (
        "Поставщик обязан выполнить шефмонтаж и пусконаладочные работы на объекте. "
        "После выполнения работ поставщик передает руководство по монтажу."
    )

    reasons, _ = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=1),
        text,
    )

    assert SUPPLY_WORK_REASON in [reason.reason for reason in reasons]


def test_acceptance_remedy_storage_is_not_consignment() -> None:
    false_contexts = (
        "Товар, от которого Покупатель отказался, принимается на ответственное хранение. "
        "Поставщик обязан вывезти Товар своими силами.",
        "Возврат или замена товара осуществляется за счет Поставщика. Расходы Покупателя "
        "на ответственное хранение подлежат возмещению Поставщиком.",
        "При поступлении Товара без сопроводительных документов Товар принимается на "
        "ответственное хранение до момента поступления документов.",
        "На время внешней экспертизы качества товар помещается на временное ответственное "
        "хранение до получения экспертного заключения.",
    )

    for text in false_contexts:
        reasons, checks = calculate_hard_reasons(
            job(),
            {"initialPrice": 2_000_000},
            product_check(total=1),
            text,
        )
        assert CONSIGNMENT_REASON not in [item.reason for item in reasons], text
        assert checks["consignmentCheck"]["triggered"] is False


def test_direct_consignment_storage_triggers_reason() -> None:
    text = (
        "Товар передается на консигнацию и размещается на консигнационном складе "
        "Покупателя за счет Поставщика до реализации."
    )

    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=1),
        text,
    )

    matching = [item for item in reasons if item.reason == CONSIGNMENT_REASON]
    assert len(matching) == 1
    assert "консигнационном складе" in matching[0].evidence
    assert checks["consignmentCheck"]["triggered"] is True


def test_llm_cannot_reintroduce_storage_after_missing_documents_as_consignment() -> None:
    evidence = (
        "При поступлении товара без документов товар принимается на ответственное "
        "хранение до момента поступления документов за счет Поставщика."
    )
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=CONSIGNMENT_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=CONSIGNMENT_REASON,
                    evidence=evidence,
                    confidence="high",
                )
            ],
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["llmReasonCandidates"] == []


def test_nuclear_safety_class_3n_for_supplied_valve_triggers_atomic_acceptance() -> None:
    text = (
        "Поставка клапана запорного сильфонного. Класс безопасности по НП-001-15 — 3Н. "
        "Клапан относится к элементам, влияющим на безопасность объектов использования атомной энергии."
    )

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert "Номенклатура. Атомная приемка" in _reason_names(reasons)


def test_reverse_nuclear_safety_class_notation_triggers_atomic_acceptance() -> None:
    reasons, _ = calculate_hard_reasons(
        job(),
        {},
        product_check(),
        "Закупается регулирующий клапан, 2 класс безопасности.",
    )

    assert "Номенклатура. Атомная приемка" in _reason_names(reasons)


def test_all_supported_nuclear_safety_class_designations_trigger_atomic_acceptance() -> None:
    designations = (
        "1Н",
        "1З",
        "1Л",
        "1О",
        "1У",
        "1Т",
        "2НЗ",
        "2НО",
        "2НЛ",
        "2НУ",
        "2ЗЛ",
        "2НЗЛ",
        "2ЗО",
        "2ЗУ",
        "2ЛО",
        "2ЛУ",
        "2ОУ",
        "3НЗ",
        "3НО",
        "3НУ",
        "3НЛ",
        "3ОУ",
        "3ЗО",
        "3ЗУ",
        "3ЛО",
        "3ОТ",
        "3НТ",
    )

    for designation in designations:
        reasons, _ = calculate_hard_reasons(
            job(),
            {},
            product_check(),
            f"Для поставляемого оборудования установлен класс безопасности {designation} по НП-001-15.",
        )

        assert "Номенклатура. Атомная приемка" in _reason_names(reasons), designation


def test_nuclear_safety_class_4_does_not_trigger_atomic_acceptance() -> None:
    reasons, _ = calculate_hard_reasons(
        job(),
        {},
        product_check(),
        "Класс безопасности по НП-001-15 — 4Н.",
    )

    assert "Номенклатура. Атомная приемка" not in _reason_names(reasons)


def test_general_list_of_safety_classes_does_not_trigger_atomic_acceptance() -> None:
    reasons, _ = calculate_hard_reasons(
        job(),
        {},
        product_check(),
        "Всего выделяют классы безопасности 1, 2, 3 и 4 для различных объектов.",
    )

    assert "Номенклатура. Атомная приемка" not in _reason_names(reasons)


def test_unresolved_product_audit_does_not_create_disabled_coverage_rejection() -> None:
    fields, meta, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(
            total=2,
            coveragePercent=50.0,
            coverageApproved=None,
            hardReject=False,
            coverageDecisionEligible=False,
            validation={
                "requiresManualReview": True,
                "unresolved": [
                    {
                        "positionIndex": 2,
                        "product": "Кабель АВБШв-1 4х120",
                        "reason": "Похожие позиции имеют конфликтующие количества",
                    }
                ],
            },
        ),
        hard_reasons=[HardReason(COVERAGE_REASON, "Покрытие 50%", 5)],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve", confidence="high"),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert "Товарный аудит обнаружил" not in fields["tenderStatusNote"]
    assert "Кабель АВБШв-1 4х120" not in fields["tenderStatusNote"]
    assert meta["tenderStatus"]["source"] == "LLM: решение ИИ"
    assert decision["manualReviewRequired"] is True


def test_hard_reason_calculation_skips_disabled_coverage_rejection() -> None:
    reasons, _ = calculate_hard_reasons(
        job(),
        {},
        product_check(
            total=2,
            coveragePercent=50.0,
            coverageApproved=False,
            hardReject=True,
            validation={
                "requiresManualReview": True,
                "unresolved": [
                    {
                        "positionIndex": 2,
                        "product": "Кабель",
                        "reason": "Конфликтующий дубль",
                    }
                ],
            },
        ),
        "",
    )

    assert COVERAGE_REASON not in _reason_names(reasons)


def test_missing_ipro_is_advisory_for_approved_tender_with_product_review() -> None:
    fields, meta, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(
            total=2,
            coverageDecisionEligible=False,
            validation={
                "requiresManualReview": True,
                "unresolved": [
                    {
                        "positionIndex": 1,
                        "product": "Выключатель",
                        "reason": "Роль позиции неоднозначна",
                    }
                ],
            },
        ),
        hard_reasons=[],
        counterparty_lookup={
            "status": "not_found",
            "reason": "Организация с указанным ИНН в IPro не найдена.",
        },
        llm_decision=LlmDecision(decision="approve", confidence="high"),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert "Товарный аудит обнаружил" not in fields["tenderStatusNote"]
    assert "Выключатель —" not in fields["tenderStatusNote"]
    assert "IPro не найдена" not in fields["tenderStatusNote"]
    assert meta["tenderStatus"]["source"] == "LLM: решение ИИ"
    assert decision["counterpartyRequiresWork"] is True
    assert decision["manualReviewRequired"] is True


def test_product_review_is_advisory_when_tender_is_approved() -> None:
    fields, meta, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(
            total=1,
            coveragePercent=100.0,
            coverageApproved=True,
            hardReject=False,
            coverageDecisionEligible=True,
            validation={
                "requiresManualReview": True,
                "unresolved": [
                    {
                        "positionIndex": 1,
                        "product": "Анализатор FPL1014",
                        "reason": "Низкая уверенность LLM-аудита",
                    }
                ],
            },
        ),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve", confidence="high"),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert "Анализатор FPL1014 — Низкая уверенность" not in fields["tenderStatusNote"]
    assert meta["tenderStatus"]["source"] == "LLM: решение ИИ"
    assert decision["manualReviewRequired"] is True


def test_supply_work_rejection_has_priority_over_ipro_and_product_review() -> None:
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(
            total=2,
            coverageDecisionEligible=False,
            validation={
                "requiresManualReview": True,
                "unresolved": [{"positionIndex": 1, "product": "Выключатель"}],
            },
        ),
        hard_reasons=[],
        counterparty_lookup={
            "status": "not_found",
            "reason": "Организация с указанным ИНН в IPro не найдена.",
        },
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=SUPPLY_WORK_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=SUPPLY_WORK_REASON,
                    evidence="Поставщик обязан выполнить монтаж оборудования.",
                    confidence="high",
                )
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Отказано ИИ"
    assert fields["tenderStatusReason"] == SUPPLY_WORK_REASON
    assert decision["counterpartyAdvisoryOnly"] is True
    assert decision["manualReviewRequired"] is True


def test_required_zip_in_main_product_completeness_triggers_reason() -> None:
    main_product = "Маркер по металлу электроискровой ЭИМ"
    text = (
        f"{main_product}. Комплектность: источник питания — 1 шт.; "
        "ЗИП: сменные наконечники — 3 шт.; предохранитель 2А — 1 шт."
    )
    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(
            total=1,
            details=[
                {
                    "positionIndex": 1,
                    "sourceProduct": main_product,
                    "productQuery": main_product,
                }
            ],
        ),
        text,
    )

    matching = [reason for reason in reasons if reason.reason == REPAIR_KIT_REASON]
    assert len(matching) == 1
    assert "ЗИП" in matching[0].evidence
    assert checks["repairKitCheck"]["triggered"] is True


def test_generator_required_zip_is_detected_outside_extracted_requirements() -> None:
    for capacity in (80, 100):
        product_name = (
            f"Установка электрогенераторная номинальной мощностью {capacity} кВт"
        )
        text = (
            f"{product_name}. Комплект поставки должен включать основной агрегат, "
            "комплект ЗИП для технического обслуживания — 1 комплект."
        )
        reasons, checks = calculate_hard_reasons(
            job(),
            {"initialPrice": 25_097_905},
            product_check(
                total=1,
                details=[
                    {
                        "positionIndex": 1,
                        "sourceProduct": product_name,
                        "productQuery": product_name,
                        "sourceRequirements": f"Номинальная мощность {capacity} кВт",
                    }
                ],
            ),
            text,
        )

        assert REPAIR_KIT_REASON in [reason.reason for reason in reasons]
        assert checks["repairKitCheck"]["triggered"] is True
        assert "ЗИП" in checks["repairKitCheck"]["evidence"]


def test_zip_as_part_of_product_completeness_triggers_repair_kit_reason() -> None:
    text = (
        "Поставка шкафа управления. ЗИП указан как часть комплектности товара "
        "и входит в состав комплекта поставки основного оборудования."
    )

    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(
            total=1,
            details=[
                {
                    "positionIndex": 1,
                    "sourceProduct": "Шкаф управления",
                    "productQuery": "Шкаф управления",
                }
            ],
        ),
        text,
    )

    matching = [reason for reason in reasons if reason.reason == REPAIR_KIT_REASON]
    assert len(matching) == 1
    assert "ЗИП" in matching[0].evidence
    assert "комплектности" in matching[0].evidence
    assert checks["repairKitCheck"]["triggered"] is True


def test_zip_presence_requirement_in_table_triggers_repair_kit_reason() -> None:
    text = (
        "Комплект ЗИП (в том числе, масла, жидкости, материалы и комплектующие "
        "для ТО-1, ТО-2) | наличие | Значение характеристики не может изменяться "
        "участником закупки"
    )

    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=1),
        text,
    )

    matching = [reason for reason in reasons if reason.reason == REPAIR_KIT_REASON]
    assert len(matching) == 1
    assert "ЗИП" in matching[0].evidence
    assert "наличие" in matching[0].evidence
    assert checks["repairKitCheck"]["triggered"] is True


def test_zip_documentation_without_physical_supply_does_not_trigger_reason() -> None:
    text = (
        "Поставщик должен предоставить документацию и руководство по эксплуатации "
        "комплекта ЗИП."
    )
    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=1),
        text,
    )

    assert REPAIR_KIT_REASON not in [reason.reason for reason in reasons]
    assert checks["repairKitCheck"]["triggered"] is False


def test_optional_zip_mention_does_not_trigger_reason() -> None:
    text = (
        "Комплект ЗИП может быть поставлен по отдельному заказу при необходимости "
        "и не входит в комплект поставки оборудования."
    )
    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=1),
        text,
    )

    assert REPAIR_KIT_REASON not in [reason.reason for reason in reasons]
    assert checks["repairKitCheck"]["triggered"] is False


def test_prohibited_or_absent_spare_parts_do_not_trigger_repair_kit_reason() -> None:
    texts = (
        "Комплектность товара предусматривает упаковку. Запрещается поставка Товара "
        "с какими-либо не предусмотренными Договором деталями, запасными частями, "
        "материалами и иными вложениями.",
        "Запасные части не допускаются к поставке. Комплектность предусмотрена договором.",
        "Поставка товара осуществляется без запасных частей. Наличие документов обязательно.",
        "Не предусмотренные договором запасные части запрещено включать в поставку.",
    )

    for text in texts:
        reasons, checks = calculate_hard_reasons(
            job(),
            {"initialPrice": 2_000_000},
            product_check(total=1),
            text,
        )

        assert REPAIR_KIT_REASON not in [reason.reason for reason in reasons], text
        assert checks["repairKitCheck"]["triggered"] is False


def test_okpd_classifier_spare_parts_do_not_trigger_repair_kit_reason() -> None:
    text = (
        "34 | Паяльник 40 Вт | 28.29.70.110 | Оборудование и инструменты для пайки "
        "и их комплектующие (запасные части), не имеющие самостоятельного применения | "
        "Да | Нет\n"
        "35 | Перфоратор | Тип двигателя щеточный. Наличие реверса предусмотрено."
    )

    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(total=2),
        text,
    )

    assert REPAIR_KIT_REASON not in [reason.reason for reason in reasons]
    assert checks["repairKitCheck"]["triggered"] is False


def test_spare_parts_placeholder_in_acceptance_act_form_does_not_trigger_reason() -> None:
    """A blank act template is not evidence that the tender buys spare parts."""
    text = (
        "--- Документ 1 ---\n"
        "fileName: Приложение №4 к ТЗ Акт приема-передачи (форма).docx\n"
        "Комплект поставки включает запасные части, аксессуары и дополнительное оборудование.\n"
        "--- Документ 2 ---\n"
        "fileName: Техническое задание.docx\n"
        "Предмет закупки: вилочный погрузчик."
    )

    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(
            total=1,
            details=[
                {
                    "positionIndex": 1,
                    "sourceProduct": "Вилочный погрузчик",
                    "productQuery": "Вилочный погрузчик",
                }
            ],
        ),
        text,
    )

    assert REPAIR_KIT_REASON not in [reason.reason for reason in reasons]
    assert checks["repairKitCheck"]["triggered"] is False


def test_repair_kit_product_position_triggers_reason() -> None:
    product_name = "Комплект ЗИП для трансформатора ТМГ"
    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(
            total=1,
            details=[
                {
                    "positionIndex": 1,
                    "sourceProduct": product_name,
                    "productQuery": product_name,
                }
            ],
        ),
        "",
    )

    matching = [reason for reason in reasons if reason.reason == REPAIR_KIT_REASON]
    assert len(matching) == 1
    assert product_name in matching[0].evidence
    assert checks["repairKitCheck"]["triggered"] is True


def test_product_made_from_customer_layout_in_requirements_triggers_reason() -> None:
    requirements = (
        "Световой короб должен изготавливаться в соответствии с макетом (эскизом) "
        "Заказчика, включая фигурную резку основания корпуса из АКП."
    )
    reasons, checks = calculate_hard_reasons(
        job(),
        {"initialPrice": 2_000_000},
        product_check(
            total=1,
            details=[
                {
                    "positionIndex": 1,
                    "sourceProduct": "короб э/ф 1-стор. логотип 765x630x60 мм",
                    "productQuery": "короб э/ф 1-стор. логотип 765x630x60 мм",
                    "sourceRequirements": requirements,
                }
            ],
        ),
        requirements,
    )

    matching = [item for item in reasons if item.reason == REPAIR_KIT_REASON]
    assert len(matching) == 1
    assert "Позиция 1, требования" in matching[0].evidence
    assert "макетом (эскизом)" in matching[0].evidence
    assert checks["repairKitCheck"]["triggered"] is True


def test_llm_zip_reason_is_accepted_for_required_main_product_completeness() -> None:
    main_product = "Маркер по металлу электроискровой ЭИМ"
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(
            total=1,
            details=[
                {
                    "positionIndex": 1,
                    "sourceProduct": main_product,
                    "productQuery": main_product,
                }
            ],
        ),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=REPAIR_KIT_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=REPAIR_KIT_REASON,
                    evidence=(
                        "Маркер поставляется в комплекте; ЗИП включает "
                        "сменные наконечники и предохранитель."
                    ),
                    confidence="high",
                )
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Отказано ИИ"
    assert fields["tenderStatusReason"] == REPAIR_KIT_REASON
    assert decision["llmReasonCandidates"][0]["reason"] == REPAIR_KIT_REASON


def test_llm_cannot_reintroduce_zip_from_prohibited_spare_parts() -> None:
    evidence = (
        "Запрещается поставка Товара с какими-либо не предусмотренными Договором "
        "деталями, запасными частями, материалами и иными вложениями."
    )
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=REPAIR_KIT_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=REPAIR_KIT_REASON,
                    evidence=evidence,
                    confidence="high",
                )
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert fields.get("tenderStatusReason") is None
    assert decision["llmReasonCandidates"] == []


def test_llm_can_dismiss_deterministic_zip_reason_after_evidence_review() -> None:
    evidence = (
        "Запрещается поставка Товара с какими-либо не предусмотренными Договором "
        "деталями, запасными частями и иными вложениями."
    )
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[HardReason(REPAIR_KIT_REASON, evidence, 65)],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="approve",
            hardReasonReviews=[
                {
                    "reason": REPAIR_KIT_REASON,
                    "verdict": "dismiss",
                    "rationale": (
                        "Пункт запрещает несогласованные вложения и не требует "
                        "поставки запасных частей."
                    ),
                    "confidence": "high",
                }
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert decision["hardReasons"] == []
    assert decision["dismissedHardReasons"][0]["reason"] == REPAIR_KIT_REASON
    assert "не требует поставки" not in decision["note"]


def test_deterministic_zip_reason_remains_without_explicit_high_confidence_review() -> None:
    evidence = "Комплект ЗИП | наличие | Значение не может изменяться"
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[HardReason(REPAIR_KIT_REASON, evidence, 65)],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve", confidence="high"),
    )

    assert fields["tenderStatus"] == "Отказано ИИ"
    assert decision["hardReasons"][0]["reason"] == REPAIR_KIT_REASON
    assert decision["dismissedHardReasons"] == []


def test_llm_can_dismiss_semantic_consignment_candidate_with_high_confidence() -> None:
    evidence = (
        "Ответственное хранение товара у Покупателя допускается только после отказа "
        "от приемки до устранения недостатков."
    )
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[HardReason(CONSIGNMENT_REASON, evidence, 45)],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="approve",
            hardReasonReviews=[
                {
                    "reason": CONSIGNMENT_REASON,
                    "verdict": "dismiss",
                    "rationale": "Это последствие отказа от приемки, а не плановая консигнация.",
                    "confidence": "high",
                }
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert decision["hardReasons"] == []
    assert decision["dismissedHardReasons"][0]["reason"] == CONSIGNMENT_REASON


def test_llm_sends_ambiguous_semantic_candidate_to_manual_review() -> None:
    evidence = "Товар хранится на складе Покупателя в порядке, определяемом сторонами."
    fields, meta, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[HardReason(CONSIGNMENT_REASON, evidence, 45)],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="approve",
            hardReasonReviews=[
                {
                    "reason": CONSIGNMENT_REASON,
                    "verdict": "manual_review",
                    "rationale": "Неясно, является ли хранение плановым условием поставки.",
                    "confidence": "medium",
                }
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Загружен Seldon"
    assert "tenderStatusReason" not in fields
    assert meta["tenderStatus"]["source"] == "Ручная проверка смыслового условия"
    assert decision["manualReviewRequired"] is True
    assert decision["semanticManualReviewReasons"][0]["reason"] == CONSIGNMENT_REASON


def test_llm_cannot_reintroduce_delivery_deadline_without_validated_date() -> None:
    evidence = "Договор действует по 30.03.2028."
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=DELIVERY_DEADLINE_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=DELIVERY_DEADLINE_REASON,
                    evidence=evidence,
                    confidence="high",
                )
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["llmReasonCandidates"] == []


def test_llm_supply_work_reason_is_suppressed_for_expertise_context() -> None:
    evidence = (
        "Расходы, связанные с транспортировкой, монтажом (демонтажем) товара "
        "для экспертизы, осуществляются поставщиком."
    )
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=2),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=SUPPLY_WORK_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=SUPPLY_WORK_REASON,
                    evidence=evidence,
                    confidence="high",
                )
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["llmReasonCandidates"] == []


def test_llm_supply_work_reason_is_suppressed_for_documentation_only() -> None:
    evidence = (
        "По всем видам оборудования Поставщик должен предоставить полный комплект "
        "технической и эксплуатационной документации на русском языке по монтажу, "
        "наладке, пуску, сдаче в эксплуатацию и техническому обслуживанию."
    )
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=SUPPLY_WORK_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=SUPPLY_WORK_REASON,
                    evidence=evidence,
                    confidence="high",
                )
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["llmReasonCandidates"] == []


def test_llm_cannot_reintroduce_deterministic_one_million_reason() -> None:
    llm_decision = LlmDecision(
        decision="reject",
        primaryReason=PRICE_REASON,
        detectedReasons=[
            DecisionReason(
                reason=PRICE_REASON,
                evidence="Расчётная сумма 13 830,33 руб.",
                confidence="high",
            )
        ],
        note="Сумма ниже порога.",
        confidence="high",
    )

    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=llm_decision,
        report_id=1,
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["llmReasonCandidates"] == []


def test_remaining_days_rule_is_strict() -> None:
    at_three, _ = calculate_hard_reasons(job(3), {}, product_check(), "")
    below_three, _ = calculate_hard_reasons(job(2.99), {}, product_check(), "")
    assert not any("менее 3" in reason.reason for reason in at_three)
    assert any("менее 3" in reason.reason for reason in below_three)


def test_negative_remaining_days_is_preserved_by_rule() -> None:
    reasons, _ = calculate_hard_reasons(job(-1), {}, product_check(), "")
    assert any("менее 3" in reason.reason for reason in reasons)


def test_hard_rejection_has_priority_over_counterparty_work() -> None:
    hard, _ = calculate_hard_reasons(
        job(), {"initialPrice": 100}, product_check(), ""
    )
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(),
        hard_reasons=hard,
        counterparty_lookup={"status": "not_found", "reason": "нет контрагента"},
        llm_decision=LlmDecision(decision="approve"),
    )
    assert fields["tenderStatus"] == "Отказано ИИ"
    assert fields["tenderStatusReason"] == PRICE_REASON
    assert "нет контрагента" not in fields["tenderStatusNote"]
    assert decision["counterpartyRequiresWork"] is True
    assert decision["counterpartyAdvisoryOnly"] is True

    fields, _, _ = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(),
        hard_reasons=hard,
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve"),
    )
    assert fields["tenderStatus"] == "Отказано ИИ"
    assert fields["tenderStatusReason"] == PRICE_REASON


def test_missing_ipro_is_advisory_when_tender_would_otherwise_be_approved() -> None:
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[],
        counterparty_lookup={"status": "not_found", "reason": "ИНН/КПП не найдены в IPro"},
        llm_decision=LlmDecision(decision="approve"),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert "ИНН/КПП не найдены в IPro" not in fields["tenderStatusNote"]
    assert decision["counterpartyRequiresWork"] is True
    assert decision["counterpartyAdvisoryOnly"] is True


def test_llm_rejection_has_priority_over_counterparty_work() -> None:
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[],
        counterparty_lookup={"status": "not_found", "reason": "контрагент отсутствует"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=SUPPLY_WORK_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=SUPPLY_WORK_REASON,
                    evidence="Поставщик обязан выполнить монтаж на объекте заказчика.",
                    confidence="high",
                )
            ],
        ),
    )

    assert fields["tenderStatus"] == "Отказано ИИ"
    assert fields["tenderStatusReason"] == SUPPLY_WORK_REASON
    assert "контрагент отсутствует" not in fields["tenderStatusNote"]
    assert decision["counterpartyAdvisoryOnly"] is True


def test_llm_approve_without_hard_reasons() -> None:
    fields, _, _ = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve", note="Критерии не найдены"),
    )
    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields


def test_seldon_404_is_marked_for_manual_seldon_review() -> None:
    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        product_check(total=1),
        "",
        document_context={
            "apiCode": 404,
            "apiDescription": "По запрошенному идентификатору закупки отсутствует документация",
            "documentsFound": 0,
            "documentationMissing": True,
        },
    )

    assert DOCUMENTATION_REASON in [reason.reason for reason in reasons]
    assert checks["documentationCheck"]["automaticApprovalAllowed"] is False


def test_unavailable_documents_are_loaded_without_rejection_reason() -> None:
    documentation_note = (
        "Seldon выдал ссылки на 2 документ(ов), но пригодный текст документации "
        "не получен. Пустые файлы: specification.xlsx."
    )
    reasons, _ = calculate_hard_reasons(
        job(report_id=3),
        {},
        product_check(total=1),
        "",
        document_context={
            "apiCode": 200,
            "documentsFound": 2,
            "documentationMissing": True,
            "documentationUnavailable": True,
            "documentationNote": documentation_note,
        },
    )

    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=reasons,
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve"),
        report_id=3,
    )

    assert fields["tenderStatus"] == "Загружен Seldon"
    assert "tenderStatusReason" not in fields
    assert "tenderStatusNote" not in fields
    assert decision["reason"] is None
    assert decision["reasonOrigin"] == "documentation_unavailable"


def test_missing_products_or_coverage_cannot_be_approved() -> None:
    empty_check = product_check(total=0, coveragePercent=None)
    reasons, _ = calculate_hard_reasons(job(), {}, empty_check, "")
    assert DOCUMENTATION_REASON in [reason.reason for reason in reasons]

    fields, _, _ = apply_final_decision(
        fields={},
        meta={},
        product_check=empty_check,
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve"),
    )
    assert fields["tenderStatus"] == "Загружен Seldon"
    assert "tenderStatusReason" not in fields


def test_coverage_reason_is_ignored_when_rule_is_disabled() -> None:
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(
            hardReject=True,
            coveragePercent=33.33,
            summary="Покрытие ассортимента 33,33% (2 из 6).",
        ),
        hard_reasons=[HardReason(COVERAGE_REASON, "Покрытие 33,33%", 5)],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve"),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["hardReasons"] == []


def test_non_coverage_hard_reason_has_priority_when_coverage_is_disabled() -> None:
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(
            hardReject=True,
            coveragePercent=33.33,
            summary="Покрытие ассортимента 33,33% (2 из 6).",
        ),
        # Deliberately unsorted: final decision must preserve numeric priorities.
        hard_reasons=[
            HardReason("Коммерческие условия. Поставка в удаленные территории", "Якутия", 40),
            HardReason(COVERAGE_REASON, "Покрытие 33,33%", 5),
            HardReason(PRICE_REASON, "НМЦК: 900 000 руб.", 20),
        ],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve"),
    )

    assert fields["tenderStatusReason"] == PRICE_REASON
    assert f"Основная причина отказа: {PRICE_REASON}." in fields["tenderStatusNote"]
    assert COVERAGE_REASON not in fields["tenderStatusNote"]
    assert "Поставка в удаленные территории — Якутия" in fields["tenderStatusNote"]
    assert [item["reason"] for item in decision["additionalReasons"]] == [
        "Коммерческие условия. Поставка в удаленные территории",
    ]


def test_llm_reason_is_used_when_disabled_coverage_was_the_only_hard_reason() -> None:
    works_reason = SUPPLY_WORK_REASON
    military_reason = "Номенклатура. Военная приемка"
    fields, meta, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(
            hardReject=True,
            coveragePercent=33.33,
            summary="Покрытие ассортимента 33,33% (2 из 6).",
        ),
        hard_reasons=[HardReason(COVERAGE_REASON, "Покрытие 33,33%", 5)],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=works_reason,
            detectedReasons=[
                DecisionReason(
                    reason=works_reason,
                    evidence="Поставщик обязан выполнить монтаж на объекте заказчика",
                    confidence="high",
                ),
                DecisionReason(
                    reason=military_reason,
                    evidence="Приемка продукции проводится военным представительством",
                    confidence="medium",
                ),
            ],
            confidence="high",
        ),
    )

    assert fields["tenderStatusReason"] == works_reason
    assert COVERAGE_REASON not in fields["tenderStatusNote"]
    assert (
        f"{military_reason} — Приемка продукции проводится военным представительством"
        in fields["tenderStatusNote"]
    )
    assert decision["reasonOrigin"] == "llm"
    assert meta["tenderStatusReason"]["source"] == "LLM: классификация причины"


def test_decision_prompt_excludes_disabled_coverage_rejection() -> None:
    prompt = build_decision_prompt(
        fields={},
        hard_reasons=[HardReason(COVERAGE_REASON, "Покрытие 33,33%", 5)],
        checks={},
        product_check=product_check(hardReject=True, coveragePercent=33.33),
        all_text="Документация тендера",
        maximum_text_chars=10_000,
    )

    assert COVERAGE_REASON not in prompt
    assert "обязательно проверь все остальные причины справочника" in prompt
    assert "detectedReasons должен содержать полный список" in prompt
    assert "Не останавливай проверку после анализа товарного ассортимента" in prompt


def test_decision_prompt_distinguishes_supply_work_from_expertise() -> None:
    prompt = build_decision_prompt(
        fields={},
        hard_reasons=[],
        checks={},
        product_check=product_check(total=1),
        all_text="Документация тендера",
        maximum_text_chars=10_000,
    )

    assert "прямой обязанности поставщика" in prompt
    assert "монтаж/демонтаж товара только для экспертизы" in prompt
    assert "предоставить документацию" in prompt
    assert "отрицательным evidence" in prompt
    assert "Не считать консигнацией ответственное/временное хранение" in prompt
    assert "обязательный физический ЗИП" in prompt
    assert "sourceRequirements позиции" in prompt
    assert "входят в комплектность" in prompt
    assert "Не считать обязательным ЗИП" in prompt
    assert "Регион регистрации" in prompt
    assert "Контекст доказательства" in prompt


def test_decision_prompt_uses_document_reason_hits_as_compact_semantic_facts() -> None:
    prompt = build_decision_prompt(
        fields={},
        hard_reasons=[],
        checks={
            "documentReasonHits": [
                {
                    "reason": REPAIR_KIT_REASON,
                    "evidence": "В комплект поставки входит физический ЗИП",
                    "confidence": "high",
                }
            ],
            "documentAnalysisIncomplete": False,
        },
        product_check=product_check(total=1),
        all_text='{"documentAnalysis":{"reasonHits":[{"reason":"ЗИП"}]}}',
        maximum_text_chars=10_000,
    )

    assert "documentReasonHits" in prompt
    assert "В комплект поставки входит физический ЗИП" in prompt
    assert "Текст / structured facts" in prompt
    assert "не требуй повторного чтения raw документации" in prompt
    assert "documentAnalysisIncomplete=true" in prompt


def test_decision_prompt_compacts_large_product_details_without_changing_result() -> None:
    check = product_check(total=2500)
    check["details"] = [
        {"positionIndex": index, "product": f"PRODUCT-{index}"}
        for index in range(1, 2501)
    ]

    prompt = build_decision_prompt(
        fields={},
        hard_reasons=[],
        checks={},
        product_check=check,
        all_text="Compact structured analysis",
        maximum_text_chars=10_000,
    )

    assert "'detailsTotal': 2500" in prompt
    assert "'detailsTruncatedForLlm': True" in prompt
    assert "PRODUCT-40" in prompt
    assert "PRODUCT-41" not in prompt
    assert len(check["details"]) == 2500


def test_decision_prompt_excludes_actual_cost_reason_from_llm_options() -> None:
    prompt = build_decision_prompt(
        fields={"initialPrice": 1_300_000},
        hard_reasons=[],
        checks={},
        product_check=product_check(quantityAdjustedTotalRub=2_000_000),
        all_text="Документация тендера",
        maximum_text_chars=10_000,
        report_id=1,
    )

    assert "Коммерческие условия. НМЦК менее фактической стоимости" not in prompt


def test_all_remote_territories_trigger_deterministic_rejection() -> None:
    territory_texts = [
        "Место поставки: Калининградская область.",
        "Место поставки: Республика Дагестан.",
        "Место поставки: Республика Саха (Якутия).",
    ]

    for text in territory_texts:
        reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)
        assert REMOTE_TERRITORY_REASON in [item.reason for item in reasons]


def test_similar_region_name_does_not_trigger_remote_territory_rule() -> None:
    reasons, _ = calculate_hard_reasons(
        job(),
        {},
        product_check(),
        "Место поставки: Сахалинская область.",
    )

    assert REMOTE_TERRITORY_REASON not in [item.reason for item in reasons]


def test_customer_region_alone_does_not_trigger_remote_territory_rule() -> None:
    text = (
        'Организатор: ПАО "Якутскэнерго". '
        "Регион заказчика/организатора: Республика Саха (Якутия)."
    )

    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        product_check(),
        text,
    )

    assert REMOTE_TERRITORY_REASON not in [item.reason for item in reasons]
    assert checks["remoteTerritoryCheck"]["triggered"] is False


def test_structured_delivery_note_triggers_remote_territory_rule() -> None:
    reasons, checks = calculate_hard_reasons(
        job(),
        {"deliveryNote": "Республика Саха (Якутия), г. Якутск, склад заказчика"},
        product_check(),
        "Организатор зарегистрирован в Москве.",
    )

    matching = [item for item in reasons if item.reason == REMOTE_TERRITORY_REASON]
    assert len(matching) == 1
    assert "deliveryNote" in matching[0].evidence
    assert checks["remoteTerritoryCheck"]["triggered"] is True


def test_remote_territory_among_several_branches_requires_manual_review() -> None:
    text = (
        "Места поставки филиалов: Амурские ЭС, Приморские ЭС, "
        "Хабаровские ЭС и Южно-Якутские ЭС."
    )
    reasons, checks = calculate_hard_reasons(job(), {}, product_check(), text)

    assert REMOTE_TERRITORY_REASON not in _reason_names(reasons)
    assert REMOTE_TERRITORY_REVIEW_REASON in _reason_names(reasons)
    assert checks["remoteTerritoryCheck"]["triggered"] is False
    assert checks["remoteTerritoryCheck"]["requiresManualReview"] is True

    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=reasons,
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(decision="approve", confidence="high"),
    )

    assert fields["tenderStatus"] == "Загружен Seldon"
    assert "tenderStatusReason" not in fields
    assert "филиал в удалённой территории" in fields["tenderStatusNote"]
    assert decision["manualReviewRequired"] is True
    assert decision["manualReviewReasons"][0]["reason"] == REMOTE_TERRITORY_REVIEW_REASON


def test_llm_cannot_reintroduce_remote_reason_from_customer_region() -> None:
    fields, _, decision = apply_final_decision(
        fields={"customerRegion": "Республика Саха (Якутия)"},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=REMOTE_TERRITORY_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=REMOTE_TERRITORY_REASON,
                    evidence=(
                        "Регион деятельности заказчика ПАО Якутскэнерго — "
                        "Республика Саха (Якутия)."
                    ),
                    confidence="high",
                )
            ],
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["llmReasonCandidates"] == []


def test_decision_prompt_lists_all_remote_territories() -> None:
    prompt = build_decision_prompt(
        fields={},
        hard_reasons=[],
        checks={},
        product_check=product_check(),
        all_text="Документация тендера",
        maximum_text_chars=10_000,
    )

    assert "Калининград/Калининградская область" in prompt
    assert "Республика Дагестан" in prompt
    assert "Республика Саха (Якутия)" in prompt


def test_payment_delay_rejects_at_ninety_days_inclusive_when_reenabled(monkeypatch) -> None:
    import app.services.field_policy as field_policy

    monkeypatch.setattr(field_policy, "DISABLED_DECISION_REASONS", frozenset())
    payment_terms = [
        "Оплата будет произведена в течение 90 дней после поставки.",
        "Оплата производится в течение 90 рабочих дней.",
        "Оплата производится в течение 90 календарных дней.",
        "Предусмотрена отсрочка платежа 90 дней.",
    ]

    for text in payment_terms:
        reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)
        assert PAYMENT_DELAY_REASON in [item.reason for item in reasons]


def test_payment_delay_below_ninety_days_does_not_reject() -> None:
    reasons, _ = calculate_hard_reasons(
        job(),
        {},
        product_check(),
        "Оплата будет произведена в течение 89 дней после поставки.",
    )

    assert PAYMENT_DELAY_REASON not in [item.reason for item in reasons]


def test_payment_delay_ignores_ninety_days_under_delivery_column() -> None:
    text = "\n".join(
        (
            "Лист: условия",
            "Строка 3: F: условия оплаты | P: сроки поставки | R: классификатор ТРУ",
            "Строка 16: P: 90 дней | R: Запорно-регулирующая арматура",
        )
    )

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert PAYMENT_DELAY_REASON not in _reason_names(reasons)


def test_sme_payment_term_prevents_ninety_day_payment_rejection() -> None:
    text = (
        "Если поставщик является субъектом МСП или самозанятым, оплата "
        "производится в течение 7 рабочих дней. Для иных поставщиков оплата "
        "производится не более 90 календарных дней после подписания УПД."
    )

    reasons, _ = calculate_hard_reasons(job(), {}, product_check(), text)

    assert PAYMENT_DELAY_REASON not in _reason_names(reasons)


def test_decision_prompt_omits_disabled_payment_threshold() -> None:
    prompt = build_decision_prompt(
        fields={},
        hard_reasons=[],
        checks={},
        product_check=product_check(),
        all_text="Документация тендера",
        maximum_text_chars=10_000,
    )

    assert "при 90 днях и более (`>= 90`)" not in prompt
    assert PAYMENT_DELAY_REASON not in prompt


def test_market_research_rejects_only_commercial_tenders() -> None:
    text = "Предмет процедуры: маркетинговое исследование рынка электротехнической продукции."
    documents_present = {
        "apiCode": 200,
        "apiDescription": "OK",
        "documentsFound": 2,
        "documentationMissing": False,
    }

    for report_id in (1, 2):
        reasons, checks = calculate_hard_reasons(
            job(report_id=report_id),
            {},
            product_check(total=1),
            text,
            document_context=documents_present,
        )
        assert MARKET_RESEARCH_REASON not in [reason.reason for reason in reasons]
        assert checks["marketResearchCheck"]["rejectionApplicable"] is False

    reasons, checks = calculate_hard_reasons(
        job(report_id=3),
        {},
        product_check(total=1),
        text,
        document_context=documents_present,
    )
    assert MARKET_RESEARCH_REASON in [reason.reason for reason in reasons]
    assert checks["marketResearchCheck"]["triggered"] is True


def test_market_research_phrase_is_suppressed_for_competitive_procurement() -> None:
    text = (
        "В справочной части приведён анализ рынка. Претендент участвует в конкурентной "
        "процедуре по выбору контрагента для заключения договора. В случае признания "
        "победителем конкурентной процедуры претендент обязан подписать проект договора."
    )

    reasons, checks = calculate_hard_reasons(
        job(report_id=3),
        {},
        product_check(total=1),
        text,
        document_context={"documentsFound": 4, "documentationMissing": False},
    )

    assert MARKET_RESEARCH_REASON not in [reason.reason for reason in reasons]
    assert checks["marketResearchCheck"]["detectedInText"] is True
    assert checks["marketResearchCheck"]["suppressedByCompetitiveProcurement"] is True
    assert "конкурентной процедуре" in checks["marketResearchCheck"]["competitiveProcurementEvidence"]


def test_generic_market_analysis_without_direct_preliminary_purpose_does_not_reject() -> None:
    reasons, checks = calculate_hard_reasons(
        job(report_id=3),
        {},
        product_check(total=1),
        "В отчёте приведён анализ рынка поставщиков за предыдущий период.",
    )

    assert MARKET_RESEARCH_REASON not in [reason.reason for reason in reasons]
    assert checks["marketResearchCheck"]["detectedInText"] is True
    assert checks["marketResearchCheck"]["directPurposeEvidence"] is None


def test_223_without_documents_rejects_by_documentation_not_market_research() -> None:
    reasons, _ = calculate_hard_reasons(
        job(report_id=1),
        {},
        product_check(total=1),
        "Маркетинговое исследование рынка.",
        document_context={
            "apiCode": 404,
            "apiDescription": "документация отсутствует",
            "documentsFound": 0,
            "documentationMissing": True,
        },
    )
    reason_names = [reason.reason for reason in reasons]

    assert DOCUMENTATION_REASON in reason_names
    assert MARKET_RESEARCH_REASON not in reason_names


def test_223_marketing_research_filename_overrides_missing_documentation_reason() -> None:
    reasons, checks = calculate_hard_reasons(
        job(report_id=1),
        {},
        product_check(total=1),
        "",
        document_context={
            "documentsFound": 1,
            "documentationMissing": True,
            "documentationNote": "Пригодный текст документации не получен.",
            "marketingResearchFiles": ["Маркетинговые исследования.pdf"],
        },
    )

    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=reasons,
        counterparty_lookup={"status": "matched"},
        llm_decision=None,
        report_id=1,
    )

    assert checks["marketResearchCheck"]["detectedInFileName"] is True
    assert fields["tenderStatus"] == "Загружен Seldon"
    assert "tenderStatusReason" not in fields
    assert decision["reasonOrigin"] == "documentation_unavailable"


def test_llm_cannot_restore_market_research_reason_for_223_or_44_fz() -> None:
    llm_decision = LlmDecision(
        decision="reject",
        primaryReason=MARKET_RESEARCH_REASON,
        detectedReasons=[
            DecisionReason(
                reason=MARKET_RESEARCH_REASON,
                evidence="Маркетинговое исследование",
                confidence="high",
            )
        ],
    )

    for report_id in (1, 2):
        fields, _, decision = apply_final_decision(
            fields={},
            meta={},
            product_check=product_check(total=1),
            hard_reasons=[],
            counterparty_lookup={"status": "matched"},
            llm_decision=llm_decision,
            report_id=report_id,
        )
        assert fields["tenderStatus"] == "Согласовано ИИ"
        assert "tenderStatusReason" not in fields
        assert decision["llmReasonCandidates"] == []
        assert decision["marketResearchReasonSuppressed"] is True


def test_llm_cannot_restore_market_research_for_competitive_procurement() -> None:
    llm_decision = LlmDecision(
        decision="reject",
        primaryReason=MARKET_RESEARCH_REASON,
        detectedReasons=[
            DecisionReason(
                reason=MARKET_RESEARCH_REASON,
                evidence="Анализ рынка поставщиков приведен в справочной части.",
                confidence="high",
            )
        ],
    )

    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(total=1),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=llm_decision,
        report_id=3,
        market_research_suppressed_by_competitive_procurement=True,
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["llmReasonCandidates"] == []
    assert decision["marketResearchReasonSuppressed"] is True


def test_prompt_excludes_market_research_from_allowed_reasons_for_223() -> None:
    prompt = build_decision_prompt(
        fields={},
        hard_reasons=[],
        checks={},
        product_check=product_check(total=1),
        all_text="Маркетинговое исследование",
        maximum_text_chars=10_000,
        report_id=1,
    )
    allowed_reasons = prompt.split("Правила:", 1)[0]

    assert MARKET_RESEARCH_REASON not in allowed_reasons
    assert "применяется только для коммерческих закупок (reportId=3)" in prompt


def _voltage_product_check(
    source_product: str,
    *,
    evidence: str = "",
    requirements: str = "",
) -> dict[str, object]:
    return product_check(
        details=[
            {
                "positionIndex": 1,
                "sourceProduct": source_product,
                "productQuery": source_product,
                "sourceEvidence": evidence,
                "sourceRequirements": requirements,
            }
        ]
    )


def test_apparent_power_kva_does_not_trigger_35_kv_reason() -> None:
    evidence = (
        "Мощность: 1000 кВ∙А. "
        "Напряжение ВН – 10 кВ, напряжение НН – 0,4 кВ."
    )
    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        _voltage_product_check(
            "Трансформатор ТМГ-1000/10/0,4 кВ",
            evidence=evidence,
        ),
        evidence,
    )

    assert HIGH_VOLTAGE_REASON not in [item.reason for item in reasons]
    assert checks["highVoltageCheck"]["triggered"] is False
    assert all(
        item["voltageKv"] < 35
        for item in checks["highVoltageCheck"]["parsedVoltages"]
    )


def test_power_units_are_never_treated_as_voltage() -> None:
    power_values = (
        "35 кВА",
        "35 кВ·А",
        "35 кВ∙А",
        "35 кВ А",
        "35 kVA",
        "35 кВт",
    )
    for value in power_values:
        reasons, _ = calculate_hard_reasons(
            job(),
            {},
            _voltage_product_check(f"Трансформатор, мощность {value}"),
            value,
        )
        assert HIGH_VOLTAGE_REASON not in [item.reason for item in reasons], value


def test_flow_coefficient_kv_is_not_treated_as_voltage() -> None:
    text = "Клапан регулирующий, коэффициент пропускной способности 55 Kv."
    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        _voltage_product_check(text),
        text,
    )

    assert HIGH_VOLTAGE_REASON not in [item.reason for item in reasons]
    assert checks["highVoltageCheck"]["triggered"] is False


def test_compound_35_10_kv_in_product_position_triggers_reason() -> None:
    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        _voltage_product_check("Трансформатор 35/10 кВ"),
        "",
    )

    reason = next(item for item in reasons if item.reason == HIGH_VOLTAGE_REASON)
    assert "35/10" in reason.evidence
    assert checks["highVoltageCheck"]["triggered"] is True
    assert [
        item["voltageKv"] for item in checks["highVoltageCheck"]["parsedVoltages"]
    ] == [35.0, 10.0]


def test_35_kv_insulator_is_not_high_voltage_equipment() -> None:
    product = (
        "\u0418\u0437\u043e\u043b\u044f\u0442\u043e\u0440 \u043e\u043f\u043e\u0440\u043d\u044b\u0439 \u043f\u043e\u043b\u0438\u043c\u0435\u0440\u043d\u044b\u0439 \u041e\u0421\u041a 10-35-\u041101-2 \u0423\u0425\u041b1 \u043d\u0430\u0440\u0443\u0436\u043d\u043e\u0439 "
        "\u0443\u0441\u0442\u0430\u043d\u043e\u0432\u043a\u0438 \u043d\u0430 \u043d\u0430\u043f\u0440\u044f\u0436\u0435\u043d\u0438\u0435 35 \u043a\u0412"
    )
    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        _voltage_product_check(product),
        product,
    )

    assert HIGH_VOLTAGE_REASON not in [item.reason for item in reasons]
    assert checks["highVoltageCheck"]["triggered"] is False
    assert checks["highVoltageCheck"]["parsedVoltages"] == []


def test_35_kv_transformer_remains_high_voltage_equipment() -> None:
    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        _voltage_product_check("\u0422\u0440\u0430\u043d\u0441\u0444\u043e\u0440\u043c\u0430\u0442\u043e\u0440 \u0422\u041c\u0413-1000/35/10 \u043a\u0412"),
        "",
    )

    assert HIGH_VOLTAGE_REASON in [item.reason for item in reasons]
    assert checks["highVoltageCheck"]["triggered"] is True


def test_voltage_indicator_is_not_high_voltage_equipment() -> None:
    for product in (
        "Указатель выс.напр.УВНИ-35-110кВ",
        "Указатель высокого напряжения 35/110 кВ",
        "УВНИ-35-110кВ",
    ):
        reasons, checks = calculate_hard_reasons(
            job(), {}, _voltage_product_check(product), product,
        )
        assert HIGH_VOLTAGE_REASON not in _reason_names(reasons), product
        assert checks["highVoltageCheck"]["triggered"] is False


def test_substation_voltage_in_camera_position_is_not_product_voltage() -> None:
    product = (
        "IP-\u043a\u0430\u043c\u0435\u0440\u0430 \u0434\u043b\u044f \u041f\u0421 220 \u043a\u0412 \u041a\u0421-3, \u041f\u0421 110 \u043a\u0412 \u041a\u0421-4; "
        "\u0432\u0438\u0434\u0435\u043e\u043d\u0430\u0431\u043b\u044e\u0434\u0435\u043d\u0438\u0435 \u0438 \u0441\u0432\u044f\u0437\u044c."
    )
    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        _voltage_product_check(product),
        product,
    )

    assert HIGH_VOLTAGE_REASON not in [item.reason for item in reasons]
    assert checks["highVoltageCheck"]["triggered"] is False
    assert checks["highVoltageCheck"]["parsedVoltages"] == []


def test_voltage_in_contextual_position_evidence_triggers_reason() -> None:
    reasons, _ = calculate_hard_reasons(
        job(),
        {},
        _voltage_product_check(
            "Трансформатор",
            evidence="Класс напряжения: 110 кВ.",
        ),
        "",
    )

    assert HIGH_VOLTAGE_REASON in [item.reason for item in reasons]


def test_unrelated_voltage_in_combined_text_does_not_trigger_reason() -> None:
    reasons, checks = calculate_hard_reasons(
        job(),
        {},
        _voltage_product_check("Трансформатор 10/0,4 кВ"),
        "Справочная информация о сети 110 кВ.",
    )

    assert HIGH_VOLTAGE_REASON not in [item.reason for item in reasons]
    assert checks["highVoltageCheck"]["triggered"] is False


def test_llm_cannot_reintroduce_deterministic_35_kv_reason() -> None:
    fields, _, decision = apply_final_decision(
        fields={},
        meta={},
        product_check=product_check(),
        hard_reasons=[],
        counterparty_lookup={"status": "matched"},
        llm_decision=LlmDecision(
            decision="reject",
            primaryReason=HIGH_VOLTAGE_REASON,
            detectedReasons=[
                DecisionReason(
                    reason=HIGH_VOLTAGE_REASON,
                    evidence="Неподтвержденное предположение",
                    confidence="high",
                )
            ],
        ),
    )

    assert fields["tenderStatus"] == "Согласовано ИИ"
    assert "tenderStatusReason" not in fields
    assert decision["llmReasonCandidates"] == []
