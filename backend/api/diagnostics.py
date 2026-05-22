from __future__ import annotations

from fastapi import APIRouter

from ..core.diagnostics import build_diagnostic_bundle_stub

router = APIRouter()


@router.get("/diagnostics/bundle")
def get_diagnostic_bundle() -> dict:
    return build_diagnostic_bundle_stub()
