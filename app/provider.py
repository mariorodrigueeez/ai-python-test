import asyncio

import httpx

from config import Settings
from errors import ProviderError
from schemas import Notification

RETRYABLE_STATUS = {408, 429}
# Con estos errores el mensaje no llegó a salir, así que se puede repetir sin duplicarlo.
NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class RateLimiter:
    """Da turnos separados en el tiempo para no enviar demasiados mensajes de golpe."""

    def __init__(self, rate_per_s: float) -> None:
        self._interval = 1 / rate_per_s
        self._next_slot = 0.0

    async def acquire(self) -> None:
        now = asyncio.get_running_loop().time()
        slot = max(now, self._next_slot)
        self._next_slot = slot + self._interval
        await asyncio.sleep(slot - now)


class ProviderClient:
    def __init__(self, http: httpx.AsyncClient, settings: Settings) -> None:
        self._http = http
        self._settings = settings
        self._notify_limiter = RateLimiter(settings.notify_rate_per_s)

    async def complete(self, messages: list[dict[str, str]]) -> str:
        try:
            response = await self._http.post(
                "/v1/ai/extract",
                json={"messages": messages},
                timeout=self._settings.ai_timeout_s,
            )
        except httpx.TransportError as exc:
            raise ProviderError(f"AI unreachable: {exc!r}", retryable=True) from exc
        _raise_for_status(response, "AI")
        try:
            return str(response.json()["choices"][0]["message"]["content"])
        except (ValueError, LookupError, TypeError) as exc:
            raise ProviderError("AI returned an unexpected body", retryable=True) from exc

    async def notify(self, notification: Notification, trace_id: str) -> None:
        await self._notify_limiter.acquire()
        try:
            response = await self._http.post(
                "/v1/notify",
                params={"trace_id": trace_id},
                json=notification.model_dump(),
                timeout=self._settings.notify_timeout_s,
            )
        except NOT_SENT as exc:
            raise ProviderError(f"notify unreachable: {exc!r}", retryable=True) from exc
        except httpx.TransportError as exc:
            # No sabemos si el mensaje llegó o no. No lo repetimos para no enviarlo dos veces.
            raise ProviderError(f"notify outcome unknown: {exc!r}", retryable=False) from exc
        _raise_for_status(response, "notify")


def _raise_for_status(response: httpx.Response, name: str) -> None:
    code = response.status_code
    if not response.is_success:
        raise ProviderError(f"{name} returned HTTP {code}", retryable=code in RETRYABLE_STATUS or code >= 500)
