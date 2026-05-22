from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/settings/capabilities")
def get_capabilities(request: Request) -> dict:
    return request.app.state.capabilities
