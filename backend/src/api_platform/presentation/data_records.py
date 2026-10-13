"""Single-object ingestion. Never echo payload, fingerprint, nonce, ciphertext or keys."""

from typing import Protocol, cast
from uuid import UUID

from fastapi import APIRouter, Request
from pydantic import Field, JsonValue, ValidationError
from starlette.responses import JSONResponse

from api_platform.application.data_crypto import DataUnavailableError
from api_platform.application.data_records import RecordMetadata
from api_platform.application.data_types import DataActor
from api_platform.domain.data_rules import Json
from api_platform.presentation.auth import EmptyBody, ProtocolFailure, bearer
from api_platform.presentation.data_types import request_body
from api_platform.presentation.identity import identifier

router = APIRouter(prefix="/api/v1/data-records")


class RecordOperations(Protocol):
    async def actor(self, bearer: str) -> DataActor: ...
    async def preflight(self, actor: DataActor) -> None: ...
    async def submit(
        self,
        actor: DataActor,
        type_id: UUID,
        submission_id: UUID,
        payload: dict[str, Json],
        request_id: str,
    ) -> RecordMetadata: ...


class SubmitRecord(EmptyBody):
    type_id: str = Field(min_length=36, max_length=36)
    submission_id: str = Field(min_length=36, max_length=36)
    payload: dict[str, JsonValue] = Field(repr=False)


def summary(value: RecordMetadata) -> dict[str, object]:
    return {
        "id": str(value.id),
        "type_id": str(value.type_id),
        "owner_id": str(value.owner_id),
        "submission_id": str(value.submission_id),
        "created_at": value.created_at.isoformat(),
        "projection": value.projection,
    }


@router.post("")
async def submit(request: Request) -> JSONResponse:
    service = getattr(request.app.state, "data_records", None)
    if service is None:
        raise DataUnavailableError()
    operations = cast(RecordOperations, service)
    actor = await operations.actor(bearer(request))
    await operations.preflight(actor)
    if request.query_params:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    try:
        parsed = SubmitRecord.model_validate(await request_body(request))
    except ValidationError:
        raise ProtocolFailure(422, "VALIDATION_FAILED") from None
    submission_id = identifier(parsed.submission_id)
    if submission_id.version != 4:
        raise ProtocolFailure(422, "VALIDATION_FAILED")
    result = await operations.submit(
        actor,
        identifier(parsed.type_id),
        submission_id,
        parsed.payload,
        request.state.request_id,
    )
    return JSONResponse(
        {"code": 201, "message": "success", "data": summary(result)}, status_code=201
    )
