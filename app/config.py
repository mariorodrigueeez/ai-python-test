import os
from dataclasses import dataclass, field


def _env(name: str, default: str) -> str:
    return field(default_factory=lambda: os.getenv(name, default))


@dataclass(frozen=True)
class Settings:
    provider_url: str = _env("PROVIDER_URL", "http://localhost:3001")
    # Esta clave viene en el enunciado. En un proyecto real no se escribiría en el código.
    provider_api_key: str = _env("PROVIDER_API_KEY", "test-dev-2026")

    ai_workers: int = 100
    ai_max_attempts: int = 3
    ai_timeout_s: float = 10.0

    notify_workers: int = 10
    # Entre los 6 intentos se esperan al menos 15,5 s en total. El límite del proveedor se
    # mide cada 10 s, así que da tiempo a que vuelva a aceptar envíos.
    notify_max_attempts: int = 6
    notify_timeout_s: float = 10.0
    # El proveedor acepta 5 envíos por segundo. Vamos un poco más despacio para no pasarnos.
    notify_rate_per_s: float = 4.5

    retry_base_s: float = 0.5
    retry_max_s: float = 8.0
    max_pending: int = 10_000
