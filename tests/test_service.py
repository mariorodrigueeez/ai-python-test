import asyncio
import json
import random
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from config import Settings
from main import create_app
from pipeline import Pipeline
from provider import RateLimiter

GOOD = '{"to": "a@b.com", "message": "hola", "type": "email"}'
REFUSAL = "Lo siento, no puedo."
FAST = {"retry_base_s": 0.001, "retry_max_s": 0.002, "notify_rate_per_s": 1000, "ai_workers": 5}


class FakeProvider:
    """Proveedor falso: devuelve las respuestas de la lista en orden y repite la última."""

    def __init__(self, ai=(GOOD,), notify=(200,), ai_delay=0.0):
        self.scripts = {"/v1/ai/extract": list(ai), "/v1/notify": list(notify)}
        self.calls = {"/v1/ai/extract": [], "/v1/notify": []}
        self.ai_delay = ai_delay

    async def __call__(self, request):
        path = request.url.path
        self.calls[path].append(request)
        script = self.scripts[path]
        step = script.pop(0) if len(script) > 1 else script[0]
        if path == "/v1/ai/extract":
            await asyncio.sleep(self.ai_delay)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, int):
            return httpx.Response(step, json={})
        return httpx.Response(200, json={"choices": [{"message": {"content": step}}]})

    @property
    def ai_calls(self):
        return self.calls["/v1/ai/extract"]

    @property
    def notify_calls(self):
        return self.calls["/v1/notify"]


def client_for(provider, **overrides):
    settings = Settings(**(FAST | overrides))
    return TestClient(create_app(settings, httpx.MockTransport(provider)))


def create(client, text="Email a a@b.com: hola"):
    response = client.post("/v1/requests", json={"user_input": text})
    assert response.status_code == 201
    return response.json()["id"]


def wait_final(client, request_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        body = client.get(f"/v1/requests/{request_id}").json()
        if body["status"] in ("sent", "failed"):
            return body["status"]
        time.sleep(0.005)
    pytest.fail(f"still {body['status']}")


def run(provider, **overrides):
    with client_for(provider, **overrides) as client:
        request_id = create(client)
        assert client.post(f"/v1/requests/{request_id}/process").status_code == 202
        return request_id, wait_final(client, request_id)


def test_happy_path_sends_expected_payload():
    provider = FakeProvider()
    request_id, status = run(provider)
    assert status == "sent"
    [ai], [notify] = provider.ai_calls, provider.notify_calls
    assert ai.headers["X-API-Key"] == notify.headers["X-API-Key"] == "test-dev-2026"
    assert [m["role"] for m in json.loads(ai.content)["messages"]] == ["system", "user"]
    assert json.loads(notify.content) == json.loads(GOOD)
    assert notify.url.params["trace_id"] == request_id


def test_process_does_not_wait_for_the_ai():
    with client_for(FakeProvider(ai_delay=1)) as client:
        request_id = create(client)
        assert client.get(f"/v1/requests/{request_id}").json() == {"id": request_id, "status": "queued"}
        start = time.monotonic()
        client.post(f"/v1/requests/{request_id}/process")
        assert time.monotonic() - start < 0.4
        assert client.get(f"/v1/requests/{request_id}").json()["status"] == "processing"


def test_retries_ai_with_correction_and_original_user_text():
    provider = FakeProvider(ai=[REFUSAL, 500, httpx.ReadTimeout("slow"), GOOD])
    assert run(provider, ai_max_attempts=4)[1] == "sent"
    messages = json.loads(provider.ai_calls[1].content)["messages"]
    assert "rejected: no JSON object found" in messages[0]["content"]
    assert messages[-1] == {"role": "user", "content": "Email a a@b.com: hola"}


def test_fails_after_exhausting_ai_attempts():
    provider = FakeProvider(ai=[REFUSAL])
    assert run(provider)[1] == "failed"
    assert len(provider.ai_calls) == 3
    assert not provider.notify_calls


def test_notify_retries_transient_errors_without_calling_the_ai_again():
    provider = FakeProvider(notify=[429, 500, httpx.ConnectError("down"), 200])
    assert run(provider)[1] == "sent"
    assert len(provider.notify_calls) == 4
    assert len(provider.ai_calls) == 1


@pytest.mark.parametrize("step", [401, 422, httpx.ReadTimeout("maybe delivered")])
def test_notify_does_not_retry_permanent_or_ambiguous_errors(step):
    provider = FakeProvider(notify=[step])
    assert run(provider)[1] == "failed"
    assert len(provider.notify_calls) == 1


def test_notify_backoff_outlasts_the_provider_rate_limit_window(monkeypatch):
    monkeypatch.setattr(random, "uniform", lambda low, high: low)  # siempre la espera más corta
    settings = Settings()
    retrying = Pipeline(provider=None, settings=settings)._retrying(settings.notify_max_attempts)
    waits = [retrying.wait(SimpleNamespace(attempt_number=n)) for n in range(1, settings.notify_max_attempts)]
    assert sum(waits) > 10


def test_process_is_idempotent():
    provider = FakeProvider(ai_delay=0.05)
    with client_for(provider) as client:
        request_id = create(client)
        url = f"/v1/requests/{request_id}/process"
        assert [client.post(url).status_code for _ in range(5)] == [202] * 5
        assert wait_final(client, request_id) == "sent"
        assert client.post(url).json()["status"] == "sent"
    assert len(provider.notify_calls) == 1


def test_failed_request_can_be_processed_again():
    provider = FakeProvider(ai=[REFUSAL, GOOD])
    with client_for(provider, ai_max_attempts=1) as client:
        request_id = create(client)
        for expected in ("failed", "sent"):
            client.post(f"/v1/requests/{request_id}/process")
            assert wait_final(client, request_id) == expected


def test_worker_survives_unexpected_errors():
    provider = FakeProvider(ai=[RuntimeError("bug"), GOOD])
    with client_for(provider, ai_workers=1) as client:
        for expected in ("failed", "sent"):
            request_id = create(client)
            client.post(f"/v1/requests/{request_id}/process")
            assert wait_final(client, request_id) == expected


def test_full_queue_returns_503_and_keeps_request_queued():
    with client_for(FakeProvider(ai_delay=5), ai_workers=1, max_pending=1) as client:
        ids = [create(client) for _ in range(3)]
        codes = []
        for request_id in ids:
            codes.append(client.post(f"/v1/requests/{request_id}/process").status_code)
            time.sleep(0.05)
        assert codes == [202, 202, 503]
        assert client.get(f"/v1/requests/{ids[2]}").json()["status"] == "queued"


def test_input_errors():
    with client_for(FakeProvider()) as client:
        assert client.get("/v1/requests/nope").status_code == 404
        assert client.post("/v1/requests/nope/process").status_code == 404
        for body in ({}, {"user_input": "   "}, {"user_input": "x" * 2001}):
            assert client.post("/v1/requests", json=body).status_code == 422


def test_rate_limiter_spaces_out_calls():
    async def scenario():
        limiter = RateLimiter(rate_per_s=50)
        start = time.monotonic()
        await asyncio.gather(*(limiter.acquire() for _ in range(6)))
        return time.monotonic() - start

    assert asyncio.run(scenario()) >= 0.095
