from __future__ import annotations

from fastapi import APIRouter, Request

from ..core.diagnostics import build_diagnostic_bundle

router = APIRouter()


@router.get("/diagnostics/bundle")
def get_diagnostic_bundle(request: Request) -> dict:
    path = build_diagnostic_bundle(request.app.state)
    return {
        "path": str(path),
        "filename": path.name,
        "size_bytes": path.stat().st_size,
    }
