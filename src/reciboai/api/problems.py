from collections.abc import Mapping
from http import HTTPStatus

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel


class ProblemDetails(BaseModel):
    type: str = "about:blank"
    title: str
    status: int
    detail: str
    instance: str
    request_id: str | None = None
    existing_receipt_id: str | None = None
    duplicate_by: str | None = None
    errors: list[dict[str, str]] | None = None


def problem(
    request: Request,
    status: int,
    detail: str,
    *,
    title: str | None = None,
    code: str | None = None,
    headers: Mapping[str, str] | None = None,
    existing_receipt_id: str | None = None,
    duplicate_by: str | None = None,
    errors: list[dict[str, str]] | None = None,
) -> JSONResponse:
    reason = HTTPStatus(status).phrase if status in HTTPStatus._value2member_map_ else "HTTP error"
    body = ProblemDetails(
        type=f"urn:reciboai:problem:{code}" if code else "about:blank",
        title=title or reason,
        status=status,
        detail=detail,
        instance=request.url.path,
        request_id=getattr(request.state, "request_id", None),
        existing_receipt_id=existing_receipt_id,
        duplicate_by=duplicate_by,
        errors=errors,
    )
    return JSONResponse(
        body.model_dump(exclude_none=True),
        status_code=status,
        headers=headers,
        media_type="application/problem+json",
    )


def documented_problems(*statuses: int) -> dict[int | str, dict[str, object]]:
    return {
        status: {
            "description": HTTPStatus(status).phrase,
            "content": {"application/problem+json": {"schema": ProblemDetails.model_json_schema()}},
        }
        for status in statuses
    }
