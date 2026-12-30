import asyncio
import json

import httpx
from conftest import png
from fastapi.testclient import TestClient

from reciboai.api.app import create_app
from reciboai.config import Settings
from reciboai.infrastructure.database import SQLiteRepository
from reciboai.infrastructure.webhooks import HttpWebhookNotifier, deliver_webhooks


def confirm_and_enqueue(settings: Settings) -> str:
    with TestClient(create_app(settings)) as client:
        client.app.state.receipts.enqueue_webhook = True
        uploaded = client.post("/api/receipts/extract", files={"file": ("ticket.png", png())})
        identifier = uploaded.json()["id"]
        for _ in range(2):
            result = client.patch(f"/api/receipts/{identifier}", json={"status": "Confirmed"})
            assert result.status_code == 200
        return identifier


def test_confirmation_persists_one_event_and_delivers_after_restart(settings: Settings) -> None:
    identifier = confirm_and_enqueue(settings)
    sent = []

    async def deliver() -> None:
        stop = asyncio.Event()
        repository = SQLiteRepository(settings.data_dir / "reciboai.db")

        def receiver(request: httpx.Request) -> httpx.Response:
            sent.append(request)
            if request.method == "POST":
                return httpx.Response(
                    302, headers={"Location": "https://script.googleusercontent.com/result"}
                )
            stop.set()
            return httpx.Response(200, json={"ok": True})

        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client:
                notifier = HttpWebhookNotifier(
                    client, "https://script.google.com/macros/s/test/exec", "example"
                )
                await asyncio.wait_for(deliver_webhooks(repository, notifier, stop), timeout=5)
            assert repository.claim() is None
        finally:
            repository.close()

    asyncio.run(deliver())
    post, redirect = sent
    event = json.loads(post.content)
    assert event["event_id"] == post.headers["idempotency-key"] == f"receipt.confirmed:{identifier}"
    assert (
        event["receipt"]["status"] == "Confirmed" and event["receipt"]["total_amount"] == "125.50"
    )
    assert event["secret"] == "example"
    assert redirect.method == "GET" and not redirect.content


def test_failed_delivery_retains_event_for_retry(settings: Settings) -> None:
    identifier = confirm_and_enqueue(settings)

    async def attempt() -> None:
        stop = asyncio.Event()
        repository = SQLiteRepository(settings.data_dir / "reciboai.db")

        def receiver(_: httpx.Request) -> httpx.Response:
            stop.set()
            return httpx.Response(503)

        try:
            async with httpx.AsyncClient(transport=httpx.MockTransport(receiver)) as client:
                await asyncio.wait_for(
                    deliver_webhooks(
                        repository,
                        HttpWebhookNotifier(client, "https://receiver.example/hooks", None),
                        stop,
                    ),
                    timeout=5,
                )
            assert repository.claim() is None
            with repository.engine.begin() as connection:
                connection.exec_driver_sql(
                    "UPDATE webhook_outbox SET available_at = '2000-01-01 00:00:00'"
                )
            retry = repository.claim()
            assert retry is not None and str(retry.receipt.id) == identifier and retry.attempt == 2
        finally:
            repository.close()

    asyncio.run(attempt())
