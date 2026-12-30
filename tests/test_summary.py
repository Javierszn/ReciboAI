import csv
from decimal import Decimal
from io import BytesIO, StringIO

from conftest import StubExtractor, extraction_data, png
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from reciboai.api.app import create_app
from reciboai.config import Settings

API = "/api/receipts"


def test_filters_feed_listing_kpis_and_both_exports(client: TestClient) -> None:
    client.app.state.receipts.extractor = StubExtractor(
        extraction_data(
            document_kind="PurchaseTicket",
            merchant_or_bank="Café Norte",
            tax_id_or_rfc="ABC010101AA0",
            receipt_date="2026-05-01",
            reference_or_folio="MAY-001",
            category="Alimentos",
            total_amount="10.23",
        ),
        extraction_data(
            document_kind="PurchaseTicket",
            merchant_or_bank="Café Sur",
            receipt_date="2026-05-31",
            reference_or_folio="MAY-002",
            category="Alimentos",
            total_amount="20.44",
            currency="USD",
        ),
        extraction_data(
            document_kind="PurchaseTicket",
            merchant_or_bank="Café Pendiente",
            receipt_date="2026-05-16",
            reference_or_folio="MAY-003",
            category="Alimentos",
        ),
        extraction_data(
            document_kind="PurchaseTicket",
            merchant_or_bank="Café de junio",
            receipt_date="2026-06-01",
            reference_or_folio="JUN-001",
            category="Alimentos",
        ),
        extraction_data(
            document_kind="PurchaseTicket",
            merchant_or_bank="Restaurante 100%",
            receipt_date="2026-05-30",
            reference_or_folio="MAY-004",
            category="Servicios",
            total_amount="1.01",
        ),
    )
    images = [png(bytes((index, 84, 99))) for index in range(5)]
    ids = []
    for index, image in enumerate(images):
        response = client.post(f"{API}/extract", files={"file": ("ticket.png", image)})
        assert response.status_code == 201, response.text
        identifier = response.json()["id"]
        ids.append(identifier)
        if index != 2:
            assert (
                client.patch(f"{API}/{identifier}", json={"status": "Confirmed"}).status_code == 200
            )
    for image in [images[0], images[0], images[3]]:
        assert (
            client.post(f"{API}/extract", files={"file": ("copia.png", image)}).status_code == 409
        )

    filters = {"q": "CAFE", "from": "2026-05-01", "to": "2026-05-31", "category": "Alimentos"}
    listing = client.get(API, params=filters).json()
    assert listing["total"] == 3
    assert {item["id"] for item in listing["items"]} == set(ids[:3])
    assert client.get(API, params={"q": "abc010101aa0"}).json()["items"][0]["id"] == ids[0]
    assert client.get(API, params={"q": "jun-001"}).json()["items"][0]["id"] == ids[3]
    assert client.get(API, params={"q": "%"}).json()["items"][0]["id"] == ids[4]
    assert client.get(API, params={"q": "_"}).json()["total"] == 0
    results = client.get(f"{API}/summary", params=filters).json()
    assert results["total_confirmed_mxn"] == "10.23"
    assert results["confirmed_count"] == 2 and results["pending_count"] == 1
    assert results["blocked_duplicates"] == 2
    assert {row["category"]: Decimal(row["total"]) for row in results["categories"]}[
        "Alimentos"
    ] == Decimal("10.23")
    pending = client.get(
        f"{API}/summary", params=filters | {"status": "PendingConfirmation"}
    ).json()
    assert pending["pending_count"] == 1 and pending["confirmed_count"] == 0
    assert pending["blocked_duplicates"] == 0

    csv_response = client.get(f"{API}/export", params=filters | {"format": "csv"})
    rows = list(csv.DictReader(StringIO(csv_response.content.decode("utf-8-sig"))))
    assert [row["ID"] for row in rows] == ids[:2]
    binary = client.get(f"{API}/export", params=filters | {"format": "xlsx"}).content
    book = load_workbook(BytesIO(binary))
    assert [row[0] for row in book["Detalle"].iter_rows(min_row=2, values_only=True)] == ids[:2]
    book.close()

    for suffix in ("", "/summary", "/export"):
        assert (
            client.get(
                f"{API}{suffix}", params={"from": "2026-07-01", "to": "2026-05-01"}
            ).status_code
            == 422
        )


def test_integrations_report_runtime_without_credentials(settings: Settings) -> None:
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/integrations").json() == {
            "extraction_mode": "Extractor local",
            "min_confidence": 0.75,
            "telegram_active": False,
            "webhook_active": False,
        }
