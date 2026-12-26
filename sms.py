"""Twilio SMS sending and delivery receipts, independent of the voice task."""

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from uuid import uuid4

from twilio.http.http_client import TwilioHttpClient
from twilio.rest import Client

LOG = logging.getLogger("glass_widow")
E164 = re.compile(r"\+[1-9][0-9]{7,14}")
SmsTransport = Callable[[str, str, str], Awaitable[tuple[str, str]]]

STATUS_ORDER = {
    "pending": 0, "accepted": 1, "queued": 2, "sending": 3, "sent": 4,
    "delivered": 5, "undelivered": 5, "failed": 5, "unavailable": 5, "simulated": 5,
}


@dataclass
class Message:
    text: str
    status: str = "pending"
    sid: str | None = None

    def update(self, sid: str, status: str) -> bool:
        if not sid or (self.sid is not None and self.sid != sid):
            return False
        if status not in STATUS_ORDER or STATUS_ORDER[status] <= STATUS_ORDER[self.status]:
            return False
        self.sid, self.status = sid, status
        return True


class TwilioSMS:
    def __init__(self, account_sid: str, auth_token: str, sender: str):
        self.account_sid = account_sid
        self.auth_token = auth_token
        self.sender = sender

    async def __call__(self, to: str, text: str, callback: str) -> tuple[str, str]:
        def send():
            # The SDK transport belongs to this worker thread. Do not retry ambiguous sends.
            transport = TwilioHttpClient(timeout=8, max_retries=0)
            with transport.session:
                client = Client(self.account_sid, self.auth_token, http_client=transport)
                message = client.messages.create(to=to, from_=self.sender, body=text,
                                                 status_callback=callback)
            return message.sid, message.status

        return await asyncio.to_thread(send)


class Outbox:
    def __init__(self, origin: str, send: SmsTransport | None, changed: Callable[[], None]):
        self.origin = origin
        self.send = send
        self.changed = changed
        self.receipts: dict[str, Message] = {}
        self.tasks: set[asyncio.Task] = set()

    def enqueue(self, destination: str, entry: Message, delay: float = 0) -> None:
        if self.send is None or not E164.fullmatch(destination):
            entry.status = "unavailable"
            LOG.info("SMS unavailable (unconfigured sender or caller ID)")
            return

        receipt = uuid4().hex
        self.receipts[receipt] = entry
        task = asyncio.create_task(self.deliver(destination, entry, receipt, delay))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def deliver(self, destination: str, entry: Message, receipt: str, delay: float) -> None:
        if delay:
            await asyncio.sleep(delay)
        try:
            sid, status = await self.send(destination, entry.text, f"{self.origin}/sms-status/{receipt}")
            entry.update(sid, status)
            LOG.info("SMS request complete (%s)", entry.status)
        except Exception as error:
            if entry.sid is None:
                entry.status = "failed"
            LOG.warning("SMS request failed (%s)", type(error).__name__)
        finally:
            self.changed()

    def callback(self, receipt: str, sid: str, status: str, error_code: str) -> None:
        entry = self.receipts.get(receipt)
        if entry and entry.update(sid, status):
            if status in {"failed", "undelivered"}:
                LOG.warning("SMS %s (Twilio error %s)", status,
                            error_code if error_code.isascii() and error_code.isdecimal() else "unknown")
            self.changed()

    async def drain(self) -> None:
        if self.tasks:
            await asyncio.gather(*self.tasks)
