import asyncio
import logging
from contextlib import suppress

import httpx
from starlette.concurrency import run_in_threadpool

from reciboai.application.dto import ReceiptResponse
from reciboai.application.ports import WebhookNotifier, WebhookQueue
from reciboai.domain.receipts import Receipt

logger = logging.getLogger(__name__)


class HttpWebhookNotifier:
    def __init__(self, client: httpx.AsyncClient, url: str, secret: str | None) -> None:
        self.client = client
        self.url = httpx.URL(url)
        self.secret = secret

    async def notify(self, receipt: Receipt) -> None:
        event_id = f"receipt.confirmed:{receipt.id}"
        body = {
            "event": "receipt.confirmed",
            "event_id": event_id,
            "receipt": ReceiptResponse.from_receipt(receipt).model_dump(mode="json"),
        }
        if self.secret:
            body["secret"] = self.secret
        async with asyncio.timeout(25):
            response = await self.client.post(
                self.url, json=body, headers={"Idempotency-Key": event_id}, timeout=10.0
            )
            if self.url.host == "script.google.com" and response.status_code in {302, 303}:
                target = self.url.join(response.headers.get("location", ""))
                if target.scheme == "https" and target.host == "script.googleusercontent.com":
                    response = await self.client.get(target, timeout=10.0)
            response.raise_for_status()
            if self.url.host == "script.google.com":
                result = response.json()
                if not isinstance(result, dict) or result.get("ok") is not True:
                    raise ValueError("Apps Script rejected the event")


async def deliver_webhooks(
    queue: WebhookQueue, notifier: WebhookNotifier, stop: asyncio.Event
) -> None:
    while not stop.is_set():
        try:
            delivery = await run_in_threadpool(queue.claim)
            if delivery is not None:
                receipt, attempt = delivery.receipt, delivery.attempt
                try:
                    await notifier.notify(receipt)
                except (httpx.HTTPError, TimeoutError, ValueError) as exc:
                    logger.warning(
                        "webhook_retry_scheduled",
                        extra={
                            "receipt_id": str(receipt.id),
                            "attempt": attempt,
                            "error_type": type(exc).__name__,
                        },
                    )
                    await run_in_threadpool(queue.retry, receipt.id, attempt)
                else:
                    await run_in_threadpool(queue.delivered, receipt.id, attempt)
                    logger.info(
                        "webhook_delivered",
                        extra={"receipt_id": str(receipt.id), "attempt": attempt},
                    )
                continue
        except Exception:
            logger.exception("webhook_queue_error")
        with suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=2)
