"""Desktop update-channel API."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from financier import __version__
from financier.audit import emit
from financier.updater import UpdateError, unsupported_update_status

router = APIRouter()


class InstallUpdateRequest(BaseModel):
    confirmation: Literal["INSTALL_VERIFIED_UPDATE"]


@router.get("")
async def update_status(request: Request, refresh: bool = False):
    service = getattr(request.app.state, "update_service", None)
    if service is None:
        return unsupported_update_status(__version__).as_dict()
    return (await service.check(force=refresh)).as_dict()


@router.post("/install")
async def install_update(request: Request, _body: InstallUpdateRequest):
    service = getattr(request.app.state, "update_service", None)
    if service is None:
        raise HTTPException(
            status_code=409,
            detail="Automatic installation is only available in the Windows desktop app.",
        )
    try:
        result = await service.download_and_schedule()
    except UpdateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    emit(
        request.app.state.audit_store,
        category="config",
        action="desktop_update_scheduled",
        actor="desktop_user",
        payload={"version": result["version"], "channel": "stable"},
        environment="desktop",
    )
    return result
