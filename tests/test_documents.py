import asyncio
from decimal import Decimal
from io import BytesIO
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from reciboai.application.ports import Upload
from reciboai.domain.receipts import ExtractionMode
from reciboai.infrastructure.extractors import (
    DemoReceiptExtractor,
    DocumentReceiptExtractor,
    GeminiReceiptExtractor,
)

API = "/api/receipts"
FOLIO = "12345678-90AB-4CDE-8234-0123456789AB"
CFDI = f'''<?xml version="1.0" encoding="UTF-8"?>
<f:Comprobante xmlns:f="http://www.sat.gob.mx/cfd/4" Version="4.0"
  Fecha="2026-05-31T23:05:06" Total="1234.567890" Moneda="MXN" TipoDeComprobante="I">
  <f:Emisor Nombre="Comercial Álamo" Rfc="CAL010101A12" />
  <f:Complemento><t:TimbreFiscalDigital xmlns:t="http://www.sat.gob.mx/TimbreFiscalDigital"
    UUID="{FOLIO}" Version="1.1" /></f:Complemento>
</f:Comprobante>'''.encode()


def digital_pdf(*pages: tuple[str, ...]) -> bytes:
    writer = PdfWriter()
    for lines in pages:
        page = writer.add_blank_page(width=420, height=560)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {
                NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
            }
        )
        stream = DecodedStreamObject()
        escaped = [
            line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines
        ]
        stream.set_data(
            (
                "BT /F1 17 Tf 24 TL 34 500 Td "
                + " ".join(f"({line}) Tj T*" for line in escaped)
                + " ET"
            ).encode("ascii")
        )
        page.replace_contents(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def test_cfdi_accepts_namespace_prefixes_preserves_exact_values_and_previews_original(
    client: TestClient,
) -> None:
    result = client.post(f"{API}/extract", files={"file": ("factura.xml", CFDI, "application/xml")})
    assert result.status_code == 201, result.text
    receipt = result.json()
    assert receipt["document_kind"] == "InvoiceXml"
    assert receipt["extraction_mode"] == "CFDI XML"
    assert receipt["merchant_or_bank"] == "Comercial Álamo"
    assert receipt["tax_id_or_rfc"] == "CAL010101A12"
    assert receipt["receipt_date"] == "2026-05-31"
    assert receipt["total_amount"] == "1234.567890"
    assert receipt["currency"] == "MXN"
    assert receipt["reference_or_folio"] == FOLIO
    assert receipt["confidence"] == 1.0
    assert receipt["status"] == "PendingConfirmation"
    path = f"{API}/{receipt['id']}"
    confirmed = client.patch(
        path, json={"status": "Confirmed", "merchant_or_bank": "Etiqueta interna"}
    )
    assert confirmed.status_code == 200, confirmed.text
    preview = client.get(f"{path}/preview").json()["fiscal"]
    assert preview["issuer"] == "Comercial Álamo"
    assert preview["issued_at"] == "2026-05-31T23:05:06"
    assert preview["uuid"] == FOLIO
    assert client.get(f"{path}/file").content == CFDI
    assert client.get(f"{path}/preview/image").status_code == 422


@pytest.mark.parametrize(
    "content",
    [
        CFDI.replace(b'Version="4.0"', b'Version="3.3"'),
        CFDI.replace(b"TimbreFiscalDigital xmlns", b"OtroNodo xmlns"),
        CFDI.replace(b"2026-05-31", b"2026-02-31"),
        CFDI.replace(b",", b"")[:-7],
        b'<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/passwd">]><a>&x;</a>',
    ],
)
def test_rejects_bad_cfdi_and_dtd(client: TestClient, content: bytes) -> None:
    response = client.post(f"{API}/extract", files={"file": ("factura.xml", content)})
    assert response.status_code == 422
    assert response.json()["type"].endswith("invalid-cfdi")
    assert client.get(API).json()["total"] == 0


def test_digital_pdf_extracts_real_fields_and_renders_safe_paginated_preview(
    client: TestClient,
) -> None:
    content = digital_pdf(
        (
            "CFE - Recibo de electricidad",
            "RFC: CFE370814QI0",
            "Fecha de emision: 18/05/2026",
            "Subtotal: 950.00",
            "Total a pagar: $1,102.00 MXN",
        ),
        ("Detalle de consumo",),
    )
    result = client.post(
        f"{API}/extract", files={"file": ("recibo.pdf", content, "application/pdf")}
    )
    assert result.status_code == 201, result.text
    receipt = result.json()
    assert receipt["extraction_mode"] == "Extractor local", receipt
    assert receipt["merchant_or_bank"] == "CFE"
    assert receipt["tax_id_or_rfc"] == "CFE370814QI0"
    assert receipt["receipt_date"] == "2026-05-18"
    assert Decimal(receipt["total_amount"]) == Decimal("1102.00")
    assert receipt["category"] == "Servicios" and receipt["currency"] == "MXN"
    path = f"{API}/{receipt['id']}/preview"
    assert client.get(path).json()["page_count"] == 2
    frame = client.get(f"{path}/pdf?page=2&zoom=true")
    assert frame.status_code == 200, frame.text[:400]
    assert frame.headers["x-frame-options"] == "SAMEORIGIN"
    assert "default-src 'none'" in frame.headers["content-security-policy"]
    assert "sandbox" in frame.headers["content-security-policy"]
    assert "data:image/png;base64,iVBOR" in frame.text
    assert client.get(f"{path}/pdf?page=3").status_code == 422


def test_scanned_pdf_falls_back_to_demo(client: TestClient) -> None:
    content = digital_pdf(())
    result = client.post(f"{API}/extract", files={"file": ("escaneo.pdf", content)})
    assert result.status_code == 201
    assert result.json()["extraction_mode"] == "Modo Demo"
    assert result.json()["status"] == "NeedsReview"


def test_local_spei_keeps_the_rastreo_for_deduplication(client: TestClient) -> None:
    lines = (
        "BBVA | Transferencia SPEI",
        "Fecha de operacion: 19 mayo 2026",
        "Monto: $1,000.00 MXN",
        "Referencia: 12345",
        "Clave de rastreo: 001-TEST9876",
        "Concepto: Renta",
    )
    first = client.post(f"{API}/extract", files={"file": ("spei.pdf", digital_pdf(lines))})
    assert first.status_code == 201, first.text
    data = first.json()
    assert (data["merchant_or_bank"], data["document_kind"], data["category"]) == (
        "BBVA",
        "SpeiTransfer",
        "Renta",
    )
    assert data["receipt_date"] == "2026-05-19"
    assert data["reference_or_folio"] == "001-TEST9876"
    duplicate = client.post(
        f"{API}/extract", files={"file": ("copia.pdf", digital_pdf(lines + ("Copia",)))}
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["duplicate_by"] == "reference_or_folio"


def test_xml_bypasses_gemini_and_404_recovers_locally(caplog: pytest.LogCaptureFixture) -> None:
    requests: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(404, json={"error": {"message": "model not found"}})

    async def check() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            gemini = GeminiReceiptExtractor(client, "private-test-key", "unavailable-model")
            router = DocumentReceiptExtractor(DemoReceiptExtractor(ZoneInfo("UTC")), gemini)
            xml = await router.extract(Upload("factura.xml", "application/xml", CFDI))
            assert xml.mode is ExtractionMode.CFDI and requests == []
            content = digital_pdf(("Telmex", "Fecha: 2026-06-01", "Total: $322.50 MXN"))
            pdf = await router.extract(Upload("recibo.pdf", "application/pdf", content))
            assert pdf.mode is ExtractionMode.LOCAL
            assert pdf.data.merchant_or_bank == "Telmex"
            assert "El modelo de Gemini no está disponible" in pdf.data.notes
            assert router.mode is ExtractionMode.LOCAL and len(requests) == 1

    asyncio.run(check())
    record = next(record for record in caplog.records if "Gemini no encuentra" in record.message)
    assert record.model == "unavailable-model" and record.media_type == "application/pdf"
    assert "private-test-key" not in caplog.text
