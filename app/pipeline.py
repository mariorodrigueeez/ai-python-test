import asyncio
import logging
from collections.abc import Awaitable

from tenacity import AsyncRetrying, retry_if_exception, stop_after_attempt, wait_exponential_jitter

from config import Settings
from errors import ExtractionError, PipelineError, is_retryable
from guardrails import parse_notification
from prompts import build_messages
from provider import ProviderClient
from schemas import Notification, Status
from store import RequestRecord

logger = logging.getLogger("pipeline")


class PipelineBusy(Exception):
    """Hay demasiadas solicitudes esperando y no caben más."""


class Pipeline:
    """Procesa las solicitudes en segundo plano, en dos pasos con una cola cada uno.

    1. Extracción: la IA es lenta, así que se atienden muchas solicitudes a la vez.
    2. Envío: el proveedor limita los envíos, así que salen poco a poco.
    """

    def __init__(self, provider: ProviderClient, settings: Settings) -> None:
        self._provider = provider
        self._settings = settings
        self._to_extract: asyncio.Queue[RequestRecord] = asyncio.Queue(settings.max_pending)
        self._to_notify: asyncio.Queue[tuple[RequestRecord, Notification]] = asyncio.Queue(
            settings.max_pending
        )
        self._workers: list[asyncio.Task[None]] = []

    def start(self) -> None:
        self._workers = [
            *(asyncio.create_task(self._extract_worker()) for _ in range(self._settings.ai_workers)),
            *(asyncio.create_task(self._notify_worker()) for _ in range(self._settings.notify_workers)),
        ]

    async def stop(self) -> None:
        for worker in self._workers:
            worker.cancel()
        await asyncio.gather(*self._workers, return_exceptions=True)

    def submit(self, record: RequestRecord) -> None:
        """Pone la solicitud en la cola. Si ya está en marcha o enviada, no hace nada."""
        if record.status in (Status.PROCESSING, Status.SENT):
            return
        # Aquí no hay ningún `await`, así que nadie puede colarse a mitad: dos llamadas a la
        # vez no pueden enviar el mensaje dos veces.
        try:
            self._to_extract.put_nowait(record)
        except asyncio.QueueFull as exc:
            raise PipelineBusy from exc
        record.status = Status.PROCESSING

    async def _extract_worker(self) -> None:
        while True:
            record = await self._to_extract.get()
            await self._guard(record, self._extract_step(record))

    async def _notify_worker(self) -> None:
        while True:
            record, notification = await self._to_notify.get()
            await self._guard(record, self._notify_step(record, notification))

    async def _guard(self, record: RequestRecord, step: Awaitable[None]) -> None:
        """Si algo falla, marca la solicitud como `failed` y el worker sigue con la siguiente."""
        try:
            await step
        except PipelineError as exc:
            record.status = Status.FAILED
            logger.warning("request %s failed: %s", record.id, exc)
        except Exception:
            record.status = Status.FAILED
            logger.exception("request %s failed unexpectedly", record.id)

    async def _extract_step(self, record: RequestRecord) -> None:
        notification = await self._extract(record.user_input)
        await self._to_notify.put((record, notification))

    async def _notify_step(self, record: RequestRecord, notification: Notification) -> None:
        async for attempt in self._retrying(self._settings.notify_max_attempts):
            with attempt:
                await self._provider.notify(notification, trace_id=record.id)
        record.status = Status.SENT

    async def _extract(self, user_input: str) -> Notification:
        rejection: str | None = None
        async for attempt in self._retrying(self._settings.ai_max_attempts):
            with attempt:
                raw = await self._provider.complete(build_messages(user_input, rejection))
                try:
                    return parse_notification(raw, user_input)
                except ExtractionError as exc:
                    rejection = str(exc)
                    raise
        raise AssertionError("unreachable: tenacity returns or re-raises")

    def _retrying(self, attempts: int) -> AsyncRetrying:
        return AsyncRetrying(
            stop=stop_after_attempt(attempts),
            wait=wait_exponential_jitter(
                initial=self._settings.retry_base_s,
                max=self._settings.retry_max_s,
                jitter=self._settings.retry_base_s,
            ),
            retry=retry_if_exception(is_retryable),
            reraise=True,
        )
