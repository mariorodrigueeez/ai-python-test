from dataclasses import dataclass
from uuid import uuid4

from schemas import Status


@dataclass
class RequestRecord:
    id: str
    user_input: str
    status: Status = Status.QUEUED


class RequestStore:
    """Guarda las solicitudes en memoria. Si el servicio se reinicia, se pierden."""

    def __init__(self) -> None:
        self._records: dict[str, RequestRecord] = {}

    def create(self, user_input: str) -> RequestRecord:
        record = RequestRecord(id=str(uuid4()), user_input=user_input)
        self._records[record.id] = record
        return record

    def get(self, request_id: str) -> RequestRecord | None:
        return self._records.get(request_id)
