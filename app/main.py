import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, HTTPException, status

from config import Settings
from pipeline import Pipeline, PipelineBusy
from provider import ProviderClient
from schemas import CreatedResponse, CreateRequest, StatusResponse
from store import RequestRecord, RequestStore

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
# httpx escribe una línea por cada petición. Lo silenciamos para ver bien los avisos importantes.
logging.getLogger("httpx").setLevel(logging.WARNING)


def create_app(
    settings: Settings | None = None, transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    settings = settings or Settings()
    store = RequestStore()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        connections = settings.ai_workers + settings.notify_workers
        async with httpx.AsyncClient(
            base_url=settings.provider_url,
            headers={"X-API-Key": settings.provider_api_key},
            # El proveedor cierra las conexiones sin uso a los 5 s. Las cerramos antes nosotros
            # para no intentar usar una que ya no existe.
            limits=httpx.Limits(
                max_connections=connections,
                max_keepalive_connections=connections,
                keepalive_expiry=2,
            ),
            transport=transport,
        ) as http:
            app.state.pipeline = Pipeline(ProviderClient(http, settings), settings)
            app.state.pipeline.start()
            yield
            await app.state.pipeline.stop()

    app = FastAPI(title="Notification Service (Technical Test)", lifespan=lifespan)

    def find(request_id: str) -> RequestRecord:
        record = store.get(request_id)
        if record is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Request not found")
        return record

    @app.post("/v1/requests", status_code=status.HTTP_201_CREATED)
    async def create_request(body: CreateRequest) -> CreatedResponse:
        return CreatedResponse(id=store.create(body.user_input).id)

    @app.post("/v1/requests/{request_id}/process", status_code=status.HTTP_202_ACCEPTED)
    async def process_request(request_id: str) -> StatusResponse:
        record = find(request_id)
        try:
            app.state.pipeline.submit(record)
        except PipelineBusy as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE, "Queue is full", headers={"Retry-After": "10"}
            ) from exc
        return StatusResponse(id=record.id, status=record.status)

    @app.get("/v1/requests/{request_id}")
    async def get_request(request_id: str) -> StatusResponse:
        record = find(request_id)
        return StatusResponse(id=record.id, status=record.status)

    return app


app = create_app()
