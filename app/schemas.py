from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, StringConstraints

Channel = Literal["email", "sms"]
NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Status(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    SENT = "sent"
    FAILED = "failed"


class CreateRequest(BaseModel):
    user_input: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class CreatedResponse(BaseModel):
    id: str


class StatusResponse(BaseModel):
    id: str
    status: Status


class Notification(BaseModel):
    to: NonEmptyStr
    message: NonEmptyStr
    type: Channel
