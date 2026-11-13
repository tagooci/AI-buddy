from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CreateMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(strict=True, min_length=1, max_length=10000)
    client_request_id: UUID

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str) -> str:
        if not value.strip() or "\x00" in value:
            raise ValueError("Text must not be blank or contain null characters.")
        try:
            value.encode("utf-8")
        except UnicodeError as error:
            raise ValueError("Text must be valid UTF-8.") from error
        return value


class RetryMessageRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_request_id: UUID


class LeaveDecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["confirm", "cancel"]
    client_request_id: UUID
