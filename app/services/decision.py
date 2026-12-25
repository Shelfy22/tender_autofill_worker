from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from app.models import LlmDecision, NormalizedJob
from app.services.field_policy import is_decision_reason_enabled
from app.services.field_prompts import CONTEXTUAL_EVIDENCE_RULE


REASONS = [
    "Дубль",
    "Коммерческие условия. НМЦК менее 1 млн руб.",
    "Коммерческие условия. НМЦК менее фактической стоимости",
    "Коммерческие условия. Не проходим по сроку поставки",
    "Коммерческие условия. Оплата Покупателем после оплаты Генподрядчиком / Госзаказчиком",
    "Коммерческие условия. Отсрочка платежа 90 дней и более",
    "Коммерческие условия. Поставка в удаленные территории",
    "Коммерческие условия. Консигнация / Хранение у Покупателя за счет Поставщика",
    "Номенклатура. Лот неделимый. Не можем скомплектовать более 20% номенклатуры",
    "Номенклатура. Оборудование 35 кВ и выше",
    "Номенклатура. Частотный привод 6–10 кВ",
    "Номенклатура. Ремкомплект / ЗИП / Продукция по чертежу",
    "Номенклатура. Военная приемка",
    "Номенклатура. Атомная приемка",
    "Номенклатура. Поставка с работами",
    "Оргвопросы. На момент согласования менее 3 рабочих дней до подачи заявки",
    "Оргвопросы. МОПП подается самостоятельно (подача без ЭЦП)",
    "Оргвопросы. Тендер ХК. Нет УРКК. Договоры с филиалами. Отгрузка по всей стране.",
    "Оргвопросы. Отсутствует ТЗ / Нет документации / Некорректная ссылка",
    "Оргвопросы. Закрытый тендер / Не прошли квалификацию",
    "Оргвопросы. Отказ организатора от проведения тендера",
    "Оргвопросы. Отпуск или Болезнь МОПП",
    "Оргвопросы. Опрос рынка / Мониторинг / Анализ рынка / Анонс / КИМ",
    "Непоставляемый ассортимент",
    "Прочее",
]

DEADLINE_REASON = "Оргвопросы. На момент согласования менее 3 рабочих дней до подачи заявки"
DELIVERY_DEADLINE_REASON = "Коммерческие условия. Не проходим по сроку поставки"
ASSORTMENT_REASON = "Непоставляемый ассортимент"
INDIVISIBLE_REASON = (
    "Номенклатура. Лот неделимый. Не можем скомплектовать более 20% номенклатуры"
)
COVERAGE_REASON = INDIVISIBLE_REASON
# Временно отключено по решению заказчика: подбор номенклатуры для тендеров
# специфичен и не должен сам по себе вести к автоматическому отказу. Константа
# и расчёт покрытия сохранены, чтобы правило можно было вернуть без переписывания.
INDIVISIBLE_LOT_REJECTION_ENABLED = False
if not INDIVISIBLE_LOT_REJECTION_ENABLED:
    REASONS = [reason for reason in REASONS if reason != INDIVISIBLE_REASON]
PRICE_REASON = "Коммерческие условия. НМЦК менее 1 млн руб."
ACTUAL_COST_REASON = "Коммерческие условия. НМЦК менее фактической стоимости"
REMOTE_TERRITORY_REASON = "Коммерческие условия. Поставка в удаленные территории"
REMOTE_TERRITORY_REVIEW_REASON = (
    "Ручная проверка. Удаленная территория среди нескольких филиалов"
)
CONSIGNMENT_REASON = "Коммерческие условия. Консигнация / Хранение у Покупателя за счет Поставщика"
PAYMENT_DELAY_REASON = "Коммерческие условия. Отсрочка платежа 90 дней и более"
PAYMENT_DELAY_DECISION_RULE = '- Отсрочка оплаты является причиной отказа при 90 днях и более (`>= 90`). Правило применяется\n  к рабочим, календарным и дням без уточнения типа. Исключение: если прямо указан отдельный\n  срок для МСП или самозанятого, компания может участвовать через такое юрлицо; тогда применим\n  этот срок и причина отказа по общей отсрочке не подтверждается.'
DOCUMENTATION_REASON = "Оргвопросы. Отсутствует ТЗ / Нет документации / Некорректная ссылка"
MARKET_RESEARCH_REASON = "Оргвопросы. Опрос рынка / Мониторинг / Анализ рынка / Анонс / КИМ"
SUPPLY_WORK_REASON = "Номенклатура. Поставка с работами"
REPAIR_KIT_REASON = "Номенклатура. Ремкомплект / ЗИП / Продукция по чертежу"
PAYMENT_DEPENDENCY_REASON = (
    "Коммерческие условия. Оплата Покупателем после оплаты Генподрядчиком / Госзаказчиком"
)
ORGANIZER_CANCELLATION_REASON = "Оргвопросы. Отказ организатора от проведения тендера"
REASONS = [reason for reason in REASONS if is_decision_reason_enabled(reason)]

# These rules start with narrow keyword/context retrieval.  Their evidence is
# supplied to the existing decision LLM for a semantic confirmation; numeric
# thresholds, dates and other calculation-based hard rules are never reviewable.
SEMANTIC_REVIEWABLE_HARD_REASONS = frozenset(
    {
        REPAIR_KIT_REASON,
        CONSIGNMENT_REASON,
        PAYMENT_DEPENDENCY_REASON,
        ORGANIZER_CANCELLATION_REASON,
    }
)

_MARKET_RESEARCH_FILENAME_PATTERN = re.compile(
    r"(?:^|[\s_.-])маркетингов(?:ое|ые)\s+исследовани(?:е|я)(?:[\s_.-]|$)",
    re.IGNORECASE,
)
_MARKET_RESEARCH_TERM_PATTERN = re.compile(
    r"\b(опрос\s+рынка|мониторинг\s+рынка|анализ\s+рынка|"
    r"маркетингов(?:ое|ого)\s+исследовани[ея]|исследование\s+рынка|"
    r"анонс\s+закупки|ким)\b",
    re.IGNORECASE,
)
_MARKET_RESEARCH_DIRECT_PURPOSE_PATTERN = re.compile(
    r"\b(?:предварительн[а-яё]*|сбор\s+(?:ценов[а-яё]*\s+информац|коммерческ[а-яё]*\s+предложен)|"
    r"запрос\s+ценов[а-яё]*\s+информац|не\s+явля[а-яё]*\s+закупк|"
    r"не\s+влеч[а-яё]*\s+заключени[яе]\s+договор|без\s+заключени[яе]\s+договор)\b",
    re.IGNORECASE,
)
_MARKET_RESEARCH_CURRENT_PROCEDURE_PATTERN = re.compile(
    r"\b(?:предмет|цель|вид|наименование)\s+(?:текущей\s+)?(?:закупки|процедуры)"
    r"\s*[:–—-]?\s*(?:предварительн[а-яё]*\s+)?"
    r"(?:опрос\s+рынка|мониторинг\s+рынка|анализ\s+рынка|"
    r"маркетингов(?:ое|ого)\s+исследовани[ея]|исследование\s+рынка|"
    r"анонс\s+закупки|ким)\b",
    re.IGNORECASE,
)
_COMPETITIVE_PROCUREMENT_PATTERN = re.compile(
    r"\b(?:конкурентн[а-яё]*\s+процедур[а-яё]*\s+по\s+выбор[а-яё]*\s+контрагент[а-яё]*|"
    r"признан[а-яё]*\s+победител[а-яё]*\s+конкурентн[а-яё]*\s+процедур|"
    r"победител[а-яё]*[\s\S]{0,160}?подписа[а-яё]*[\s\S]{0,100}?проект\s+договор|"
    r"заключени[яе]\s+договор[а-яё]*\s+с\s+победител[а-яё]*)\b",
    re.IGNORECASE,
)

_REPAIR_KIT_PRODUCT_PATTERN = re.compile(
    r"^\s*(?:(?:комплект|набор)\s+(?:зип\b|запасн[а-яё]*\s+част[а-яё]*\b)|"
    r"зип\b(?:\s|:|-|$)|ремкомплект[а-яё]*\b|"
    r"ремонтн[а-яё]*\s+комплект[а-яё]*\b|"
    r"запасн[а-яё]*\s+част[а-яё]*\b)",
    re.IGNORECASE,
)
_DRAWING_REFERENCE = r"(?:чертеж[а-яё]*|эскиз[а-яё]*|макет[а-яё]*)"
_DRAWING_PRODUCT_PATTERN = re.compile(
    rf"\b(?:изготовлени[ея]\s+(?:детал[а-яё]*|продукц[а-яё]*|издели[а-яё]*)?\s*"
    rf"по\s+{_DRAWING_REFERENCE}|продукци[яи]\s+по\s+{_DRAWING_REFERENCE}|"
    rf"(?:изготавлива[а-яё]*|выполня[а-яё]*)[\s\S]{{0,100}}?"
    rf"(?:по|в\s+соответствии\s+с)\s+{_DRAWING_REFERENCE}|"
    rf"(?:по|в\s+соответствии\s+с)\s+{_DRAWING_REFERENCE}\s+заказчик[а-яё]*)\b",
    re.IGNORECASE,
)

_REQUIRED_ZIP_TERM = (
    r"(?:зип\b|ремкомплект[а-яё]*\b|ремонтн[а-яё]*\s+комплект[а-яё]*\b|"
    r"комплект[а-яё]*\s+запасн[а-яё]*\s+част[а-яё]*\b|"
    r"запасн[а-яё]*\s+част[а-яё]*\b)"
)
_REQUIRED_ZIP_SUPPLY_PATTERNS = (
    re.compile(
        rf"(?:комплектност[а-яё]*|комплект\s+поставк[а-яё]*|состав\s+поставк[а-яё]*|"
        rf"комплекту[ею]тс[яь])[\s\S]{{0,500}}?{_REQUIRED_ZIP_TERM}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_REQUIRED_ZIP_TERM}[\s\S]{{0,260}}?"
        r"(?:входит|включает|содержит|включен[а-яё]*|предусмотрен[а-яё]*|поставля[ею]тс[яь]|"
        r"комплекту[ею]тс[яь]|количеств[а-яё]*|\d+\s*(?:шт|комплект[а-яё]*))",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_REQUIRED_ZIP_TERM}[\s\S]{{0,360}}?"
        r"(?:наличи[ея]|обязательн[а-яё]*|требуется|предусмотрен[а-яё]*)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:должен|должна|должно|должны|обязан[а-яё]*|требуется)"
        r"[\s\S]{0,300}?(?:поставить|предоставить|передать|включать|содержать|"
        rf"комплектовать)[\s\S]{{0,220}}?{_REQUIRED_ZIP_TERM}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_REQUIRED_ZIP_TERM}\s*[:\-–—][\s\S]{{0,260}}?"
        r"(?:\d+\s*(?:шт|комплект[а-яё]*)|предохранител[а-яё]*|"
        r"наконечник[а-яё]*|фильтр[а-яё]*|ремн[а-яё]*|детал[а-яё]*)",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_REQUIRED_ZIP_TERM}[\s\S]{{0,260}}?"
        r"(?:част[а-яё]*\s+)?(?:комплектност[а-яё]*|комплект[а-яё]*\s+поставк[а-яё]*|"
        r"состав[а-яё]*\s+поставк[а-яё]*|состав[а-яё]*\s+комплект[а-яё]*)",
        re.IGNORECASE,
    ),
)
_REQUIRED_ZIP_COMPONENTS_PATTERN = _REQUIRED_ZIP_SUPPLY_PATTERNS[4]
_DOCUMENT_BLOCK_SPLIT_PATTERN = re.compile(
    r"(?m)^--- [^\n]*?\d+ ---\n(?=fileName:)"
)
_ZIP_TEMPLATE_DOCUMENT_NAME_PATTERN = re.compile(
    r"(?:\u0430\u043a\u0442\w*[^\n]{0,80}\u043f\u0440\u0438\u0435\u043c\w*[^\n]{0,80}\u043f\u0435\u0440\u0435\u0434\u0430\u0447\w*|"
    r"\u0444\u043e\u0440\u043c\w*\s+\u0430\u043a\u0442\w*|\u043e\u0431\u0440\u0430\u0437\u0435\u0446\w*|\u0448\u0430\u0431\u043b\u043e\u043d\w*)",
    re.IGNORECASE,
)
_OKPD_CODE_PATTERN = re.compile(
    r"\b(?:\u043e\u043a\u043f\u0434(?:\s*[- ]?2)?\s*[:№-]?\s*)?\d{2}\.\d{2}\.\d{2}(?:\.\d{1,3})?\b",
    re.IGNORECASE,
)
_ZIP_NON_MANDATORY_PATTERN = re.compile(
    r"(?:при\s+необходимости|по\s+запросу|по\s+согласованию|опциональн[а-яё]*|"
    r"по\s+отдельн[а-яё]*\s+заказ[а-яё]*|за\s+отдельн[а-яё]*\s+плат[а-яё]*|"
    r"не\s+(?:входит|включен[а-яё]*|требуется|поставля[ею]тс[яь])|"
    r"может\s+(?:быть\s+)?(?:поставлен[а-яё]*|включен[а-яё]*|"
    r"скомплектован[а-яё]*))",
    re.IGNORECASE,
)
_ZIP_PROHIBITED_OR_ABSENT_PATTERN = re.compile(
    rf"(?:запрещ[а-яё]*|не\s+допуска[а-яё]*|не\s+предусмотрен[а-яё]*|"
    rf"исключа[а-яё]*|без)[^.!?\n|]{{0,240}}?{_REQUIRED_ZIP_TERM}|"
    rf"{_REQUIRED_ZIP_TERM}[^.!?\n|]{{0,180}}?"
    r"(?:не\s+допуска[а-яё]*|не\s+предусмотрен[а-яё]*|не\s+требуется|"
    r"не\s+поставля[ею]тс[яь]|отсутству[ею]т|запрещ[а-яё]*)",
    re.IGNORECASE,
)
_ZIP_DOCUMENTATION_ONLY_PATTERN = re.compile(
    rf"(?:инструкц[а-яё]*|руководств[а-яё]*|документац[а-яё]*|паспорт[а-яё]*)"
    rf"[\s\S]{{0,140}}?{_REQUIRED_ZIP_TERM}|"
    rf"{_REQUIRED_ZIP_TERM}[\s\S]{{0,140}}?"
    r"(?:инструкц[а-яё]*|руководств[а-яё]*|документац[а-яё]*|паспорт[а-яё]*)",
    re.IGNORECASE,
)
_REMOTE_TERRITORY_PATTERN = re.compile(
    r"\b(?:республик[а-яё]*\s+саха(?:\s*\(якутия\))?|якут(?:ия|ск[а-яё]*)|"
    r"дагестан(?:ск[а-яё]*)?|калининград(?:ск[а-яё]*)?)\b",
    re.IGNORECASE,
)
_DELIVERY_LOCATION_CONTEXT_PATTERN = re.compile(
    r"\b(?:мест[оа]\s+поставк[аи]|адрес\s+(?:поставк[аи]|доставк[аи])|"
    r"мест[оа]\s+доставк[аи]|грузополучател[ья]|пункт\s+назначения|"
    r"поставк[аи]\s+(?:осуществляется|производится|выполняется)\s+(?:по\s+адресу|в)|"
    r"достав(?:ить|ка|ку|ки)\s+(?:по\s+адресу|в))\b",
    re.IGNORECASE,
)
_DELIVERY_FIELD_NAMES = (
    "deliveryNote",
    "deliveryAddress",
    "deliveryPlace",
    "deliveryRegion",
    "placeOfDelivery",
    "shippingAddress",
)
_MULTIPLE_BRANCHES_PATTERN = re.compile(
    r"\b(?:филиалы|филиалов|нескольк\w*\s+филиал\w*)\b",
    re.IGNORECASE,
)
_SME_PAYMENT_PATTERN = re.compile(
    r"\b(?:мсп|субъект\w*\s+малого\s+и\s+среднего\s+предпринимательств\w*|"
    r"самозанят\w*)\b",
    re.IGNORECASE,
)
_PAYMENT_TERM_DAYS_PATTERN = re.compile(
    r"(\d{1,4})\s*(?:рабоч(?:их|ие)?|календарн(?:ых|ые)?)?\s*д(?:ней|ня|ень)?\b",
    re.IGNORECASE,
)
_PAYMENT_DELAY_EVIDENCE_PATTERN = re.compile(
    r"(?:"
    r"отсрочк[а-яё]*\s+(?:платеж[а-яё]*|оплат[а-яё]*)"
    r"|(?:оплат[а-яё]*|расч[её]т[а-яё]*)[^.;\n]{0,120}?"
    r"(?:в\s+течение|не\s+более|не\s+позднее|через|по\s+истечении)"
    r")"
    r"[^\d.;\n]{0,80}(?P<days>\d+)\s*"
    r"(?:(?:рабоч|календарн)[а-яё]*)?\s*д(?:ней|ня|ень)?\b",
    re.IGNORECASE,
)
_DELIVERY_TERM_IN_PAYMENT_EVIDENCE_PATTERN = re.compile(
    r"срок[а-яё]*\s+(?:поставк[а-яё]*|доставк[а-яё]*)",
    re.IGNORECASE,
)

_CONSIGNMENT_DIRECT_PATTERN = re.compile(
    r"\b(?:консигнац[а-яё]*|консигнационн[а-яё]*\s+склад[а-яё]*)\b",
    re.IGNORECASE,
)
_CONSIGNMENT_STORAGE_PATTERN = re.compile(
    r"\b(?:ответственн[а-яё]*\s+хранени[а-яё]*|хранени[а-яё]*\s+у\s+покупател[а-яё]*)"
    r"[\s\S]{0,400}?(?:до\s+(?:момент[а-яё]*\s+)?(?:реализац[а-яё]*|"
    r"использовани[а-яё]*|выборк[а-яё]*|продаж[а-яё]*|оплат[а-яё]*)|"
    r"оплат[а-яё]*\s+по\s+мере\s+(?:реализац[а-яё]*|использовани[а-яё]*|выборк[а-яё]*))",
    re.IGNORECASE,
)
_CONSIGNMENT_EXCLUSION_PATTERN = re.compile(
    r"\b(?:отказ[а-яё]*\s+(?:от\s+)?(?:при[её]мк[а-яё]*|товар[а-яё]*)|"
    r"возврат[а-яё]*|замен[а-яё]*|дефект[а-яё]*|недостатк[а-яё]*|"
    r"рекламац[а-яё]*|претензи[а-яё]*|гарантийн[а-яё]*|"
    r"эксперт[а-яё]*|экспертиз[а-яё]*|"
    r"(?:проверк[а-яё]*|контрол[а-яё]*)\s+качеств[а-яё]*|"
    r"без\s+(?:необходим[а-яё]*\s+|сопроводительн[а-яё]*\s+)?документ[а-яё]*|"
    r"отсутстви[ея]\s+(?:необходим[а-яё]*\s+|сопроводительн[а-яё]*\s+)?документ[а-яё]*|"
    r"не\s+исполн[а-яё]*\s+(?:свои\s+)?обязательств[а-яё]*|"
    r"ненадлежащ[а-яё]*\s+(?:исполнени[а-яё]*|поставк[а-яё]*)|"
    r"нарушени[а-яё]*|расторжени[а-яё]*|прекращени[а-яё]*\s+договор[а-яё]*)\b",
    re.IGNORECASE,
)
_CONSIGNMENT_NEGATION_PATTERN = re.compile(
    r"\b(?:не\s+является|не\s+считается|без)\s+консигнац[а-яё]*\b",
    re.IGNORECASE,
)

_SUPPLY_WORK_TERM = (
    r"(?:шеф[-\s]?монтаж[а-яё]*|монтаж[а-яё]*|установк[а-яё]*|"
    r"пусконаладк[а-яё]*|пуско-наладк[а-яё]*|наладк[а-яё]*|"
    r"пуск(?:а|у|ом)?|ввод\s+в\s+эксплуатацию)"
)
_SUPPLIER_TERM = r"(?:поставщик[а-яё]*|подрядчик[а-яё]*|исполнител[а-яё]*)"
_SUPPLY_WORK_EXECUTION_VERB = (
    r"(?:выполн(?:ить|яет|яют)|осуществ(?:ить|ляет|ляют)|произвест(?:и|ёт|ут)|"
    r"провест(?:и|ёт|ут)|обеспеч(?:ить|ивает|ивают)\s+(?:выполнени[ея]|проведени[ея]))"
)
_SUPPLY_WORK_PATTERNS = (
    re.compile(
        rf"{_SUPPLIER_TERM}\s+(?:(?:обязан[а-яё]*|должен|должна|должно|должны)"
        rf"[\s\S]{{0,100}}?)?{_SUPPLY_WORK_EXECUTION_VERB}"
        rf"[\s\S]{{0,100}}?{_SUPPLY_WORK_TERM}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_SUPPLY_WORK_TERM}[\s\S]{{0,140}}?"
        r"(?:выполняется|осуществляется|производится|обеспечивается)\s+"
        rf"{_SUPPLIER_TERM}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_SUPPLY_WORK_TERM}[\s\S]{{0,140}}?"
        r"(?:выполняет|осуществляет|производит|обеспечивает)\s+"
        rf"{_SUPPLIER_TERM}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"{_SUPPLY_WORK_TERM}[\s\S]{{0,140}}?"
        r"(?:входит|включен[а-яё]*)\s+в\s+"
        r"(?:предмет|объ[её]м|комплект)\s+поставк[а-яё]*",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:предмет|объ[её]м|комплект)\s+поставк[а-яё]*"
        r"[\s\S]{0,140}?(?:включает|содержит|предусматривает)[\s\S]{0,80}?"
        rf"{_SUPPLY_WORK_TERM}",
        re.IGNORECASE,
    ),
)
_SUPPLY_WORK_DOCUMENTATION_PATTERN = re.compile(
    rf"(?:инструкц[а-яё]*|руководств[а-яё]*|документац[а-яё]*|паспорт[а-яё]*|"
    rf"регламент[а-яё]*|схем[а-яё]*)[\s\S]{{0,120}}?{_SUPPLY_WORK_TERM}|"
    rf"{_SUPPLY_WORK_TERM}[\s\S]{{0,120}}?"
    r"(?:инструкц[а-яё]*|руководств[а-яё]*|документац[а-яё]*|паспорт[а-яё]*|"
    r"регламент[а-яё]*|схем[а-яё]*)",
    re.IGNORECASE,
)
_SUPPLY_WORK_DOCUMENT_TRANSFER_PATTERN = re.compile(
    rf"{_SUPPLIER_TERM}[\s\S]{{0,100}}?"
    r"(?:предоставить|предоставляет|передать|передает|приложить|прилагает)"
    r"[\s\S]{0,160}?(?:инструкц[а-яё]*|руководств[а-яё]*|документац[а-яё]*|"
    r"паспорт[а-яё]*|регламент[а-яё]*|схем[а-яё]*)"
    rf"[\s\S]{{0,220}}?{_SUPPLY_WORK_TERM}|"
    r"(?:инструкц[а-яё]*|руководств[а-яё]*|документац[а-яё]*|"
    r"паспорт[а-яё]*|регламент[а-яё]*|схем[а-яё]*)"
    rf"[\s\S]{{0,180}}?{_SUPPLY_WORK_TERM}[\s\S]{{0,120}}?"
    r"(?:предоставить|предоставляет|передать|передает|приложить|прилагает)",
    re.IGNORECASE,
)
_SUPPLY_WORK_EXPLICIT_EXECUTION_PATTERN = re.compile(
    rf"{_SUPPLIER_TERM}[\s\S]{{0,120}}?{_SUPPLY_WORK_EXECUTION_VERB}"
    rf"[\s\S]{{0,100}}?{_SUPPLY_WORK_TERM}|"
    rf"{_SUPPLY_WORK_TERM}[\s\S]{{0,120}}?"
    r"(?:выполняется|осуществляется|производится|проводится)\s+"
    rf"{_SUPPLIER_TERM}",
    re.IGNORECASE,
)
_SUPPLY_WORK_COMPONENT_PATTERN = re.compile(
    r"\b(?:монтажн[а-яё]*\s+(?:комплект|рельс[а-яё]*|направляющ[а-яё]*|"
    r"креп[её]ж[а-яё]*|креплени[яе])|направляющ[а-яё]*\s+для\s+монтаж[а-яё]*|"
    r"(?:кабел[а-яё]*|шнур[а-яё]*)\s+(?:питани[яе]|подключени[яе]))\b",
    re.IGNORECASE,
)
_SUPPLY_WORK_CONCRETE_EXECUTION_PATTERN = re.compile(
    rf"{_SUPPLIER_TERM}[\s\S]{{0,120}}?{_SUPPLY_WORK_EXECUTION_VERB}"
    r"(?!\s+поставк[а-яё]*)"
    r"[\s\S]{0,100}?(?:шеф[-\s]?монтаж[а-яё]*|"
    r"монтаж[а-яё]*\b(?!\s+(?:комплект|рельс[а-яё]*|направляющ[а-яё]*|"
    r"креп[её]ж[а-яё]*|креплени[яе]))|установк[а-яё]*|"
    r"пуско?-?наладк[а-яё]*|ввод\s+в\s+эксплуатацию)",
    re.IGNORECASE,
)
_SUPPLY_WORK_EXCLUSION_PATTERN = re.compile(
    r"(?:эксперт[а-яё]*|экспертиз[а-яё]*|"
    r"(?:проверк[а-яё]*|контрол[а-яё]*)\s+качеств[а-яё]*|"
    r"гарантийн[а-яё\s]{0,40}случа[а-яё]*|"
    r"устранен[а-яё]*\s+(?:выявленн[а-яё]*\s+)?недостатк[а-яё]*|"
    r"дефект[а-яё]*|претензи[а-яё]*)",
    re.IGNORECASE,
)
_SUPPLY_WORK_NEGATION_PATTERN = re.compile(
    rf"(?:{_SUPPLY_WORK_TERM}[\s\S]{{0,50}}?не\s+(?:требуется|входит)|"
    rf"не\s+(?:требуется|предусмотрен[а-яё]*|входит)[\s\S]{{0,50}}?{_SUPPLY_WORK_TERM}|"
    r"без\s+монтаж[а-яё]*)",
    re.IGNORECASE,
)
_SUPPLY_WORK_CONDITIONAL_PATTERN = re.compile(
    rf"(?:если|в\s+случае\s+если|при\s+необходимости|при\s+условии)"
    rf"[\s\S]{{0,180}}?{_SUPPLY_WORK_TERM}|"
    rf"{_SUPPLY_WORK_TERM}[\s\S]{{0,100}}?"
    r"(?:если\s+(?:он|она|они)?\s*осуществляется|при\s+необходимости)",
    re.IGNORECASE,
)

_PAYMENT_DEPENDENCY_PATTERN = re.compile(
    r"(?:оплат[а-яё]*|расч[её]т[а-яё]*)[\s\S]{0,140}?"
    r"(?:только\s+)?(?:после|по\s+мере|при\s+условии|по\s+факту)"
    r"[\s\S]{0,140}?(?:оплат[а-яё]*|получени[ея]\s+денежн[а-яё]*\s+средств)"
    r"[\s\S]{0,100}?(?:генподрядчик[а-яё]*|госзаказчик[а-яё]*)",
    re.IGNORECASE,
)
_OPTIONAL_ADVANCE_PATTERN = re.compile(
    r"\b(?:аванс[а-яё]*|авансировани[а-яё]*)\b[\s\S]{0,220}?"
    r"(?:не\s+более|в\s+пределах|ограничен[а-яё]*|при\s+наличии)",
    re.IGNORECASE,
)
_ORGANIZER_CANCELLATION_PATTERN = re.compile(
    r"\b(?:отказ\s+(?:организатор[а-яё]*|заказчик[а-яё]*)\s+от\s+проведения"
    r"(?:\s+(?:тендер[а-яё]*|закупк[а-яё]*|процедур[а-яё]*))?|"
    r"(?:организатор[а-яё]*|заказчик[а-яё]*)\s+отказал[а-яё]*\s+от\s+проведения"
    r"\s+(?:тендер[а-яё]*|закупк[а-яё]*|процедур[а-яё]*)|"
    r"(?:закупк[а-яё]*|тендер[а-яё]*|процедур[а-яё]*)\s+отменен[а-яё]*)\b",
    re.IGNORECASE,
)

HIGH_VOLTAGE_REASON = "Номенклатура. Оборудование 35 кВ и выше"
_VOLTAGE_COMPONENT = r"\d{1,4}(?:[.,]\d+)?"
_POWER_SUFFIX_GUARD = r"(?!\s*(?:[·∙*×xх]\s*)?[аa]\b)"
_COMPOUND_VOLTAGE_PATTERN = re.compile(
    rf"\b(?P<values>{_VOLTAGE_COMPONENT}(?:\s*/\s*{_VOLTAGE_COMPONENT})+)"
    rf"\s*(?:кв|kv)\b{_POWER_SUFFIX_GUARD}",
    re.IGNORECASE,
)
_SINGLE_VOLTAGE_PATTERN = re.compile(
    rf"\b(?P<value>{_VOLTAGE_COMPONENT})\s*(?:кв|kv)\b{_POWER_SUFFIX_GUARD}",
    re.IGNORECASE,
)
_VOLTAGE_COMPONENT_PATTERN = re.compile(_VOLTAGE_COMPONENT)
_VOLTAGE_CONTEXT_PATTERN = re.compile(
    r"\b(?:напряжени[еяю]|"
    r"класс(?:а|у|ом)?\s+напряжения|вн|нн)\b",
    re.IGNORECASE,
)
_NON_VOLTAGE_KV_CONTEXT_PATTERN = re.compile(
    r"(?:коэффициент[а-яё\s]{0,80}|пропускн[а-яё]*\s+способност[а-яё]*\s*)$",
    re.IGNORECASE,
)
_TRANSFORMER_MODEL_PREFIX_PATTERN = re.compile(
    r"\b(?:\u0442\u043c\u0433\d*|\u0442\u0434\u043d\d*|\u0442\u0434\u0442\u043d\d*|\u0442\u0440\u0434\u043d\d*|"
    r"\u0442\u0441\u0437\u043b?\d*|\u0442\u043c\u043d\d*|\u0442\u043c\u0437\d*|\u0442\u0434\u0446\d*)\s*[-\u2013\u2014]?\s*$",
    re.IGNORECASE,
)
_NON_ELECTRICAL_SITE_PRODUCT_PATTERN = re.compile(
    r"\b(?:жил[а-яё]*\s+модул[а-яё]*|блок[-\s]?контейнер[а-яё]*|"
    r"бытовк[а-яё]*|модульн[а-яё]*\s+(?:здани[а-яё]*|помещени[а-яё]*)|"
    r"контейнерн[а-яё]*\s+(?:здани[а-яё]*|помещени[а-яё]*))\b",
    re.IGNORECASE,
)
_NON_HIGH_VOLTAGE_EQUIPMENT_PRODUCT_PATTERN = re.compile(
    r"\b(?:\u0438\u0437\u043e\u043b\u044f\u0442\u043e\u0440[\u0430-\u044f\u0451]*|"
    r"\u0438\u0437\u043e\u043b\u0438\u0440\u0443\u044e\u0449[\u0430-\u044f\u0451]*|"
    r"\u0430\u0440\u043c\u0430\u0442\u0443\u0440[\u0430-\u044f\u0451]*|\u043a\u0440\u0435\u043f[\u0435\u0451]\u0436[\u0430-\u044f\u0451]*|"
    r"\u043c\u0435\u0442\u0438\u0437[\u0430-\u044f\u0451]*|\u0437\u0430\u0436\u0438\u043c[\u0430-\u044f\u0451]*|"
    r"\u043a\u043e\u043c\u043f\u043b\u0435\u043a\u0442\u0443\u044e\u0449[\u0430-\u044f\u0451]*|"
    r"\u0440\u0430\u0441\u0445\u043e\u0434\u043d[\u0430-\u044f\u0451]*)\b",
    re.IGNORECASE,
)
_VOLTAGE_SAFETY_INDICATOR_PATTERN = re.compile(
    r"\bуказател[а-яё]*\s+(?:(?:высок[а-яё]*|низк[а-яё]*|выс\.?|низ\.?)\s*)?"
    r"напр(?:яжени[а-яё]*)?\b|\bувни\s*[-–—]?\s*\d",
    re.IGNORECASE,
)
_SUBSTATION_DESTINATION_PATTERN = re.compile(
    r"\b(?:для|на|в)\s+(?:пс\b|подстанци[а-яё]*)[\s\S]{0,80}?"
    r"\d{2,4}(?:[.,]\d+)?(?:\s*/\s*\d{1,4}(?:[.,]\d+)?)*\s*(?:кв|kv)\b",
    re.IGNORECASE,
)
_SITE_OBJECT_LABEL_PATTERN = re.compile(
    r"\b(?:\u043f\u0441|\u043f\u043e\u0434\u0441\u0442\u0430\u043d\u0446\u0438[\u044f\u0438\u0435\u044e\u0439]|"
    r"\u043b\u044d\u043f|\u0432\u043b|\u043b\u0438\u043d\u0438\u044f\s+\u044d\u043b\u0435\u043a\u0442\u0440\u043e\u043f\u0435\u0440\u0435\u0434\u0430\u0447[\u0438\u0435])\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class HardReason:
    reason: str
    evidence: str
    priority: int

    def as_dict(self) -> dict[str, Any]:
        return {"reason": self.reason, "evidence": self.evidence[:1000], "priority": self.priority}


def _documentation_unavailable_decision(
    fields: dict[str, Any],
    meta: dict[str, Any],
    hard_reasons: list[HardReason],
    documentation_reason: HardReason,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Keep unavailable documentation in the manual Seldon queue, not rejected."""
    fields["tenderStatus"] = "Загружен Seldon"
    fields.pop("tenderStatusReason", None)
    fields.pop("tenderStatusNote", None)
    meta["tenderStatus"] = {
        "source": "Документация недоступна",
        "confidence": "low",
        "evidence": documentation_reason.evidence[:1200],
    }
    meta.pop("tenderStatusReason", None)
    meta.pop("tenderStatusNote", None)
    return fields, meta, {
        "status": "Загружен Seldon",
        "reason": None,
        "note": "",
        "confidence": "low",
        "reasonOrigin": "documentation_unavailable",
        "counterpartyRequiresWork": False,
        "counterpartyAdvisoryOnly": True,
        "hardReasons": [item.as_dict() for item in hard_reasons],
        "manualReviewReasons": [],
        "semanticHardReasonReviews": [],
        "semanticManualReviewReasons": [],
        "dismissedHardReasons": [],
        "hardReasonReviews": [],
        "hardNonAssortmentReasons": [],
        "additionalReasons": [],
    }


def unwrap(value: Any) -> Any:
    return value.get("value") if isinstance(value, dict) and "value" in value else value


def parse_money(value: Any) -> float | None:
    value = unwrap(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if value >= 0 else None
    text = str(value or "").lower().replace("\xa0", " ").strip()
    if not text:
        return None
    multiplier = 1.0
    if re.search(r"\bмлрд", text):
        multiplier = 1_000_000_000
    elif re.search(r"\bмлн", text):
        multiplier = 1_000_000
    cleaned = re.sub(r"[^0-9,.-]", "", text.replace(" ", "")).rstrip(".,")
    if not cleaned or not re.search(r"\d", cleaned):
        return None
    comma, dot = cleaned.rfind(","), cleaned.rfind(".")
    if comma >= 0 and dot >= 0:
        decimal = "," if comma > dot else "."
        thousands = "." if decimal == "," else ","
        cleaned = cleaned.replace(thousands, "").replace(decimal, ".")
    elif comma >= 0:
        decimals = len(cleaned) - comma - 1
        cleaned = cleaned.replace(",", "." if 0 < decimals <= 2 else "")
    elif dot >= 0 and not (0 < len(cleaned) - dot - 1 <= 2):
        cleaned = cleaned.replace(".", "")
    try:
        number = float(cleaned) * multiplier
    except ValueError:
        return None
    return number if number >= 0 else None


def parse_date(value: Any) -> date | None:
    value = unwrap(value)
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(text[:10], pattern).date()
        except ValueError:
            continue
    return None


def add_months(value: date, months: int) -> date:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def _snippet(text: str, match: re.Match[str], radius: int = 180) -> str:
    return re.sub(r"\s+", " ", text[max(0, match.start() - radius): match.end() + radius]).strip()


def _work_context(text: str, match: re.Match[str], maximum_length: int = 800) -> str:
    left = max(
        text.rfind(separator, 0, match.start())
        for separator in ("\n", ".", "!", "?")
    )
    right_candidates = [
        position
        for separator in ("\n", ".", "!", "?")
        if (position := text.find(separator, match.end())) >= 0
    ]
    right = min(right_candidates) if right_candidates else len(text)
    context = text[left + 1 : right]
    if len(context) > maximum_length:
        context = text[max(0, match.start() - 300) : match.end() + 300]
    return re.sub(r"\s+", " ", context).strip()


def _find_supply_work_evidence(text: str) -> str | None:
    for pattern in _SUPPLY_WORK_PATTERNS:
        for match in pattern.finditer(text or ""):
            context = _work_context(text, match)
            if _SUPPLY_WORK_EXCLUSION_PATTERN.search(context):
                continue
            if _SUPPLY_WORK_NEGATION_PATTERN.search(context):
                continue
            if _SUPPLY_WORK_CONDITIONAL_PATTERN.search(context):
                continue
            explicit_execution = _SUPPLY_WORK_EXPLICIT_EXECUTION_PATTERN.search(
                context
            )
            # A template can say that mounting is included in a subject or a
            # price without assigning the work to this supplier.  This refusal
            # reason needs a direct supplier/contractor execution statement.
            if not explicit_execution:
                continue
            # Mounting kits, rails, guides and connection cables are physical
            # product components. A broad phrase such as "execute the supply,
            # including mounting kits" must not be treated as work.
            if (
                _SUPPLY_WORK_COMPONENT_PATTERN.search(context)
                and not _SUPPLY_WORK_CONCRETE_EXECUTION_PATTERN.search(context)
            ):
                continue
            if (
                _SUPPLY_WORK_DOCUMENT_TRANSFER_PATTERN.search(context)
                and not explicit_execution
            ):
                continue
            if (
                _SUPPLY_WORK_DOCUMENTATION_PATTERN.search(context)
                and not explicit_execution
            ):
                continue
            return context
    return None


def _find_payment_dependency_evidence(text: str) -> str | None:
    source = text or ""
    for match in _PAYMENT_DEPENDENCY_PATTERN.finditer(source):
        context = _work_context(source, match, maximum_length=1200)
        if _OPTIONAL_ADVANCE_PATTERN.search(context):
            continue
        return context
    return None


def _find_organizer_cancellation_evidence(text: str) -> str | None:
    source = text or ''
    for match in _ORGANIZER_CANCELLATION_PATTERN.finditer(source):
        # A title such as "9. Отказ заказчика от проведения закупки" is a
        # frequent boilerplate section in procurement documentation.  The
        # former sentence-only context ends at the dot in "9.", leaving the
        # LLM with the title but without the following conditional wording
        # ("заказчик вправе отказаться ...").  Inspect a wider fragment before
        # accepting the keyword hit as an actual cancellation.
        extended_context = source[
            max(0, match.start() - 300) : min(len(source), match.end() + 1200)
        ]
        if re.search(
            r'\b(?:вправе|имеет\s+право|может|в\s+случае|при\s+условии)\b|'
            r'\b(?:право|порядок)\s+(?:заказчика|организатора)\s+'
            r'(?:на\s+)?(?:отказ|отмен[ау])\b|'
            r'\bдо\s+(?:наступления\s+)?(?:даты\s+и\s+времени\s+)?'
            r'окончания\s+срока\s+подачи\s+заявок\b',
            extended_context,
            re.IGNORECASE,
        ):
            continue
        context = _work_context(source, match, maximum_length=1000)
        return context
    return None


def _find_consignment_evidence(text: str) -> str | None:
    """Return only planned consignment/storage terms, not acceptance remedies."""
    source = text or ""
    for match in _CONSIGNMENT_DIRECT_PATTERN.finditer(source):
        context = _work_context(source, match, maximum_length=1200)
        if _CONSIGNMENT_NEGATION_PATTERN.search(context):
            continue
        return context

    for match in _CONSIGNMENT_STORAGE_PATTERN.finditer(source):
        context = _work_context(source, match, maximum_length=1200)
        if _CONSIGNMENT_EXCLUSION_PATTERN.search(context):
            continue
        return context
    return None


def _find_remote_delivery_evidence(
    fields: dict[str, Any],
    all_text: str,
) -> str | None:
    """Require a delivery location; customer/organizer registration is insufficient."""
    for field_name in _DELIVERY_FIELD_NAMES:
        field_text = re.sub(
            r"\s+",
            " ",
            str(_field(fields, field_name) or ""),
        ).strip()
        match = _REMOTE_TERRITORY_PATTERN.search(field_text)
        if match:
            return f"{field_name}: {field_text[:1000]}"

    source = all_text or ""
    for match in _REMOTE_TERRITORY_PATTERN.finditer(source):
        context = _work_context(source, match, maximum_length=1000)
        if _DELIVERY_LOCATION_CONTEXT_PATTERN.search(context):
            return context
    return None


def _has_multiple_delivery_branches(fields: dict[str, Any], all_text: str) -> bool:
    """Return true only where a delivery-related remote location is part of branches."""
    delivery_values = "\n".join(
        str(_field(fields, field_name) or "")
        for field_name in _DELIVERY_FIELD_NAMES
    )
    return bool(
        _MULTIPLE_BRANCHES_PATTERN.search(delivery_values.strip() or all_text or "")
    )


def _find_sme_payment_term(text: str) -> tuple[int, str] | None:
    """Find a payment term explicitly available to an SME or self-employed supplier."""
    normalized = re.sub(r"\s+", " ", str(text or "")).strip()
    candidates: list[tuple[int, str]] = []
    for clause in re.split(r"(?<=[.;])|\n", normalized):
        if not _SME_PAYMENT_PATTERN.search(clause):
            continue
        for match in _PAYMENT_TERM_DAYS_PATTERN.finditer(clause):
            candidates.append((int(match.group(1)), clause[:500]))
    return min(candidates, key=lambda candidate: candidate[0]) if candidates else None


def _find_payment_delay_evidence(text: str) -> str | None:
    """Return a >=90-day payment term, never a delivery-table value.

    Spreadsheet parsers preserve each Excel row as a separate line.  Searching
    a whole workbook allowed a payment-column title and a ``90 days`` value
    from a distant delivery column to be combined into a false refusal.
    """
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    for index, line in enumerate(lines):
        # A header may precede its value in a compact table, but never borrow
        # a number from more distant rows.
        clause = " ".join(lines[index : index + 2])
        for match in _PAYMENT_DELAY_EVIDENCE_PATTERN.finditer(clause):
            if int(match.group("days")) < 90:
                continue
            if _DELIVERY_TERM_IN_PAYMENT_EVIDENCE_PATTERN.search(match.group(0)):
                continue
            return re.sub(r"\s+", " ", match.group(0)).strip()[:900]
    return None


def _find_required_zip_supply_evidence(text: str) -> str | None:
    """Return mandatory physical ZIP included in the supply, not optional/document-only mentions."""
    raw = text or ""
    # The deterministic combined text retains file boundaries.  A standard
    # acceptance-act form can list a placeholder for spare parts even where
    # the actual technical specification contains no such requirement.  It is
    # not tender evidence and must not reject a purchase of the main product.
    blocks = _DOCUMENT_BLOCK_SPLIT_PATTERN.split(raw)
    for block in blocks:
        source = block
        name_match = re.match(r"fileName:\s*([^\n]+)", block)
        source_name = name_match.group(1) if name_match else ""
        if source_name and _ZIP_TEMPLATE_DOCUMENT_NAME_PATTERN.search(source_name):
            continue
        for pattern in _REQUIRED_ZIP_SUPPLY_PATTERNS:
            for match in pattern.finditer(source):
                zip_term = _REQUIRED_ZIP_TERM_PATTERN.search(match.group(0))
                if zip_term and _zip_term_is_okpd_classifier(
                    source,
                    match.start() + zip_term.start(),
                ):
                    # An OKPD2 label can use "комплектующие (запасные части)".
                    # It is a classifier, not a required physical supply component.
                    continue
                context = _work_context(source, match, maximum_length=1400)
                prefix = source[max(0, match.start() - 240):match.start()]
                same_clause_prefix = re.split(r"[.!?\n|]", prefix)[-1]
                if _ZIP_PROHIBITED_OR_ABSENT_PATTERN.search(
                    same_clause_prefix + match.group(0)
                ):
                    continue
                if _ZIP_NON_MANDATORY_PATTERN.search(context):
                    continue
                if (
                    _ZIP_DOCUMENTATION_ONLY_PATTERN.search(context)
                    and not _REQUIRED_ZIP_COMPONENTS_PATTERN.search(context)
                ):
                    continue
                return context[:1200]
    return None


_REQUIRED_ZIP_TERM_PATTERN = re.compile(_REQUIRED_ZIP_TERM, re.IGNORECASE)


def _zip_term_is_okpd_classifier(source: str, term_start: int) -> bool:
    """Return whether a ZIP keyword is in an OKPD2 classifier table cell."""
    line_start = source.rfind("\n", 0, term_start) + 1
    line_end = source.find("\n", term_start)
    if line_end < 0:
        line_end = len(source)
    row = source[line_start:line_end]
    term_offset = term_start - line_start
    return bool(_OKPD_CODE_PATTERN.search(row[:term_offset]))


def _find_repair_kit_product_evidence(product_check: dict[str, Any]) -> str | None:
    details = product_check.get("details")
    if not isinstance(details, list):
        return None

    for fallback_index, detail in enumerate(details, start=1):
        if not isinstance(detail, dict):
            continue
        position_index = detail.get("positionIndex") or fallback_index
        seen: set[str] = set()
        for field_name in ("sourceProduct", "productQuery"):
            source_text = re.sub(
                r"\s+",
                " ",
                str(detail.get(field_name) or ""),
            ).strip()
            normalized = source_text.casefold()
            if not source_text or normalized in seen:
                continue
            seen.add(normalized)

            # Product extraction may retain a long table row. Only its leading
            # subject/name is authoritative; later columns often describe the
            # main product's completeness and may contain incidental "ЗИП:".
            subject = re.split(r"[|\n\r]", source_text, maxsplit=1)[0].strip()
            subject = subject[:500]
            if (
                _REPAIR_KIT_PRODUCT_PATTERN.search(subject)
                or _DRAWING_PRODUCT_PATTERN.search(subject)
            ):
                return f"Позиция {position_index}: {subject}"

        requirements = re.sub(
            r"\s+",
            " ",
            str(detail.get("sourceRequirements") or ""),
        ).strip()
        required_zip_evidence = _find_required_zip_supply_evidence(requirements)
        if required_zip_evidence:
            return (
                f"Позиция {position_index}, обязательный комплект поставки: "
                f"{required_zip_evidence[:900]}"
            )

        drawing_match = _DRAWING_PRODUCT_PATTERN.search(requirements)
        if drawing_match:
            evidence = _snippet(requirements, drawing_match, radius=260)
            return f"Позиция {position_index}, требования: {evidence[:900]}"
    return None


_ATOMIC_SAFETY_CLASS_CODE = r"([1-3])(?:\s*(?:[нзлоутh]{1,3}))?"
_ATOMIC_SAFETY_CLASS_PATTERNS = (
    re.compile(
        r"\bкласс\s+безопасности(?:\s+по\s+нп\s*[-–]?\s*001\s*[-–]?\s*15)?"
        rf"\s*[-:–—]?\s*{_ATOMIC_SAFETY_CLASS_CODE}\b"
        r"(?!\s*(?:[-–/,]\s*[1-4](?:\s*[нзлоутh]{1,3})?))",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b{_ATOMIC_SAFETY_CLASS_CODE}\s+класс(?:а)?\s+безопасности\b"
        r"(?!\s*(?:[-–/,]\s*[1-4](?:\s*[нзлоутh]{1,3})?))",
        re.IGNORECASE,
    ),
)


def _find_atomic_safety_class_evidence(text: str) -> str | None:
    """Find a supplied item's nuclear safety class 1–3 and its designation.

    The designation can be one, two or three letters from Н/З/Л/О/У/Т, for
    example 3Н, 2ЗО or 1НЗЛ. Class 4 is intentionally excluded: it is the
    class the company can supply. A range or generic list is not evidence of
    the required class for this procurement.
    """
    source = text or ""
    for pattern in _ATOMIC_SAFETY_CLASS_PATTERNS:
        match = pattern.search(source)
        if match is not None:
            return _snippet(source, match)
    return None


def _voltage_text_snippet(text: str, start: int, end: int, radius: int = 120) -> str:
    return re.sub(r"\s+", " ", text[max(0, start - radius): end + radius]).strip()


def _is_site_object_voltage_reference(text: str, start: int) -> bool:
    """Return whether a voltage belongs to a PS/line object, not the product.

    Product rows often retain the object name, e.g. ``IP-camera for PS 220
    kV``.  Its voltage class describes the installation site and must not
    trigger the high-voltage-equipment refusal reason.
    """
    prefix = text[max(0, start - 100):start]
    # Do not reach across a sentence/cell boundary: a new sentence can start
    # describing the actual purchased equipment and its own voltage class.
    prefix = re.split(r"[.;\n]", prefix)[-1]
    return bool(_SITE_OBJECT_LABEL_PATTERN.search(prefix))


def _extract_voltage_mentions(text: str) -> list[dict[str, Any]]:
    mentions: list[dict[str, Any]] = []
    compound_spans: list[tuple[int, int]] = []
    for match in _COMPOUND_VOLTAGE_PATTERN.finditer(text):
        prefix = text[max(0, match.start() - 140): match.start()]
        if _NON_VOLTAGE_KV_CONTEXT_PATTERN.search(prefix):
            continue
        compound_spans.append(match.span())
        components = _VOLTAGE_COMPONENT_PATTERN.findall(match.group("values"))
        prefix = text[max(0, match.start() - 80): match.start()]
        if len(components) >= 3 and _TRANSFORMER_MODEL_PREFIX_PATTERN.search(prefix):
            # Transformer model names commonly encode apparent power first:
            # TMG-1000/10/0.4 kV means 1000 kVA and voltages 10/0.4 kV.
            components = components[1:]
        for component in components:
            mentions.append(
                {
                    "voltageKv": float(component.replace(",", ".")),
                    "matchedText": match.group(0),
                    "start": match.start(),
                    "end": match.end(),
                }
            )

    for match in _SINGLE_VOLTAGE_PATTERN.finditer(text):
        if any(start <= match.start() and match.end() <= end for start, end in compound_spans):
            continue
        prefix = text[max(0, match.start() - 140): match.start()]
        if _NON_VOLTAGE_KV_CONTEXT_PATTERN.search(prefix):
            continue
        mentions.append(
            {
                "voltageKv": float(match.group("value").replace(",", ".")),
                "matchedText": match.group(0),
                "start": match.start(),
                "end": match.end(),
            }
        )
    return mentions


def _collect_product_voltage_mentions(product_check: dict[str, Any]) -> list[dict[str, Any]]:
    details = product_check.get("details")
    if not isinstance(details, list):
        return []

    collected: list[dict[str, Any]] = []
    seen: set[tuple[int, str, float, str]] = set()
    primary_fields = {"sourceProduct", "productQuery", "sourceRequirements"}
    for fallback_index, detail in enumerate(details, start=1):
        if not isinstance(detail, dict):
            continue
        position_index = detail.get("positionIndex") or fallback_index
        source_product = str(detail.get("sourceProduct") or "").strip()
        # The rule is about high-voltage equipment, not every material used
        # in a 35 kV circuit.  In particular, insulators and line fittings
        # retain their voltage rating but do not make the tender a purchase of
        # equipment 35 kV and above.
        if (
            _NON_HIGH_VOLTAGE_EQUIPMENT_PRODUCT_PATTERN.search(source_product)
            or _VOLTAGE_SAFETY_INDICATOR_PATTERN.search(source_product)
        ):
            continue
        seen_texts: set[str] = set()
        for source_field in (
            "sourceProduct",
            "productQuery",
            "sourceRequirements",
            "sourceEvidence",
        ):
            source_text = str(detail.get(source_field) or "").strip()
            normalized_text = re.sub(r"\s+", " ", source_text).casefold()
            if not source_text or normalized_text in seen_texts:
                continue
            seen_texts.add(normalized_text)
            for mention in _extract_voltage_mentions(source_text):
                if _is_site_object_voltage_reference(
                    source_text, int(mention["start"])
                ):
                    continue
                if (
                    _NON_ELECTRICAL_SITE_PRODUCT_PATTERN.search(source_text)
                    and _SUBSTATION_DESTINATION_PATTERN.search(source_text)
                ):
                    continue
                context = _voltage_text_snippet(
                    source_text,
                    int(mention["start"]),
                    int(mention["end"]),
                )
                if source_field not in primary_fields and not _VOLTAGE_CONTEXT_PATTERN.search(context):
                    continue
                key = (
                    int(position_index),
                    source_field,
                    float(mention["voltageKv"]),
                    str(mention["matchedText"]).casefold(),
                )
                if key in seen:
                    continue
                seen.add(key)
                collected.append(
                    {
                        "positionIndex": position_index,
                        "sourceProduct": source_product,
                        "sourceField": source_field,
                        "voltageKv": mention["voltageKv"],
                        "matchedText": mention["matchedText"],
                        "evidence": context,
                    }
                )
    return collected


def _add(reasons: list[HardReason], reason: str, evidence: str, priority: int) -> None:
    if not any(item.reason == reason for item in reasons):
        reasons.append(HardReason(reason, evidence, priority))


def _field(fields: dict[str, Any], name: str) -> Any:
    return unwrap(fields.get(name))


def _find_market_research_filename(
    document_context: dict[str, Any],
) -> str | None:
    file_names = document_context.get("marketingResearchFiles")
    if not isinstance(file_names, list):
        return None
    for value in file_names:
        file_name = str(value or "").strip()
        if _MARKET_RESEARCH_FILENAME_PATTERN.search(file_name):
            return file_name
    return None


def _find_market_research_text_evidence(text: str) -> tuple[str | None, str | None]:
    """Return market-research evidence unless the same tender is competitive.

    Generic wording in a form, template, or regulatory paragraph is not enough.
    A direct market-research purpose may be used only when no evidence says
    that this procedure selects a winner or concludes a contract.
    """
    source = text or ""
    competitive_match = _COMPETITIVE_PROCUREMENT_PATTERN.search(source)
    if competitive_match is not None:
        return None, _snippet(source, competitive_match)

    term_match = _MARKET_RESEARCH_TERM_PATTERN.search(source)
    if term_match is None:
        return None, None

    context = _work_context(source, term_match, maximum_length=1_000)
    if (
        _MARKET_RESEARCH_DIRECT_PURPOSE_PATTERN.search(context)
        or _MARKET_RESEARCH_CURRENT_PROCEDURE_PATTERN.search(context)
    ):
        return context, None
    return None, None


def calculate_hard_reasons(
    job: NormalizedJob,
    fields: dict[str, Any],
    product_check: dict[str, Any],
    all_text: str,
    *,
    document_context: dict[str, Any] | None = None,
) -> tuple[list[HardReason], dict[str, Any]]:
    reasons: list[HardReason] = []
    document_context = dict(document_context or {})

    coverage = product_check.get("coveragePercent")
    coverage_number = float(coverage) if isinstance(coverage, (int, float)) else None
    if INDIVISIBLE_LOT_REJECTION_ENABLED and product_check.get("hardReject") is True:
        _add(
            reasons,
            COVERAGE_REASON,
            product_check.get("summary") or "Проверка комплектования лота не пройдена.",
            5,
        )

    if document_context.get("documentationMissing") is True:
        _add(
            reasons,
            DOCUMENTATION_REASON,
            str(document_context.get("documentationNote") or "").strip()
            or (
                "Seldon не выдал документы после запроса: "
                f"code={document_context.get('apiCode')}; "
                f"{document_context.get('apiDescription') or 'документация отсутствует'}."
            ),
            25,
        )

    total = product_check.get("total")
    products_not_evaluated = (
        isinstance(total, (int, float)) and not isinstance(total, bool) and total <= 0
    ) or coverage_number is None
    if products_not_evaluated:
        _add(
            reasons,
            DOCUMENTATION_REASON,
            "Товарные позиции для проверки ассортимента не извлечены; "
            "coverage не рассчитан. Автоматическое согласование запрещено.",
            25,
        )

    duplicate = re.search(r"\b(дубль|дубликат|повторная\s+карточка|уже\s+загружен[ао]?)\b", all_text, re.I)
    if duplicate:
        _add(reasons, "Дубль", _snippet(all_text, duplicate), 10)

    if job.remaining_days is not None and job.remaining_days < 3:
        _add(
            reasons,
            DEADLINE_REASON,
            f"Колонка «Осталось дней»: {job.remaining_days}. Условие: remainingDays < 3.",
            15,
        )

    initial_price = parse_money(_field(fields, "initialPrice"))
    regulated_purchase = job.report_id in {1, 2}
    commercial_purchase = job.report_id == 3
    if (
        regulated_purchase
        and initial_price is not None
        and initial_price > 0
        and initial_price < 1_000_000
    ):
        _add(reasons, PRICE_REASON, f"НМЦК: {_field(fields, 'initialPrice')}", 20)

    total_price = product_check.get("supplyTotalPriceRub")
    if (
        commercial_purchase
        and product_check.get("supplyValueHardReject") is True
        and product_check.get("supplyValueThresholdApplicable") is True
        and product_check.get("priceEvaluationComplete") is True
        and product_check.get("coverageApproved") is True
        and isinstance(total_price, (int, float))
        and total_price < 1_000_000
    ):
        _add(reasons, PRICE_REASON, product_check.get("priceSummary") or str(total_price), 21)

    patterns: list[tuple[str, str, int]] = [
        (r"(?:частотн[а-я]*\s+(?:привод|преобразователь)|пч)[\s\S]{0,120}\b(?:6|10|6\s*[-–]\s*10)\s*к\s*в\b",
         "Номенклатура. Частотный привод 6–10 кВ", 60),
        (r"\b(военн[а-я]*\s+при[её]мк[а-я]*|при[её]мк[а-я]*\s+военн[а-я]*\s+представитель|контрол[ья]\s+военн[а-я]*\s+представитель)\b",
         "Номенклатура. Военная приемка", 70),
        (r"\b(атомн[а-я]*\s+при[её]мк[а-я]*|при[её]мк[а-я]*\s+для\s+о(?:бъект|иаэ)|класс\s+безопасности\s+[1-4])\b",
         "Номенклатура. Атомная приемка", 75),
        (r"(?:мопп|менеджер)[\s\S]{0,120}(?:пода[её]т|подача)[\s\S]{0,100}(?:самостоятельно|без\s+эцп)",
         "Оргвопросы. МОПП подается самостоятельно (подача без ЭЦП)", 16),
        (r"\b(закрыт(?:ый|ая)\s+(?:тендер|закупка)|не\s+прошли\s+квалификац)\b",
         "Оргвопросы. Закрытый тендер / Не прошли квалификацию", 90),
    ]
    for pattern, reason, priority in patterns:
        match = re.search(pattern, all_text, re.I)
        if match:
            matched_text = match.group(0)
            if (
                "атом" in reason.lower()
                and "класс" in matched_text.lower()
                and _find_atomic_safety_class_evidence(matched_text) is None
            ):
                # The legacy pattern also matches class 4.  It is a supplied
                # class and must not create an atomic-acceptance rejection.
                continue
            _add(reasons, reason, _snippet(all_text, match), priority)

    atomic_safety_class_evidence = _find_atomic_safety_class_evidence(all_text)
    if atomic_safety_class_evidence:
        _add(
            reasons,
            "Номенклатура. Атомная приемка",
            atomic_safety_class_evidence,
            75,
        )

    payment_dependency_evidence = _find_payment_dependency_evidence(all_text)
    if payment_dependency_evidence:
        _add(reasons, PAYMENT_DEPENDENCY_REASON, payment_dependency_evidence, 30)

    organizer_cancellation_evidence = _find_organizer_cancellation_evidence(all_text)
    if organizer_cancellation_evidence:
        _add(
            reasons,
            ORGANIZER_CANCELLATION_REASON,
            organizer_cancellation_evidence,
            91,
        )

    remote_delivery_evidence = _find_remote_delivery_evidence(fields, all_text)
    remote_territory_requires_review = bool(
        remote_delivery_evidence
        and _has_multiple_delivery_branches(fields, all_text)
    )
    if remote_territory_requires_review:
        _add(
            reasons,
            REMOTE_TERRITORY_REVIEW_REASON,
            remote_delivery_evidence,
            40,
        )
    elif remote_delivery_evidence:
        _add(
            reasons,
            REMOTE_TERRITORY_REASON,
            remote_delivery_evidence,
            40,
        )

    consignment_evidence = _find_consignment_evidence(all_text)
    if consignment_evidence:
        _add(reasons, CONSIGNMENT_REASON, consignment_evidence, 45)

    repair_kit_evidence = (
        _find_repair_kit_product_evidence(product_check)
        or _find_required_zip_supply_evidence(all_text)
    )
    if repair_kit_evidence:
        _add(reasons, REPAIR_KIT_REASON, repair_kit_evidence, 65)

    market_research_match = _MARKET_RESEARCH_TERM_PATTERN.search(all_text)
    market_research_evidence, competitive_procurement_evidence = (
        _find_market_research_text_evidence(all_text)
    )
    market_research_file_name = _find_market_research_filename(document_context)
    market_research_triggered = bool(
        market_research_file_name
        or (job.report_id == 3 and market_research_evidence)
    )
    if market_research_triggered:
        _add(
            reasons,
            MARKET_RESEARCH_REASON,
            (
                f"Название документа: {market_research_file_name}"
                if market_research_file_name
                else market_research_evidence
            ),
            18,
        )

    voltage_mentions = _collect_product_voltage_mentions(product_check)
    high_voltage_mention = next(
        (item for item in voltage_mentions if item["voltageKv"] >= 35),
        None,
    )
    if high_voltage_mention:
        voltage = float(high_voltage_mention["voltageKv"])
        voltage_text = f"{voltage:g}".replace(".", ",")
        source_product = high_voltage_mention.get("sourceProduct") or ""
        product_label = f" «{source_product}»" if source_product else ""
        evidence = (
            f"Товарная позиция {high_voltage_mention['positionIndex']}"
            f"{product_label}: "
            f"в поле {high_voltage_mention['sourceField']} найдено "
            f"напряжение {voltage_text} кВ. "
            f"Фрагмент: {high_voltage_mention['evidence']}"
        )
        _add(reasons, HIGH_VOLTAGE_REASON, evidence, 55)

    if is_decision_reason_enabled(PAYMENT_DELAY_REASON):
        sme_payment_term = _find_sme_payment_term(all_text)
        if not (sme_payment_term and sme_payment_term[0] < 90):
            payment_delay_evidence = _find_payment_delay_evidence(all_text)
            if payment_delay_evidence:
                _add(reasons, PAYMENT_DELAY_REASON, payment_delay_evidence, 35)

    created = parse_date(_field(fields, "dateCreated")) or date.today()
    delivery = parse_date(_field(fields, "deliveryDate"))
    delivery_days = parse_money(_field(fields, "deliveryDays"))
    if delivery is None and delivery_days and delivery_days > 0:
        delivery = created + timedelta(days=int(delivery_days + 0.999999))
    delivery_limit = add_months(created, 18)
    if delivery and delivery > delivery_limit:
        _add(
            reasons,
            DELIVERY_DEADLINE_REASON,
            f"Дата заведения: {created}; предел 18 месяцев: {delivery_limit}; поставка: {delivery}",
            32,
        )

    supply_work_evidence = _find_supply_work_evidence(all_text)
    if supply_work_evidence:
        _add(reasons, SUPPLY_WORK_REASON, supply_work_evidence, 80)

    reasons.sort(key=lambda item: item.priority)
    checks = {
        "initialPriceNumeric": initial_price,
        "priceThresholdCheck": {
            "reportId": job.report_id,
            "mode": (
                "initial_price_only"
                if regulated_purchase
                else "calculated_qdrant_price_times_quantity"
                if commercial_purchase
                else "not_configured"
            ),
            "initialPriceNumeric": initial_price,
            "calculatedSupplyValueRub": product_check.get("supplyTotalPriceRub"),
            "calculatedValueInformationalOnly": regulated_purchase,
            "thresholdRub": 1_000_000,
        },
        "submissionDeadlineCheck": {
            "source": "Seldon / колонка «Осталось дней»",
            "remainingDays": job.remaining_days,
            "thresholdExclusive": 3,
            "comparison": "remainingDays < 3",
            "triggered": job.remaining_days is not None and job.remaining_days < 3,
        },
        "productCoverageCheck": {
            "enabled": INDIVISIBLE_LOT_REJECTION_ENABLED,
            "coveragePercent": coverage_number,
            "coverageRule": product_check.get("coverageRule"),
            "lotDivisible": product_check.get("lotDivisible"),
            "approvalThresholdInclusive": product_check.get("approvalThresholdInclusive"),
            "minimumSuppliedPositions": product_check.get("minimumSuppliedPositions"),
            "approved": product_check.get("coverageApproved") is True,
            "wouldTrigger": product_check.get("hardReject") is True,
            "triggered": (
                INDIVISIBLE_LOT_REJECTION_ENABLED
                and product_check.get("hardReject") is True
            ),
            "quantityAdjustedTotalComplete": product_check.get("priceEvaluationComplete") is True,
            "decisionEligible": product_check.get("coverageDecisionEligible") is not False,
        },
        "productValidationCheck": {
            "reviewRequested": (
                (product_check.get("validation") or {}).get("reviewRequested") is True
                if isinstance(product_check.get("validation"), dict)
                else False
            ),
            "manualReviewRequired": (
                (product_check.get("validation") or {}).get("requiresManualReview") is True
                if isinstance(product_check.get("validation"), dict)
                else False
            ),
            "unresolved": (
                (product_check.get("validation") or {}).get("unresolved", [])
                if isinstance(product_check.get("validation"), dict)
                else []
            ),
        },
        "documentationCheck": {
            **document_context,
            "productsExtracted": not products_not_evaluated,
            "automaticApprovalAllowed": not products_not_evaluated
            and document_context.get("documentationMissing") is not True
            and product_check.get("coverageDecisionEligible") is not False,
        },
        "highVoltageCheck": {
            "source": "productCheck.details / structured tender positions",
            "thresholdInclusiveKv": 35,
            "parsedVoltages": voltage_mentions[:100],
            "triggered": high_voltage_mention is not None,
        },
        "repairKitCheck": {
            "source": (
                "productCheck.details.sourceProduct/productQuery/sourceRequirements "
                "/ mandatory ZIP evidence in combined document text"
            ),
            "scope": (
                "ZIP/repair kit as product or mandatory physical supply component; "
                "drawing/sketch/layout in product subject or requirements"
            ),
            "evidence": repair_kit_evidence,
            "triggered": repair_kit_evidence is not None,
        },
        "remoteTerritoryCheck": {
            "source": "structured delivery fields / explicit delivery-location context",
            "customerOrOrganizerRegionAccepted": False,
            "evidence": remote_delivery_evidence,
            "triggered": bool(
                remote_delivery_evidence and not remote_territory_requires_review
            ),
            "requiresManualReview": remote_territory_requires_review,
        },
        "consignmentCheck": {
            "source": "strict deterministic evidence validator",
            "excludedRemedyContexts": [
                "refusal",
                "return_or_replacement",
                "defect_or_claim",
                "missing_documents",
                "expertise_or_quality_check",
            ],
            "evidence": consignment_evidence,
            "triggered": consignment_evidence is not None,
        },
        "marketResearchCheck": {
            "reportId": job.report_id,
            "commercialOnly": True,
            "detectedInText": market_research_match is not None,
            "directPurposeEvidence": market_research_evidence,
            "competitiveProcurementEvidence": competitive_procurement_evidence,
            "suppressedByCompetitiveProcurement": competitive_procurement_evidence is not None,
            "detectedInFileName": market_research_file_name is not None,
            "fileName": market_research_file_name,
            "fileNameOverride": True,
            "rejectionApplicable": job.report_id == 3 or market_research_file_name is not None,
            "triggered": market_research_triggered,
        },
        "deliveryDeadlineCheck": {
            "createdDate": created.isoformat(),
            "deliveryDate": delivery.isoformat() if delivery else None,
            "maximumPeriodMonths": 18,
            "limitDate": delivery_limit.isoformat(),
            "exceedsMaximum": bool(delivery and delivery > delivery_limit),
        },
    }
    return reasons, checks


def apply_final_decision(
    *,
    fields: dict[str, Any],
    meta: dict[str, Any],
    product_check: dict[str, Any],
    hard_reasons: list[HardReason],
    counterparty_lookup: dict[str, Any],
    llm_decision: LlmDecision | None,
    report_id: int | None = None,
    market_research_suppressed_by_competitive_procurement: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    fields = dict(fields)
    meta = dict(meta)
    hard_reasons = [item for item in hard_reasons if is_decision_reason_enabled(item.reason)]
    documentation_reason = next(
        (item for item in hard_reasons if item.reason == DOCUMENTATION_REASON),
        None,
    )
    if documentation_reason is not None:
        return _documentation_unavailable_decision(
            fields, meta, hard_reasons, documentation_reason
        )
    counterparty_requires_work = counterparty_lookup.get("status") != "matched"
    deterministic_market_research = any(
        item.reason == MARKET_RESEARCH_REASON for item in hard_reasons
    )
    market_research_suppressed = (
        (report_id in {1, 2} and not deterministic_market_research)
        or (
            market_research_suppressed_by_competitive_procurement
            and not deterministic_market_research
        )
    )
    product_validation = product_check.get("validation")
    validation_requires_review = bool(
        isinstance(product_validation, dict)
        and product_validation.get("requiresManualReview") is True
    )
    remote_territory_manual_reasons = [
        item
        for item in hard_reasons
        if item.reason == REMOTE_TERRITORY_REVIEW_REASON
    ]
    hard = sorted(
        (
            item
            for item in hard_reasons
            if item.reason != REMOTE_TERRITORY_REVIEW_REASON
            if not (
                market_research_suppressed
                and item.reason == MARKET_RESEARCH_REASON
            )
            and not (
                not INDIVISIBLE_LOT_REJECTION_ENABLED
                and item.reason == INDIVISIBLE_REASON
            )
        ),
        key=lambda item: item.priority,
    )
    semantic_reviews = {
        review.reason: review
        for review in (llm_decision.hardReasonReviews if llm_decision else [])
        if review.reason in SEMANTIC_REVIEWABLE_HARD_REASONS
        and review.rationale.strip()
    }
    dismissed_hard_reasons = [
        item
        for item in hard
        if (
            (review := semantic_reviews.get(item.reason)) is not None
            and review.verdict == "dismiss"
            and review.confidence == "high"
        )
    ]
    semantic_manual_review_reasons = [
        item
        for item in hard
        if (
            (review := semantic_reviews.get(item.reason)) is not None
            and review.verdict == "manual_review"
            and review.confidence in {"medium", "high"}
        )
    ]
    reviewed_reason_names = {
        item.reason
        for item in (*dismissed_hard_reasons, *semantic_manual_review_reasons)
    }
    if reviewed_reason_names:
        hard = [item for item in hard if item.reason not in reviewed_reason_names]

    zip_hard_reason_dismissed = any(
        item.reason == REPAIR_KIT_REASON for item in dismissed_hard_reasons
    )

    confirmed_repair_kit_evidence = (
        None
        if zip_hard_reason_dismissed
        else _find_repair_kit_product_evidence(product_check)
    )
    if confirmed_repair_kit_evidence is None and not zip_hard_reason_dismissed:
        confirmed_repair_kit_evidence = next(
            (
                item.evidence
                for item in hard
                if item.reason == REPAIR_KIT_REASON
            ),
            None,
        )
    if (
        confirmed_repair_kit_evidence is None
        and not zip_hard_reason_dismissed
        and llm_decision
    ):
        for detected_reason in llm_decision.detectedReasons:
            if detected_reason.reason != REPAIR_KIT_REASON:
                continue
            confirmed_repair_kit_evidence = _find_required_zip_supply_evidence(
                detected_reason.evidence
            )
            if confirmed_repair_kit_evidence:
                break
    confirmed_consignment_evidence = next(
        (
            item.evidence
            for item in hard
            if item.reason == CONSIGNMENT_REASON
            and _find_consignment_evidence(item.evidence) is not None
        ),
        None,
    )
    confirmed_payment_dependency_evidence = next(
        (
            item.evidence
            for item in hard
            if item.reason == PAYMENT_DEPENDENCY_REASON
            and _find_payment_dependency_evidence(item.evidence) is not None
        ),
        None,
    )
    confirmed_payment_delay_evidence = next(
        (
            item.evidence
            for item in hard
            if item.reason == PAYMENT_DELAY_REASON
            and _find_payment_delay_evidence(item.evidence) is not None
        ),
        None,
    )
    confirmed_organizer_cancellation_evidence = next(
        (
            item.evidence
            for item in hard
            if item.reason == ORGANIZER_CANCELLATION_REASON
            and _find_organizer_cancellation_evidence(item.evidence) is not None
        ),
        None,
    )
    coverage_value = product_check.get("coveragePercent")
    product_total = product_check.get("total")
    if (
        coverage_value is None
        or (
            isinstance(product_total, (int, float))
            and not isinstance(product_total, bool)
            and product_total <= 0
        )
    ) and not any(item.reason == DOCUMENTATION_REASON for item in hard):
        hard.append(
            HardReason(
                DOCUMENTATION_REASON,
                "Товарные позиции не извлечены либо coverage не рассчитан. "
                "Автоматическое согласование запрещено.",
                25,
            )
        )
        hard.sort(key=lambda item: item.priority)
    documentation_reason = next(
        (item for item in hard if item.reason == DOCUMENTATION_REASON),
        None,
    )
    if documentation_reason is not None:
        return _documentation_unavailable_decision(
            fields, meta, hard, documentation_reason
        )
    hard_non_coverage = [
        item
        for item in hard
        if item.reason not in {ASSORTMENT_REASON, COVERAGE_REASON}
    ]

    # Controlled reasons cannot be reintroduced by the LLM.
    allowed_detected = []
    if llm_decision:
        for item in llm_decision.detectedReasons:
            if item.reason not in REASONS or item.reason in {
                DEADLINE_REASON,
                DELIVERY_DEADLINE_REASON,
                ASSORTMENT_REASON,
                INDIVISIBLE_REASON,
                HIGH_VOLTAGE_REASON,
                PRICE_REASON,
                ACTUAL_COST_REASON,
                REMOTE_TERRITORY_REASON,
            }:
                continue
            if market_research_suppressed and item.reason == MARKET_RESEARCH_REASON:
                continue
            if (
                item.reason == REPAIR_KIT_REASON
                and confirmed_repair_kit_evidence is None
            ):
                continue
            if (
                item.reason == SUPPLY_WORK_REASON
                and _find_supply_work_evidence(item.evidence) is None
            ):
                continue
            if (
                item.reason == CONSIGNMENT_REASON
                and confirmed_consignment_evidence is None
            ):
                continue
            if (
                item.reason == PAYMENT_DEPENDENCY_REASON
                and confirmed_payment_dependency_evidence is None
            ):
                continue
            if (
                item.reason == PAYMENT_DELAY_REASON
                and confirmed_payment_delay_evidence is None
            ):
                continue
            if (
                item.reason == ORGANIZER_CANCELLATION_REASON
                and confirmed_organizer_cancellation_evidence is None
            ):
                continue
            if (
                product_check.get("coverageApproved") is True
                and re.search(r"ассортимент|номенклатур", item.evidence, re.I)
            ):
                continue
            allowed_detected.append(item)

    llm_primary = llm_decision.primaryReason if llm_decision else None
    invalid_supply_work_primary = (
        llm_primary == SUPPLY_WORK_REASON
        and not any(item.reason == SUPPLY_WORK_REASON for item in allowed_detected)
    )
    invalid_repair_kit_primary = (
        llm_primary == REPAIR_KIT_REASON
        and confirmed_repair_kit_evidence is None
    )
    invalid_consignment_primary = (
        llm_primary == CONSIGNMENT_REASON
        and confirmed_consignment_evidence is None
    )
    invalid_payment_dependency_primary = (
        llm_primary == PAYMENT_DEPENDENCY_REASON
        and confirmed_payment_dependency_evidence is None
    )
    invalid_payment_delay_primary = (
        llm_primary == PAYMENT_DELAY_REASON
        and confirmed_payment_delay_evidence is None
    )
    invalid_organizer_cancellation_primary = (
        llm_primary == ORGANIZER_CANCELLATION_REASON
        and confirmed_organizer_cancellation_evidence is None
    )
    if llm_primary not in REASONS or llm_primary in {
        DEADLINE_REASON,
        DELIVERY_DEADLINE_REASON,
        ASSORTMENT_REASON,
        INDIVISIBLE_REASON,
        HIGH_VOLTAGE_REASON,
        PRICE_REASON,
        ACTUAL_COST_REASON,
        REMOTE_TERRITORY_REASON,
    } or (
        market_research_suppressed and llm_primary == MARKET_RESEARCH_REASON
    ) or (
        invalid_supply_work_primary
        or invalid_repair_kit_primary
        or invalid_consignment_primary
        or invalid_payment_dependency_primary
        or invalid_payment_delay_primary
        or invalid_organizer_cancellation_primary
    ):
        llm_primary = allowed_detected[0].reason if allowed_detected else None

    # primaryReason is kept first, followed by the complete detectedReasons list.
    # The deterministic coverage reason remains a fallback primary reason: another
    # confirmed LLM reason becomes primary while coverage is retained in the note.
    llm_reason_candidates: list[dict[str, str]] = []

    def add_llm_reason_candidate(reason: str | None, evidence: str, confidence: str) -> None:
        if (
            not reason
            or reason not in REASONS
            or reason in {
                DEADLINE_REASON,
                DELIVERY_DEADLINE_REASON,
                ASSORTMENT_REASON,
                INDIVISIBLE_REASON,
                HIGH_VOLTAGE_REASON,
                REMOTE_TERRITORY_REASON,
            }
            or (market_research_suppressed and reason == MARKET_RESEARCH_REASON)
            or any(item["reason"] == reason for item in llm_reason_candidates)
        ):
            return
        llm_reason_candidates.append(
            {
                "reason": reason,
                "evidence": re.sub(r"\s+", " ", evidence or "").strip(),
                "confidence": confidence if confidence in {"low", "medium", "high"} else "medium",
                "source": "LLM",
            }
        )

    if llm_decision and llm_primary:
        primary_detected = next(
            (item for item in allowed_detected if item.reason == llm_primary),
            None,
        )
        add_llm_reason_candidate(
            llm_primary,
            primary_detected.evidence if primary_detected else "",
            primary_detected.confidence if primary_detected else llm_decision.confidence,
        )
    for item in allowed_detected:
        add_llm_reason_candidate(item.reason, item.evidence, item.confidence)

    preferred_llm_alternative = llm_reason_candidates[0] if llm_reason_candidates else None
    note_parts: list[str] = []
    for item in semantic_manual_review_reasons:
        review = semantic_reviews[item.reason]
        note_parts.append(
            "Требуется ручная оценка кандидата причины "
            f"«{item.reason}»: {review.rationale.strip()} Фрагмент: {item.evidence}"
        )
    summary = re.sub(
        r"\s+", " ", str(product_check.get("statusNoteSummary") or "").strip()
    ).strip()
    if summary:
        note_parts.append(summary)
    reason_origin = "none"

    if hard:
        status = "Отказано ИИ"
        if hard_non_coverage:
            # Existing priority order is preserved among all deterministic reasons
            # except coverage, which is only the fallback primary reason.
            reason, confidence = hard_non_coverage[0].reason, "high"
            reason_origin = "deterministic"
        elif preferred_llm_alternative:
            reason = preferred_llm_alternative["reason"]
            confidence = preferred_llm_alternative["confidence"]
            reason_origin = "llm_alternative_over_coverage"
        else:
            reason, confidence = hard[0].reason, "high"
            reason_origin = "deterministic"
        note_parts.append(f"Основная причина отказа: {reason}.")
        documentation_reason = next(
            (item for item in hard if item.reason == DOCUMENTATION_REASON),
            None,
        )
        if documentation_reason and documentation_reason.evidence:
            note_parts.append(documentation_reason.evidence)
    elif llm_decision and llm_decision.decision == "reject" and llm_primary:
        status, reason, confidence = "Отказано ИИ", llm_primary, llm_decision.confidence
        reason_origin = "llm"
    elif remote_territory_manual_reasons:
        status, reason, confidence = "Загружен Seldon", None, "medium"
        reason_origin = "remote_territory_manual_review"
        remote_evidence = remote_territory_manual_reasons[0].evidence
        note_parts.append(
            "Требуется ручная оценка: среди мест поставки указан филиал в удалённой "
            "территории. Решение о согласовании зависит от фактической логистики. "
            f"Фрагмент: {remote_evidence}"
        )
    elif semantic_manual_review_reasons:
        status, reason, confidence = "Загружен Seldon", None, "medium"
        reason_origin = "semantic_hard_reason_manual_review"
    elif llm_decision and llm_decision.decision == "reject":
        status, reason, confidence = "Согласовано ИИ", None, llm_decision.confidence
    elif llm_decision and llm_decision.decision == "approve":
        status, reason, confidence = "Согласовано ИИ", None, llm_decision.confidence
    else:
        status, reason, confidence = "Загружен Seldon", "Прочее", "low"
        reason_origin = "fallback"
    # Product-audit and IPro diagnostics remain in result_json (productCheck
    # and checks), but are intentionally excluded from the employee-facing
    # tenderStatusNote.
    counterparty_advisory_only = counterparty_requires_work

    additional_reasons: list[dict[str, str]] = []

    def add_additional_reason(
        additional_reason: str,
        evidence: str,
        source: str,
        item_confidence: str,
    ) -> None:
        if (
            not additional_reason
            or additional_reason == reason
            or any(item["reason"] == additional_reason for item in additional_reasons)
        ):
            return
        additional_reasons.append(
            {
                "reason": additional_reason,
                "evidence": re.sub(r"\s+", " ", evidence or "").strip(),
                "source": source,
                "confidence": item_confidence,
            }
        )

    if status == "Отказано ИИ":
        for item in hard:
            add_additional_reason(item.reason, item.evidence, "Детерминированное правило", "high")
        for item in llm_reason_candidates:
            add_additional_reason(
                item["reason"], item["evidence"], item["source"], item["confidence"]
            )
        if additional_reasons:
            formatted_items = []
            for item in additional_reasons:
                formatted = item["reason"]
                if item["evidence"]:
                    formatted += f" — {item['evidence']}"
                formatted_items.append(formatted)
            formatted_reasons = " | ".join(formatted_items)
            note_parts.append(f"Дополнительные подтверждённые причины: {formatted_reasons}")

    normalized_note_parts: list[str] = []
    for part in note_parts:
        normalized = re.sub(r"\s+", " ", str(part or "")).strip()
        if normalized and normalized not in normalized_note_parts:
            normalized_note_parts.append(normalized)
    note = " ".join(normalized_note_parts)[:4000]
    fields["tenderStatus"] = status
    fields["tenderStatusNote"] = note
    if reason:
        fields["tenderStatusReason"] = reason
    else:
        fields.pop("tenderStatusReason", None)
    status_source = (
        "Ручная проверка условий поставки"
        if reason_origin == "remote_territory_manual_review"
        else "Ручная проверка смыслового условия"
        if reason_origin == "semantic_hard_reason_manual_review"
        else "Аудит товарных позиций"
        if reason_origin == "product_validation"
        else "Детерминированные правила согласования"
        if reason_origin == "deterministic"
        else "LLM: решение ИИ"
    )
    meta["tenderStatus"] = {
        "source": status_source,
        "confidence": confidence,
        "evidence": note[:1200],
    }
    meta["tenderStatusNote"] = {
        "source": "Ветка согласования тендера",
        "confidence": confidence,
        "evidence": note[:1200],
    }
    if reason:
        reason_source = {
            "counterparty": "Проверка контрагента/МОПП",
            "product_validation": "Аудит товарных позиций",
            "deterministic": "Детерминированные правила согласования",
            "llm_alternative_over_coverage": (
                "LLM: альтернативная причина при обязательном отказе по комплектованию лота"
            ),
            "llm": "LLM: классификация причины",
            "fallback": "Ветка согласования тендера",
        }.get(reason_origin, "Ветка согласования тендера")
        meta["tenderStatusReason"] = {
            "source": reason_source,
            "confidence": confidence,
            "evidence": note[:1200],
        }
    else:
        meta.pop("tenderStatusReason", None)

    decision = {
        "status": status,
        "reason": reason,
        "note": note,
        "confidence": confidence,
        "reasonOrigin": reason_origin,
        "counterpartyRequiresWork": counterparty_requires_work,
        "counterpartyAdvisoryOnly": counterparty_advisory_only,
        "hardReasons": [item.as_dict() for item in hard],
        "manualReviewReasons": [
            item.as_dict() for item in remote_territory_manual_reasons
        ],
        "semanticHardReasonReviews": [
            review.model_dump() for review in semantic_reviews.values()
        ],
        "semanticManualReviewReasons": [
            item.as_dict() for item in semantic_manual_review_reasons
        ],
        "dismissedHardReasons": [item.as_dict() for item in dismissed_hard_reasons],
        "hardReasonReviews": (
            [review.model_dump() for review in llm_decision.hardReasonReviews]
            if llm_decision
            else []
        ),
        # Keep the historical JSON key for Finalizer compatibility. Its value now
        # means deterministic reasons other than the coverage/lot reason.
        "hardNonAssortmentReasons": [item.as_dict() for item in hard_non_coverage],
        "llmReasonCandidates": llm_reason_candidates,
        "additionalReasons": additional_reasons,
        "llmDecision": llm_decision.model_dump() if llm_decision else None,
        "marketResearchReasonSuppressed": market_research_suppressed,
        "manualReviewRequired": (
            validation_requires_review
            or bool(remote_territory_manual_reasons)
            or bool(semantic_manual_review_reasons)
        ),
    }
    return fields, meta, decision


def build_decision_prompt(
    *, fields: dict[str, Any], hard_reasons: list[HardReason], checks: dict[str, Any],
    product_check: dict[str, Any], all_text: str, maximum_text_chars: int,
    report_id: int | None = None,
) -> str:
    market_research_check = checks.get("marketResearchCheck")
    market_research_filename_override = bool(
        isinstance(market_research_check, dict)
        and market_research_check.get("detectedInFileName") is True
    )
    market_research_suppressed = (
        report_id in {1, 2} and not market_research_filename_override
    )
    llm_reasons = [
        reason
        for reason in REASONS
        if reason not in {
            DEADLINE_REASON,
            DELIVERY_DEADLINE_REASON,
            ASSORTMENT_REASON,
            INDIVISIBLE_REASON,
            HIGH_VOLTAGE_REASON,
            PRICE_REASON,
            ACTUAL_COST_REASON,
            REMOTE_TERRITORY_REASON,
        }
        and not (market_research_suppressed and reason == MARKET_RESEARCH_REASON)
    ]
    available_reasons = [
        reason
        for reason in REASONS
        if reason not in {
            DEADLINE_REASON,
            DELIVERY_DEADLINE_REASON,
            ASSORTMENT_REASON,
            INDIVISIBLE_REASON,
            HIGH_VOLTAGE_REASON,
            PRICE_REASON,
            ACTUAL_COST_REASON,
            REMOTE_TERRITORY_REASON,
        }
        and not (market_research_suppressed and reason == MARKET_RESEARCH_REASON)
    ]
    prompt_product_check = dict(product_check)
    if not INDIVISIBLE_LOT_REJECTION_ENABLED:
        # Покрытие лота остаётся диагностикой в сервисе, но не передаётся LLM:
        # эта причина временно исключена из принятия решения.
        for key in (
            "coveragePercent",
            "coverageApproved",
            "coverageRule",
            "lotDivisible",
            "approvalThresholdInclusive",
            "minimumSuppliedPositions",
            "coverageDecisionEligible",
            "hardReject",
            "summary",
        ):
            prompt_product_check.pop(key, None)
    product_details = product_check.get("details")
    if isinstance(product_details, list) and len(product_details) > 40:
        prompt_product_check["details"] = product_details[:40]
        prompt_product_check["detailsTotal"] = len(product_details)
        prompt_product_check["detailsTruncatedForLlm"] = True
    context = {
        "rulesVersion": "2026-06 / пользовательский справочник причин",
        "reasonOptions": available_reasons,
        "productCheck": prompt_product_check,
        "hardReasons": [
            reason.as_dict()
            for reason in hard_reasons
            if INDIVISIBLE_LOT_REJECTION_ENABLED or reason.reason != INDIVISIBLE_REASON
        ],
        "reviewableHardReasons": [
            reason.as_dict()
            for reason in hard_reasons
            if reason.reason in SEMANTIC_REVIEWABLE_HARD_REASONS
        ],
        **checks,
    }
    return f"""
Ты принимаешь решение о согласовании или отклонении тендера. Только JSON.
Допустимые причины: {llm_reasons}

Правила:
- {CONTEXTUAL_EVIDENCE_RULE}
- Проверь каждый пункт справочника по тексту документации и извлечённым фактам.
- Не придумывай основание; каждое основание требует evidence.
- `reviewableHardReasons` — кандидаты причин, найденные ключевыми словами и контекстными
  правилами. Для КАЖДОГО такого кандидата обязательно верни ровно одно ревью в
  hardReasonReviews: `confirm`, если evidence однозначно подтверждает причину; `dismiss` с
  confidence=high, если весь смысл фрагмента её опровергает; либо `manual_review` с
  confidence=medium/high, если контекста недостаточно или формулировка неоднозначна.
- `dismiss` и `manual_review` допустимы только для причин из reviewableHardReasons. В rationale
  кратко объясни смысл всей фразы, а не совпадение отдельных слов. Кандидат, по которому ревью
  отсутствует либо имеет низкую уверенность, остаётся подтверждённой причиной отказа.
- Для «{REPAIR_KIT_REASON}» confirm допустим только при обязательной поставке физического
  ЗИП/ремкомплекта/запасных частей либо когда сама закупаемая позиция является ими. Dismiss —
если слова относятся к запрету, отсутствию, исключению, опциональной поставке, документации,
названию ОКПД2/классификатора либо типовому договорному слову «комплектующие».
- Все hardReasons, не вошедшие в reviewableHardReasons, неизменяемы и не могут быть отменены LLM.
- Наличие hardReasons не означает, что анализ можно закончить: обязательно проверь все остальные причины справочника.
- detectedReasons должен содержать полный список всех подтверждённых недетерминированных причин,
  а не только основную. Если причин несколько, верни их все с evidence.
- Не останавливай проверку после анализа товарного ассортимента: независимо проверь остальные основания
  отказа по документации.
- Причина «{PRICE_REASON}» полностью детерминирована; LLM запрещено выбирать её.
- Для reportId 1 (223-ФЗ) и reportId 2 (гос/44-ФЗ) порог 1 млн проверяется только по
  initialPrice. Расчётная стоимость productCheck носит справочный характер и не является причиной отказа.
- Для reportId 3 (коммерция) initialPrice не используется для порога 1 млн. Порог применяется
  только к расчётной сумме Qdrant-цена × количество при productCheck.coverageApproved=true и
  priceEvaluationComplete=true.
- Нулевая/пустая/null начальная цена сама по себе не является отказом.
- Причина «{DELIVERY_DEADLINE_REASON}» полностью детерминирована по проверенному deliveryDate
  или deliveryDays. LLM запрещено выбирать её самостоятельно.
- Срок действия договора, оплаты, гарантии, приёмки или подачи заявок не является сроком поставки.
{PAYMENT_DELAY_DECISION_RULE if is_decision_reason_enabled(PAYMENT_DELAY_REASON) else ""}
- Причина «{HIGH_VOLTAGE_REASON}» полностью детерминирована по товарным позициям; LLM запрещено выбирать её.
  Само значение «35 кВ» недостаточно: изоляторы, изоляционные изделия, арматура, крепёж,
  зажимы, комплектующие и расходные материалы не являются высоковольтным оборудованием.
  Напряжение в названии ПС/подстанции/ЛЭП/ВЛ описывает объект установки, а не товар; для
  причины нужен класс напряжения именно закупаемого электротехнического оборудования.
- Причина менее 3 дней полностью детерминирована только по remainingDays < 3; значение 3 проходит.
- Упоминание Росатома/АЭС не равно атомной приёмке без прямой формулировки.
- Атомная приёмка также подтверждается, если для закупаемого товара прямо установлен
  класс безопасности 1, 2 или 3 по НП-001-15. Учитывай обозначения из одной-трёх букв
  Н/З/Л/О/У/Т: например `1Н`, `2ЗО`, `3НТ`, `1НЗЛ`.
  Класс 4 причиной не является. Общий перечень классов и ссылка на нормы без требования
  к поставляемому товару не подтверждают причину.
- Упоминание 275-ФЗ/Минобороны не равно военной приёмке без прямой формулировки.
- Причина «{SUPPLY_WORK_REASON}» допустима только при прямой обязанности поставщика выполнить
  монтаж, установку, пусконаладку или ввод в эксплуатацию как часть предмета/стоимости/объёма поставки.
- Не считать поставкой с работами монтаж/демонтаж товара только для экспертизы, проверки или контроля
  качества, гарантийного случая, рассмотрения претензии, дефекта либо устранения недостатков.
- Формулировки «предоставить инструкцию/руководство по монтажу» и «предоставить документацию
  по наладке и пуску» являются отрицательным evidence для причины «{SUPPLY_WORK_REASON}»:
  они подтверждают передачу документа, а не обязанность поставщика выполнить работы.
- Монтажные комплекты, рельсы, направляющие, крепёж и кабели для питания/подключения —
  комплектность поставляемого товара. Они не подтверждают причину без отдельной прямой
  обязанности поставщика выполнить монтаж/установку/ПНР/шефмонтаж/ввод в эксплуатацию.
- Включение расходов на монтаж/установку в цену или НМЦ без прямой обязанности поставщика выполнить
  эти работы также не подтверждает причину «{SUPPLY_WORK_REASON}».
- Условный шаблон «если монтаж осуществляется поставщиком» и заголовок раздела без прямой обязанности
  выполнить работы не подтверждают причину «{SUPPLY_WORK_REASON}».
- Причина «{PAYMENT_DEPENDENCY_REASON}» требует прямого условия, что оплата поставленного товара
  производится только после получения денег от генподрядчика/госзаказчика. Ограничение размера
  необязательного аванса суммой, полученной от госзаказчика, не является таким условием.
- Причина «{ORGANIZER_CANCELLATION_REASON}» требует отмены самой закупки/тендера организатором
  или заказчиком. Отказ участника от постквалификации, заключения договора или отдельного действия
  не является отказом организатора от проведения тендера.
- Причина «{CONSIGNMENT_REASON}» допустима только для прямой консигнации/консигнационного склада
  либо заранее предусмотренного хранения у покупателя до реализации, использования, выборки или оплаты.
- Не считать консигнацией ответственное/временное хранение вследствие отказа от приёмки, возврата,
  замены, дефекта, рекламации, претензии, отсутствия документов, экспертизы или проверки качества.
- Причина «{REPAIR_KIT_REASON}» допустима, когда сама товарная позиция является ЗИП,
  ремкомплектом или запасной частью, а также когда обязательный физический ЗИП/ремкомплект/
  запасные части входят в комплектность, комплект или состав поставки основного оборудования.
  Для продукции по чертежу/эскизу/макету проверяй также sourceRequirements позиции.
- Не считать обязательным ЗИП необязательные/опциональные комплекты «по запросу»,
  «при необходимости», «по отдельному заказу», а также только документацию, инструкцию,
паспорт или руководство по ЗИП без обязанности поставить сам физический комплект. Название
группы ОКПД2/классификатора, в том числе «комплектующие (запасные части)», и общее договорное
упоминание комплектующих не являются такой обязанностью.
- Причина «{REMOTE_TERRITORY_REASON}» полностью детерминирована и недоступна LLM.
  Проверяется только фактическое место/адрес поставки или грузополучатель. Регион регистрации,
  деятельности или нахождения заказчика/организатора сам по себе не подтверждает место поставки.
- Удалённые территории: Калининград/Калининградская область, Республика Дагестан и
  Республика Саха (Якутия).
- Ошибка парсинга не равна отсутствию документации.
- Причина «{MARKET_RESEARCH_REASON}» по тексту применяется только для коммерческих закупок (reportId=3).
  Для 223-ФЗ (reportId=1) и 44/94-ФЗ (reportId=2) она применяется только при детерминированно
  подтверждённом имени файла «Маркетинговые исследования» (marketResearchCheck.detectedInFileName=true).
  Простое упоминание маркетингового исследования в тексте для reportId=1/2 причиной отказа не является.
  Для коммерческой закупки выбери её только если документация прямо называет текущую процедуру
  предварительным опросом/мониторингом/исследованием рынка, сбором цен без заключения договора
  или прямо говорит, что это не закупка. «Опросный лист», «запрос предложений», «котировочная
  спецификация», КИМ и случайная фраза «анализ рынка» сами по себе не являются основанием.
  Не выбирай причину, если есть признаки конкурентной закупки: выбор контрагента, признание
  победителя, обязанность подписать проект договора или заключение договора с победителем.
  Если документы отсутствуют, действует отдельная детерминированная причина отсутствия документации.

- Если context содержит documentReasonHits, используй их как компактные semantic facts.
  Кандидаты из reviewableHardReasons перепроверь по смыслу переданного evidence через
  hardReasonReviews; для остальных причин не требуй повторного чтения raw документации.
- Если ниже в поле «Текст / structured facts» передан JSON documentAnalysis, это компактные факты,
  а не сырой текст тендера. Не проси исходный документ и не делай выводов вне evidence.
- Если documentAnalysisIncomplete=true, не утверждай, что причина отсутствует; просто не добавляй её
  без evidence и учитывай неполноту в note/confidence.

Поля: {fields}
Контекст: {context}
Текст / structured facts: {all_text[:maximum_text_chars]}
""".strip()
