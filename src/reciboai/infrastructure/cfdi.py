import re
from datetime import datetime
from decimal import Decimal
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring

from reciboai.application.dto import FiscalPreview
from reciboai.application.errors import InvalidCFDI
from reciboai.domain.receipts import Category, DocumentKind, ReceiptData

CFDI_NS = "{http://www.sat.gob.mx/cfd/4}"
TIMBRE = "{http://www.sat.gob.mx/TimbreFiscalDigital}TimbreFiscalDigital"
RFC_PATTERN = r"[A-ZÑ&]{3,4}[0-9]{6}[A-Z0-9]{3}"
UUID_PATTERN = r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"


def read_cfdi(content: bytes) -> FiscalPreview:
    try:
        root = fromstring(content, forbid_dtd=True, forbid_entities=True, forbid_external=True)
    except (DefusedXmlException, ParseError, ValueError, LookupError) as exc:
        raise InvalidCFDI("El archivo debe ser XML bien formado y no puede incluir DTD.") from exc
    if root.tag != f"{CFDI_NS}Comprobante" or root.get("Version") != "4.0":
        raise InvalidCFDI("Se requiere un Comprobante de la versión 4.0 del SAT.")

    issuers = root.findall(f"{CFDI_NS}Emisor")
    stamps = root.findall(f"{CFDI_NS}Complemento/{TIMBRE}")
    if len(issuers) != 1 or len(stamps) != 1:
        raise InvalidCFDI("El CFDI debe tener un Emisor y un TimbreFiscalDigital en Complemento.")

    issuer = issuers[0].get("Nombre", "").strip()
    rfc = issuers[0].get("Rfc", "")
    folio = stamps[0].get("UUID", "")
    issued = root.get("Fecha", "")
    total = root.get("Total", "")
    currency = root.get("Moneda", "")
    if not 1 <= len(issuer) <= 254 or not re.fullmatch(RFC_PATTERN, rfc):
        raise InvalidCFDI("El Emisor debe tener Nombre y un RFC válido.")
    if not re.fullmatch(UUID_PATTERN, folio):
        raise InvalidCFDI("TimbreFiscalDigital debe contener un UUID válido.")
    if not re.fullmatch(r"[0-9]{1,18}(?:\.[0-9]{1,6})?", total) or not re.fullmatch(
        r"[A-Z]{3}", currency
    ):
        raise InvalidCFDI("El CFDI debe contener un Total decimal y una Moneda de tres letras.")
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}", issued):
            raise ValueError("invalid date format")
        datetime.fromisoformat(issued)
    except ValueError as exc:
        raise InvalidCFDI("Fecha debe tener el formato AAAA-MM-DDTHH:MM:SS y ser válida.") from exc
    return FiscalPreview(
        issuer=issuer,
        rfc=rfc,
        issued_at=issued,
        total=Decimal(total),
        currency=currency,
        uuid=folio,
        fiscal_version="4.0",
        document_type=root.get("TipoDeComprobante"),
    )


def cfdi_receipt(fiscal: FiscalPreview) -> ReceiptData:
    return ReceiptData(
        document_kind=DocumentKind.INVOICE_XML,
        merchant_or_bank=fiscal.issuer,
        receipt_date=datetime.fromisoformat(fiscal.issued_at).date(),
        total_amount=fiscal.total,
        currency=fiscal.currency,
        tax_id_or_rfc=fiscal.rfc,
        reference_or_folio=fiscal.uuid,
        category=Category.OTRO,
        confidence=1.0,
        notes=None,
    )
