import logging
import re
from datetime import date
from decimal import Decimal
from io import BytesIO

from pypdf import PdfReader, apply_configuration

from reciboai.domain.receipts import Category, DocumentKind, ReceiptData
from reciboai.infrastructure.cfdi import RFC_PATTERN

logger = logging.getLogger(__name__)
MAX_PAGES = 5
MAX_TEXT = 32_000
MAX_PAGE_CONTENT = 2 * 1024 * 1024
MAX_DECODED_STREAM = 16 * 1024 * 1024

MERCHANTS = (
    (r"\bCFE\b|COMISI[ÓO]N FEDERAL DE ELECTRICIDAD", "CFE", Category.SERVICIOS),
    (r"\bTELMEX\b|TEL[ÉE]FONOS DE M[ÉE]XICO", "Telmex", Category.SERVICIOS),
    (r"\bOXXO\b", "OXXO", Category.ALIMENTOS),
    (r"\bBANORTE\b", "Banorte", Category.OTRO),
    (r"\bBBVA\b|\bBANCOMER\b", "BBVA", Category.OTRO),
)
AMOUNT = r"(?:[0-9]{1,3}(?:,[0-9]{3}){1,5}|[0-9]{1,18})(?:\.[0-9]{1,6})?(?![0-9.,])"
TOTAL = re.compile(
    rf"(?im)^\s*(?:TOTAL(?:\s+A\s+PAGAR)?|IMPORTE\s+TOTAL|MONTO(?:\s+DE\s+LA\s+(?:OPERACI[ÓO]N|TRANSFERENCIA))?)"
    rf"\b[\s:]*[$]?[ \t]*(?:MXN|USD|EUR)?[ \t]*[$]?[ \t]*({AMOUNT})"
)
MARKED_AMOUNT = re.compile(rf"(?i)(?:\$\s*({AMOUNT})|\b({AMOUNT})\s*(?:MXN|USD|EUR)\b)")
DATE = r"(?:[0-9]{4}[-/][0-9]{1,2}[-/][0-9]{1,2}|[0-9]{1,2}[-/][0-9]{1,2}[-/][0-9]{4})"
LABELED_DATE = re.compile(
    rf"(?i)\bfecha(?:\s+de\s+(?:emisi[óo]n|operaci[óo]n|pago))?\s*[:\-]?\s*({DATE})\b"
)
MONTHS = {
    month[:3]: number
    for number, month in enumerate(
        "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split(),
        1,
    )
}
TEXTUAL_DATE = re.compile(
    rf"(?i)\b([0-9]{{1,2}})(?:\s+de\s+|[\s/-]+)((?:{'|'.join(MONTHS)})[a-z]*)"
    r"(?:\s+de\s+|[\s/-]+)([0-9]{4}|[0-9]{2})\b"
)
REFERENCE = (
    r"(?i)\bclave\s+de\s+rastreo\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{3,119})\b",
    r"(?i)\b(?:referencia(?:\s+num[ée]rica)?|folio)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{3,119})\b",
)


def _read_pdf_text(content: bytes) -> str:
    chunks: list[str] = []
    remaining = MAX_TEXT
    try:
        with apply_configuration(
            array_based_stream_maximum_output_length=MAX_DECODED_STREAM,
            zlib_maximum_output_length=MAX_DECODED_STREAM,
            lzw_maximum_output_length=MAX_DECODED_STREAM,
            run_length_maximum_output_length=MAX_DECODED_STREAM,
            stream_parsing_work_maximum_count=250_000,
            page_tree_maximum_page_entries=10_000,
        ):
            reader = PdfReader(
                BytesIO(content),
                root_object_recovery_limit=1000,
                xref_stream_maximum_entries=100_000,
                xref_rebuild_maximum_entries=100_000,
            )
            if reader.is_encrypted:
                return ""
            for page in reader.pages[:MAX_PAGES]:
                stream = page.get_contents()
                if stream is None or len(stream.get_data()) > MAX_PAGE_CONTENT:
                    continue
                chunk = page.extract_text()[:remaining]
                chunks.append(chunk)
                remaining -= len(chunk)
                if remaining == 0:
                    break
    except Exception as exc:
        logger.info("No se pudo leer el texto del PDF", extra={"error_type": type(exc).__name__})
    return "\n".join(chunks)


def _date(text: str) -> date | None:
    candidates = LABELED_DATE.findall(text) + re.findall(rf"\b({DATE})\b", text)
    for value in candidates:
        parts = value.replace("/", "-").split("-")
        year, month, day = parts if len(parts[0]) == 4 else parts[::-1]
        try:
            return date(int(year), int(month), int(day))
        except ValueError:
            continue
    for day, month_name, year_text in TEXTUAL_DATE.findall(text):
        year = int(year_text) + (2000 if len(year_text) == 2 else 0)
        try:
            return date(year, MONTHS[month_name[:3].lower()], int(day))
        except ValueError:
            continue
    return None


def _amount(text: str) -> Decimal | None:
    totals = {Decimal(value.replace(",", "")) for value in TOTAL.findall(text)}
    if totals:
        return totals.pop() if len(totals) == 1 else None
    marked = {
        Decimal((prefix or suffix).replace(",", ""))
        for prefix, suffix in MARKED_AMOUNT.findall(text)
    }
    return marked.pop() if len(marked) == 1 else None


def extract_pdf_receipt(content: bytes) -> ReceiptData | None:
    text = _read_pdf_text(content)
    if not text.strip():
        return None
    upper = text.upper()
    name, category = next(
        ((name, category) for pattern, name, category in MERCHANTS if re.search(pattern, upper)),
        (None, Category.OTRO),
    )
    spei = bool(re.search(r"\bSPEI\b|\bCLAVE DE RASTREO\b", upper))
    if spei and re.search(r"\bRENTA\b", upper):
        category = Category.RENTA
    labeled_rfc = re.search(rf"\bR\.?F\.?C\.?[\s:]*({RFC_PATTERN})\b", upper)
    rfc = labeled_rfc or re.search(rf"(?<![A-Z0-9])({RFC_PATTERN})(?![A-Z0-9])", upper)
    folio = next((match[1] for pattern in REFERENCE if (match := re.search(pattern, text))), None)
    amount = _amount(text)
    issued = _date(text)
    explicit_currency = re.search(r"\b(MXN|USD|EUR)\b", upper)
    currency = explicit_currency[1] if explicit_currency else None
    if currency is None and amount is not None and (rfc or name or spei):
        currency = "MXN"
    if amount is None and not (issued and (rfc or name) or spei and folio):
        return None
    evidence = (amount is not None, issued is not None, currency, rfc, name, folio)
    confidence = min(
        0.93,
        0.30
        + sum(
            weight
            for value, weight in zip(evidence, (0.18, 0.16, 0.08, 0.08, 0.10, 0.10), strict=True)
            if value
        ),
    )
    return ReceiptData(
        document_kind=DocumentKind.SPEI_TRANSFER if spei else DocumentKind.INVOICE_PDF,
        merchant_or_bank=name,
        receipt_date=issued,
        total_amount=amount,
        currency=currency,
        tax_id_or_rfc=rfc[1] if rfc else None,
        reference_or_folio=folio,
        category=category,
        confidence=confidence,
        notes="Extraído del texto del PDF. Compara los campos con el original.",
    )
