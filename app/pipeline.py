from __future__ import annotations

from billiard.exceptions import SoftTimeLimitExceeded

import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypeVar

from pydantic import ValidationError

from app.config import Settings
from app.logging import stage
from app.models import DocumentAnalysisResult, JobClaim, NormalizedJob, ParsedDocument, TenderPositionsResponse
from app.observability import RunObserver
from app.services.catalog import CatalogMatcher
from app.services.coverage import summarize_product_coverage
from app.services.customer import IProClient
from app.services.decision import (
    apply_final_decision,
    build_decision_prompt,
    calculate_hard_reasons,
)
from app.services.analysis_pipeline import analyze_document_units, consolidate_analysis
from app.services.document_analysis import build_document_analysis_units, fields_from_consolidation
from app.services.commercial_conditions import build_commercial_conditions_context
from app.services.documents import (
    DocumentProcessor,
    build_combined_text as build_deterministic_text,
    document_processing_context,
    safe_filename,
)
from app.services.llm import LlmClient, LlmResponseTruncatedError, LlmWallTimeoutError
from app.services.normalization import deduplicate_strings, normalize_job_payload
from app.services.product_validation import review_spreadsheet_candidate_positions
from app.services.product_pipeline import process_products
from app.services.product_matching_export import build_product_matching_workbook
from app.services.table_schema import (
    classify_spreadsheet_tables,
    extract_text_document_tables,
    table_schema_summaries,
)
from app.services.products import (
    extract_deterministic_positions,
    extract_seldon_positions,
    merge_positions,
)
from app.services.result import build_result_json
from app.services.seldon import SeldonClient, build_page_text
from app.services.validation import validate_fields
from app.services.yandex_disk import upload_product_matching_report
from app.services.ipro_file import upload_product_matching_report_to_ipro


T = TypeVar("T")


def _ipro_lookup_input(job: NormalizedJob) -> dict[str, Any]:
    """Build the minimum internal IPro request without report customer fields."""
    organizer = job.seldon_purchase.get("organizer")
    organizer = organizer if isinstance(organizer, dict) else {}
    return {
        "counterpartyInn": organizer.get("inn"),
        "counterpartyKpp": organizer.get("kpp"),
    }


logger = logging.getLogger(__name__)


def build_product_extraction_text(
    deterministic_text: str,
    documents: list[ParsedDocument],
) -> tuple[str, list[str], bool]:
    spreadsheet_documents = [
        document
        for document in documents
        if document.spreadsheetTables and document.text.strip()
    ]
    if not spreadsheet_documents:
        return deterministic_text, [], False

    sections = [
        "--- SPREADSHEET DOCUMENTS FOR PRODUCT EXTRACTION ONLY ---",
    ]
    for number, document in enumerate(spreadsheet_documents, start=1):
        sections.extend(
            [
                "",
                f"--- DOCUMENT {number} ---",
                f"fileName: {document.fileName}",
                (
                    f"originalFileName: {document.originalFileName}"
                    if document.originalFileName and document.originalFileName != document.fileName
                    else ""
                ),
                f"documentKind: {document.documentKind}",
                f"extension: {document.fileExtension}",
                f"parserStatus: {document.parserStatus}",
                f"spreadsheetTableCount: {len(document.spreadsheetTables)}",
                document.text,
            ]
        )
    text = "\n".join(section for section in sections if section)
    return (
        text,
        [
            "LLM product extraction was limited to spreadsheet documents; "
            "non-spreadsheet tender text remains available for fields and decision checks."
        ],
        True,
    )

class TenderPipeline:
    def __init__(
        self,
        settings: Settings,
        temp_dir: Path,
        observer: RunObserver | None = None,
    ) -> None:
        self.settings = settings
        self.temp_dir = temp_dir
        self.result_logs: list[dict[str, Any]] = []
        self.warnings: list[str] = []
        self.observer = observer

    def _run_stage(self, name: str, function: Callable[[], T]) -> T:
        started = time.monotonic()
        if self.observer:
            self.observer.stage_started(name)
        with stage(logger, name):
            try:
                result = function()
            except SoftTimeLimitExceeded:
                raise
            except Exception as exc:
                duration = round(time.monotonic() - started, 3)
                if self.observer:
                    self.observer.stage_finished(name, duration_seconds=duration, error=exc)
                self.result_logs.append(
                    {
                        "time": datetime.now(timezone.utc).isoformat(),
                        "step": name,
                        "status": "error",
                        "durationSeconds": duration,
                        "details": str(exc),
                    }
                )
                raise
        duration = round(time.monotonic() - started, 3)
        if self.observer:
            self.observer.stage_finished(name, duration_seconds=duration)
        self.result_logs.append(
            {
                "time": datetime.now(timezone.utc).isoformat(),
                "step": name,
                "status": "ok",
                "durationSeconds": duration,
                "details": "completed",
            }
        )
        return result

    def run(self, claim: JobClaim) -> dict[str, Any]:
        job = self._run_stage("Normalize Input2", lambda: normalize_job_payload(claim))
        llm = LlmClient(self.settings, job.attempt, observer=self.observer)
        seldon = SeldonClient(self.settings)
        documents_processor = DocumentProcessor(
            self.settings,
            self.temp_dir,
            llm,
            referer_url=job.tender_url or self.settings.seldon_base_url,
            observer=self.observer,
        )
        ipro = IProClient(self.settings)
        catalog = CatalogMatcher(self.settings, llm, observer=self.observer)
        try:
            token = self._run_stage("Проверка/получение токена Seldon", lambda: seldon.get_token(job.seldon_token))
            seldon_documents = self._run_stage(
                "Получение документов Seldon",
                lambda: seldon.get_purchase_documents(job, token),
            )
            descriptors = seldon_documents.documents
            self.warnings.extend(seldon_documents.warnings)
            page_text = build_page_text(job, descriptors)

            if self.settings.enable_tender_html_fetch and job.tender_url:
                html_text, html_warnings = self._run_stage(
                    "Получение HTML страницы тендера",
                    lambda: documents_processor.fetch_tender_html(job.tender_url or ""),
                )
                self.warnings.extend(html_warnings)
                if html_text:
                    page_text = f"{page_text}\n\n--- HTML СТРАНИЦЫ ТЕНДЕРА ---\n{html_text}"

            parsed_documents, parser_warnings = self._run_stage(
                "Скачивание/парсинг документов",
                lambda: documents_processor.process_all(descriptors),
            )
            self.warnings.extend(parser_warnings)
            if self.observer:
                self.observer.counters(
                    documents_requested=len(descriptors),
                    documents_parsed=sum(document.textQualityOk for document in parsed_documents),
                    download_bytes=documents_processor.downloaded_total,
                )
            documents_context = document_processing_context(
                descriptors, parsed_documents
            )
            document_context = seldon_documents.decision_context()
            if descriptors:
                document_context.update(documents_context)
            if documents_context.get("documentationUnavailable") is True:
                document_context["documentationMissing"] = True
                documentation_note = str(
                    documents_context.get("documentationNote") or ""
                ).strip()
                if documentation_note:
                    self.warnings.append(documentation_note)
                    self.result_logs.append(
                        {
                            "time": datetime.now(timezone.utc).isoformat(),
                            "step": "Проверка доступности документации",
                            "status": "warning",
                            "details": documentation_note,
                        }
                    )
            logger.info(
                "documents_processed",
                extra={
                    "event": {
                        "stage": "documents",
                        "downloaded_bytes": documents_processor.downloaded_total,
                        "document_count": len(parsed_documents),
                    }
                },
            )
            self.result_logs.append(
                {
                    "time": datetime.now(timezone.utc).isoformat(),
                    "step": "Размер скачанных документов",
                    "status": "ok",
                    "details": f"downloadedBytes={documents_processor.downloaded_total}",
                }
            )
            for document in parsed_documents:
                if document.parserWarning:
                    self.warnings.append(f"{document.fileName}: {document.parserWarning}")

            if document_context.get("documentationMissing") is True:
                # A Seldon 404, an empty answer, or links from which no usable
                # documents could be obtained is not a rejection.  Stop before
                # all AI extraction and product matching: only source Daily /
                # Seldon values plus the manual-review status may be exported.
                unavailable_note = str(
                    document_context.get("documentationNote") or ""
                ).strip()
                fields = {"tenderStatus": "Загружен Seldon"}
                meta = {
                    "tenderStatus": {
                        "source": "Документация недоступна",
                        "confidence": "low",
                        "evidence": unavailable_note[:1200],
                    }
                }
                decision = {
                    "status": "Загружен Seldon",
                    "reason": None,
                    "note": "",
                    "confidence": "low",
                    "reasonOrigin": "documentation_unavailable",
                    "counterpartyRequiresWork": False,
                    "counterpartyAdvisoryOnly": True,
                    "hardReasons": [],
                    "manualReviewReasons": [],
                    "semanticHardReasonReviews": [],
                    "semanticManualReviewReasons": [],
                    "dismissedHardReasons": [],
                    "hardReasonReviews": [],
                    "hardNonAssortmentReasons": [],
                    "additionalReasons": [],
                }
                return build_result_json(
                    job,
                    fields=fields,
                    meta=meta,
                    product_check=None,
                    decision=decision,
                    warnings=deduplicate_strings(self.warnings),
                    logs=self.result_logs,
                    debug={
                        "documentCount": len(parsed_documents),
                        "parsedDocumentCount": sum(
                            document.textQualityOk for document in parsed_documents
                        ),
                        "seldonDocumentsStatus": document_context,
                        "toCode": job.to_code,
                        "remainingDays": job.remaining_days,
                        "reportId": job.report_id,
                        "tenderDecision": decision,
                    },
                )

            deterministic_text, document_lengths, deterministic_text_warnings = self._run_stage(
                "Prepare Deterministic Text for Regex Rules",
                lambda: build_deterministic_text(page_text, parsed_documents, self.settings),
            )
            self.warnings.extend(deterministic_text_warnings)

            seldon_positions = self._run_stage(
                "Детерминированное извлечение товарных позиций из Seldon purchase",
                lambda: extract_seldon_positions(job.seldon_purchase),
            )
            spreadsheet_tables = [
                table
                for document in parsed_documents
                for table in document.spreadsheetTables
            ]
            text_document_tables = extract_text_document_tables(parsed_documents)
            classified_tables, table_schema_warnings, table_schema_debug = self._run_stage(
                "Classify Spreadsheet Table Schemas",
                lambda: classify_spreadsheet_tables(
                    llm,
                    spreadsheet_tables + text_document_tables,
                    self.settings,
                ),
            )
            spreadsheet_tables = classified_tables[: len(spreadsheet_tables)]
            text_document_tables = classified_tables[len(spreadsheet_tables):]
            document_table_summaries = table_schema_summaries(classified_tables)
            self.warnings.extend(table_schema_warnings)
            deterministic_positions = self._run_stage(
                "Детерминированное извлечение товарных позиций из Excel",
                lambda: extract_deterministic_positions(
                    deterministic_text,
                    spreadsheet_tables,
                    self.settings.max_tender_positions,
                    text_document_tables,
                ),
            )

            deterministic_positions, canonicalization_warnings = self._run_stage(
                "Canonicalize Replicated Table Positions",
                lambda: merge_positions(
                    deterministic_positions,
                    None,
                    None,
                    self.settings.max_tender_positions,
                ),
            )
            self.warnings.extend(canonicalization_warnings)

            document_analysis_debug: dict[str, Any] = {
                "enabled": self.settings.enable_document_analysis_pipeline,
                "tableSchemaAudit": table_schema_debug,
            }
            characteristic_association_debug: dict[str, Any] = {"applied": False}
            document_consolidation = None
            spreadsheet_review_debug: dict[str, Any] = {"reviewRequested": False}
            if self.settings.enable_document_analysis_pipeline:
                deterministic_positions, spreadsheet_review_warnings, spreadsheet_review_debug = self._run_stage(
                    "Analyze Spreadsheet Candidate Units",
                    lambda: review_spreadsheet_candidate_positions(llm, deterministic_positions),
                )
                self.warnings.extend(spreadsheet_review_warnings)
                document_analysis_units, unit_warnings = self._run_stage(
                    "Build Document Analysis Units",
                    lambda: build_document_analysis_units(
                        page_text,
                        parsed_documents,
                        deterministic_positions,
                        self.settings,
                        skip_spreadsheet_candidate_units=True,
                        table_schema_summaries=document_table_summaries,
                    ),
                )
                self.warnings.extend(unit_warnings)
                document_analysis_results, incomplete_document_unit_ids = analyze_document_units(
                    llm, document_analysis_units, self.warnings, run_stage=self._run_stage,
                )
                commercial_context = build_commercial_conditions_context(page_text, parsed_documents)
                commercial_analyzer = getattr(llm, "analyze_commercial_conditions", None)
                if commercial_context and callable(commercial_analyzer):
                    commercial_response = self._run_stage(
                        "Analyze Commercial Conditions",
                        lambda: commercial_analyzer(commercial_context),
                    )
                    commercial_candidates = [
                        candidate.model_copy(
                            update={
                                "sourceReference": {
                                    **candidate.sourceReference,
                                    "review": "commercial_conditions",
                                }
                            }
                        )
                        for candidate in commercial_response.fieldCandidates
                    ]
                    document_analysis_results.append(
                        DocumentAnalysisResult(
                            unitId="commercial-conditions-review",
                            sourceType="document",
                            fileName="commercial-conditions-review",
                            documentKind="commercial_conditions_review",
                            fieldCandidates=commercial_candidates,
                            warnings=commercial_response.warnings,
                        )
                    )
                (
                    document_consolidation,
                    consolidation_dedup_debug,
                    characteristic_association_debug,
                ) = consolidate_analysis(
                    llm, document_analysis_results, incomplete_document_unit_ids,
                    self.warnings, run_stage=self._run_stage,
                )
                unresolved_characteristic_sets = document_consolidation.characteristicSets
                extracted_fields = self._run_stage(
                    "Build Fields From Document Analysis",
                    lambda: fields_from_consolidation(document_consolidation),
                )
                document_analysis_debug.update(
                    {
                        "unitCount": len(document_analysis_units),
                        "resultCount": len(document_analysis_results),
                        "preConsolidationDeduplication": consolidation_dedup_debug,
                        "consolidatedProductCount": len(document_consolidation.products),
                        "consolidatedCharacteristicCount": sum(
                            len(position.characteristics)
                            for position in document_consolidation.products
                        ),
                        "unmatchedCharacteristicSetCount": len(
                            document_consolidation.characteristicSets
                        ),
                        "reasonHitCount": len(document_consolidation.reasonHits),
                        "fieldCandidateCount": len(document_consolidation.fieldCandidates),
                        "incompleteUnitIds": document_consolidation.incompleteUnitIds,
                    }
                )
                product_extraction_text = ""
                product_text_spreadsheet_only = True
                llm_positions = TenderPositionsResponse(
                    products=document_consolidation.products,
                    warnings=document_consolidation.warnings,
                )
            else:
                extracted_fields = self._run_stage(
                    "AI Agent - Extract Tender Fields2",
                    lambda: llm.extract_fields(deterministic_text),
                )
                deterministic_positions, spreadsheet_review_warnings, spreadsheet_review_debug = self._run_stage(
                    "Review Spreadsheet Product Candidates",
                    lambda: review_spreadsheet_candidate_positions(llm, deterministic_positions),
                )
                self.warnings.extend(spreadsheet_review_warnings)
                product_extraction_text, product_text_warnings, product_text_spreadsheet_only = self._run_stage(
                    "Prepare Product Extraction Text",
                    lambda: build_product_extraction_text(deterministic_text, parsed_documents),
                )
                self.warnings.extend(product_text_warnings)
                llm_positions = self._run_stage(
                    "AI Agent - Extract Tender Positions",
                    lambda: llm.extract_products(
                        product_extraction_text,
                        [position.model_dump() for position in deterministic_positions],
                        trust_deterministic=product_text_spreadsheet_only and bool(deterministic_positions),
                    ),
                )

            fields, meta, validation_warnings = self._run_stage(
                "Validate Fields2",
                lambda: validate_fields(job, extracted_fields, deterministic_text, parsed_documents),
            )
            self.warnings.extend(validation_warnings)

            # Customer columns were removed from the report. IPro is retained
            # only as a technical check against the organizer INN/KPP from
            # Seldon; no LLM customer extraction or customer fields are saved.
            customer_debug = {
                "skipped": True,
                "reason": "Customer fields are disabled; IPro uses Seldon organizer data only.",
            }
            _, _, counterparty_lookup, ipro_warnings = self._run_stage(
                "Проверка контрагента в IPro",
                lambda: ipro.lookup(_ipro_lookup_input(job), {}),
            )
            self.warnings.extend(ipro_warnings)

            positions, position_warnings = self._run_stage(
                "Parse Tender Positions",
                lambda: merge_positions(
                    deterministic_positions,
                    llm_positions,
                    seldon_positions,
                    self.settings.max_tender_positions,
                ),
            )
            self.warnings.extend(position_warnings)
            processed = process_products(
                llm, catalog, self.settings, positions, self.warnings,
                run_stage=self._run_stage,
                incomplete_unit_ids=(document_consolidation.incompleteUnitIds
                                     if document_consolidation is not None else None),
            )
            positions = processed.positions
            match_items = processed.matches
            characteristic_finalize_debug = processed.characteristics
            validation_debug = processed.validation
            search_query_debug = processed.search
            final_validation_debug = processed.final_validation
            product_check = self._run_stage(
                "Summarize Product Coverage",
                lambda: summarize_product_coverage(
                    match_items,
                    supply_value_threshold_enabled=job.report_id == 3,
                    lot_divisible=fields.get("lotDivisible"),
                    source_position_count=len(positions),
                    position_limit=self.settings.catalog_match_max_positions,
                ),
            )
            product_check["validation"] = validation_debug
            product_check["finalIntegrityValidation"] = final_validation_debug
            product_check["hierarchy"] = validation_debug.get("hierarchy", {})
            product_check["validationAdvisoryOnly"] = (
                validation_debug.get("requiresManualReview") is True
            )
            product_check["coverageDecisionEligible"] = True

            hard_reasons, checks = self._run_stage(
                "Детерминированные правила решения",
                lambda: calculate_hard_reasons(
                    job,
                    fields,
                    product_check,
                    deterministic_text,
                    document_context=document_context,
                ),
            )
            checks["counterpartyRequiresWork"] = counterparty_lookup.get("status") != "matched"
            checks["counterpartyEvidence"] = counterparty_lookup.get("reason") or "Контрагент найден в IPro"
            if document_consolidation is not None:
                checks["documentReasonHits"] = [
                    reason.model_dump(mode="json")
                    for reason in document_consolidation.reasonHits
                ]
                checks["documentAnalysisIncomplete"] = bool(document_consolidation.incompleteUnitIds)
                checks["documentAnalysisIncompleteUnitIds"] = document_consolidation.incompleteUnitIds
            decision_prompt = build_decision_prompt(
                fields=fields,
                hard_reasons=hard_reasons,
                checks=checks,
                product_check=product_check,
                all_text=(
                    json.dumps(
                        {
                            "documentAnalysis": {
                                "productCount": len(document_consolidation.products),
                                "reasonHits": [
                                    reason.model_dump(mode="json")
                                    for reason in document_consolidation.reasonHits
                                ],
                                "fieldCandidates": [
                                    candidate.model_dump(mode="json")
                                    for candidate in document_consolidation.fieldCandidates
                                ],
                                "incompleteUnitIds": document_consolidation.incompleteUnitIds,
                                "warnings": document_consolidation.warnings,
                            },
                            "note": "Compact structured analysis; raw tender text is not passed to final decision.",
                        },
                        ensure_ascii=False,
                    )
                    if document_consolidation is not None
                    else deterministic_text
                ),
                maximum_text_chars=self.settings.max_decision_text_chars,
                report_id=job.report_id,
            )
            llm_decision = self._run_stage(
                "AI Agent - Decide Tender Status",
                lambda: llm.decide(decision_prompt),
            )
            fields, meta, decision = self._run_stage(
                "Apply Tender Decision",
                lambda: apply_final_decision(
                    fields=fields,
                    meta=meta,
                    product_check=product_check,
                    hard_reasons=hard_reasons,
                    counterparty_lookup=counterparty_lookup,
                    llm_decision=llm_decision,
                    report_id=job.report_id,
                    market_research_suppressed_by_competitive_procurement=bool(
                        checks.get("marketResearchCheck", {}).get(
                            "suppressedByCompetitiveProcurement"
                        )
                    ),
                ),
            )

            product_position_count = int(
                product_check.get("sourcePositionCount") or product_check.get("total") or 0
            )
            upload_to_yandex_for_review = bool(
                self.settings.yandex_disk_token is not None and product_position_count > 300
            )
            report_export: dict[str, Any] = {
                "enabled": bool(self.settings.ipro_file_upload_enabled or upload_to_yandex_for_review),
                "uploaded": False,
                "productPositionCount": product_position_count,
            }
            if self.settings.ipro_file_upload_enabled or upload_to_yandex_for_review:
                seldon_id = str(job.seldon_id or "").strip()
                tender_id = seldon_id or job.etp_id or job.job_record_key
                filename = safe_filename(
                    f"{tender_id}.xlsx",
                    "autopodbor.xlsx",
                )
                try:
                    workbook = build_product_matching_workbook(
                        product_check,
                        selected_catalog_params=[item.match.catalog_params for item in match_items],
                    )

                    if self.settings.ipro_file_upload_enabled and seldon_id:
                        try:
                            upload = self._run_stage(
                                "Upload Product Matching Report to iPRO",
                                lambda: upload_product_matching_report_to_ipro(
                                    self.settings,
                                    object_id=seldon_id,
                                    filename=filename,
                                    content=workbook,
                                ),
                            )
                            report_export.update(
                                {
                                    "uploaded": True,
                                    "fileName": filename,
                                    "channel": "ipro",
                                    "iproObjectId": upload.object_id,
                                }
                            )
                        except SoftTimeLimitExceeded:
                            raise
                        except Exception as exc:
                            report_export["iproErrorType"] = type(exc).__name__
                            self.warnings.append(
                                "Не удалось загрузить Excel-отчёт автоподбора в iPRO; "
                                "результат тендера сохранён без файла в iPRO."
                            )
                    elif self.settings.ipro_file_upload_enabled:
                        report_export["iproErrorType"] = "MissingSeldonId"
                        self.warnings.append(
                            "Не удалось загрузить Excel-отчёт автоподбора в iPRO: отсутствует Seldon ID."
                        )

                    # Keep the established Yandex Disk branch for reviewing
                    # unusually large tenders, in addition to iPRO delivery.
                    if upload_to_yandex_for_review:
                        try:
                            yandex_upload = self._run_stage(
                                "Upload Large Product Matching Report to Yandex Disk",
                                lambda: upload_product_matching_report(
                                    self.settings,
                                    filename=filename,
                                    content=workbook,
                                ),
                            )
                            report_export.update(
                                {
                                    "uploaded": True,
                                    "fileName": filename,
                                    "yandexDiskPath": yandex_upload.remote_path,
                                }
                            )
                        except SoftTimeLimitExceeded:
                            raise
                        except Exception as exc:
                            report_export["yandexDiskErrorType"] = type(exc).__name__
                            self.warnings.append(
                                "Не удалось загрузить большой Excel-отчёт автоподбора на Яндекс Диск; "
                                "результат тендера сохранён без диагностической копии."
                            )
                except SoftTimeLimitExceeded:
                    raise
                except Exception as exc:
                    report_export["errorType"] = type(exc).__name__
                    self.warnings.append(
                        "Не удалось сформировать или выгрузить Excel-отчёт автоподбора; "
                        "результат тендера сохранён без файла."
                    )

            debug = {
                "htmlLength": len(page_text),
                "documentCount": len(parsed_documents),
                "parsedDocumentCount": sum(document.textQualityOk for document in parsed_documents),
                "documentLinks": [descriptor.get("url") for descriptor in descriptors],
                "seldonDocumentsStatus": document_context,
                "seldonStructuredProductsCount": len(seldon_positions),
                "deterministicTextLength": len(deterministic_text),
                "llmTextLength": 0 if document_consolidation is not None else len(deterministic_text),
                "productExtractionTextLength": len(product_extraction_text),
                "productExtractionSpreadsheetOnly": product_text_spreadsheet_only,
                "documentAnalysis": document_analysis_debug,
                "deterministicTextWasClipped": bool(deterministic_text_warnings),
                "wasClipped": bool(deterministic_text_warnings),
                "toCode": job.to_code,
                "remainingDays": job.remaining_days,
                "reportId": job.report_id,
                "documentTextLengths": document_lengths,
                "aiModel": llm.model,
                "aiModelChain": llm.model_chain,
                "aiModelsUsed": llm.models_used,
                "workerAttempt": job.attempt,
                "actualCustomerResolution": customer_debug,
                "counterpartyLookup": counterparty_lookup,
                "productCheck": product_check,
                "productMatchingReport": report_export,
                "spreadsheetCandidateReview": spreadsheet_review_debug,
                "productSearchQuery": search_query_debug,
                "characteristicAssociation": {
                    **characteristic_association_debug,
                    "finalValidation": characteristic_finalize_debug,
                },
                "tenderDecision": decision,
                "decisionContext": {**checks, "hardReasons": [reason.as_dict() for reason in hard_reasons]},
            }
            return build_result_json(
                job,
                fields=fields,
                meta=meta,
                product_check=product_check,
                decision=decision,
                warnings=deduplicate_strings(self.warnings),
                logs=self.result_logs,
                debug=debug,
            )
        finally:
            catalog.close()
            ipro.close()
            documents_processor.close()
            seldon.close()
