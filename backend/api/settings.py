from __future__ import annotations

from fastapi import APIRouter, Request

from ..core.app_settings import AppSettings, AppSettingsPatch

router = APIRouter()


@router.get("/settings/capabilities")
def get_capabilities(request: Request) -> dict:
    return request.app.state.capabilities


@router.get("/settings", response_model=AppSettings)
def get_settings(request: Request) -> AppSettings:
    return request.app.state.app_settings.get()


@router.patch("/settings", response_model=AppSettings)
def patch_settings(payload: AppSettingsPatch, request: Request) -> AppSettings:
    return request.app.state.app_settings.patch(payload)
