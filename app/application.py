"""FastAPI application factory, HTTP routes, and static frontend serving."""

from __future__ import annotations

import hmac
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Literal

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .db import default_db_path
from .domain import DeskError
from .service import DeskService

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


# ----------------------------------------------------------------- request models
class LoginRequest(BaseModel):
    user: str
    pin: str


class LotCreateRequest(BaseModel):
    lot_id: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
    part_no: str
    machine: str = Field(min_length=1, max_length=32)
    qty: int = Field(gt=0, le=1_000_000)


class ReadingCreateRequest(BaseModel):
    measured_mm: Any
    sample_no: int | None = Field(default=None, gt=0)
    confirm_outlier: bool = False


class VoidRequest(BaseModel):
    reason: str
    expected_version: int | None = None


class FinalInspectionRequest(BaseModel):
    result: Literal["PASS", "FAIL"]
    note: str = ""


class SplitRequest(BaseModel):
    source_bucket: Literal["in_process", "good", "rework", "scrap"] = "in_process"
    good_qty: int = Field(default=0, ge=0)
    rework_qty: int = Field(default=0, ge=0)
    scrap_qty: int = Field(default=0, ge=0)
    expected_version: int | None = None


class ContainmentRequest(BaseModel):
    good_qty: int = Field(ge=0)
    rework_qty: int = Field(ge=0)
    scrap_qty: int = Field(ge=0)
    note: str


# ------------------------------------------------------------------ dependencies
def _service(request: Request) -> DeskService:
    return request.app.state.service


def _token(request: Request, authorization: str | None) -> str | None:
    token = request.cookies.get("session")
    if token:
        return token
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip() or None
    return None


def current_user(
    request: Request,
    authorization: str | None = Header(default=None),
) -> dict[str, str]:
    service = _service(request)
    token = _token(request, authorization)
    session = service.get_session(token)
    if session is None:
        raise DeskError(401, "UNAUTHENTICATED", "Login required")
    return session


def require_roles(*roles: str) -> Callable[..., dict[str, str]]:
    def dependency(user: dict[str, str] = Depends(current_user)) -> dict[str, str]:
        if user["role"] not in roles:
            raise DeskError(403, "FORBIDDEN", f"Role {user['role']} is not allowed to do this")
        return user

    return dependency


# ----------------------------------------------------------------------- factory
def create_app(
    db_path: str | os.PathLike[str] | None = None,
    *,
    api_key: str | None = None,
    now_fn: Callable[[], datetime] | None = None,
) -> FastAPI:
    service = DeskService(
        db_path if db_path is not None else default_db_path(),
        api_key=api_key,
        now_fn=now_fn,
    )
    app = FastAPI(title="Quality Inspection & Scrap Containment Desk", version="1.0.0")
    app.state.service = service

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.is_file():
            raise DeskError(404, "FRONTEND_NOT_FOUND", "Frontend assets are not present")
        return FileResponse(index_file)

    @app.exception_handler(DeskError)
    async def desk_error_handler(request: Request, exc: DeskError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    # ------------------------------------------------------------------- auth
    @app.post("/auth/login")
    def login(body: LoginRequest, response: Response) -> dict[str, Any]:
        result = service.login(body.user, body.pin)
        response.set_cookie(
            key="session",
            value=result["token"],
            httponly=True,
            samesite="lax",
            path="/",
        )
        return result

    @app.post("/auth/logout")
    def logout(
        request: Request,
        response: Response,
        authorization: str | None = Header(default=None),
    ) -> dict[str, bool]:
        token = _token(request, authorization)
        service.logout(token)
        response.delete_cookie("session", path="/")
        return {"ok": True}

    @app.get("/auth/me")
    def me(user: dict[str, str] = Depends(current_user)) -> dict[str, str]:
        return {"user": user["user"], "role": user["role"]}

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    # ------------------------------------------------------------------- lots
    @app.post("/lots", status_code=201)
    def create_lot(
        body: LotCreateRequest,
        user: dict[str, str] = Depends(
            require_roles("inspector", "production_lead", "quality_head")
        ),
    ) -> dict[str, Any]:
        return service.create_lot(body.lot_id, body.part_no, body.machine, body.qty, user)

    @app.get("/lots")
    def list_lots(
        user: dict[str, str] = Depends(
            require_roles("inspector", "production_lead", "quality_head")
        ),
    ) -> list[dict[str, Any]]:
        return service.list_lots()

    @app.get("/lots/{lot_id}")
    def get_lot(
        lot_id: str,
        user: dict[str, str] = Depends(
            require_roles("inspector", "production_lead", "quality_head")
        ),
    ) -> dict[str, Any]:
        return service.get_lot(lot_id)

    # --------------------------------------------------------------- readings
    @app.post("/lots/{lot_id}/readings", status_code=201)
    def record_reading(
        lot_id: str,
        body: ReadingCreateRequest,
        user: dict[str, str] = Depends(require_roles("inspector", "quality_head")),
    ) -> dict[str, Any]:
        return service.record_reading(
            lot_id,
            body.measured_mm,
            user=user,
            sample_no=body.sample_no,
            confirm_outlier=body.confirm_outlier,
        )

    @app.post("/lots/{lot_id}/readings/{insp_id}/void")
    def void_reading(
        lot_id: str,
        insp_id: str,
        body: VoidRequest,
        user: dict[str, str] = Depends(require_roles("inspector", "quality_head")),
    ) -> dict[str, Any]:
        return service.void_reading(
            lot_id,
            insp_id,
            body.reason,
            user=user,
            expected_version=body.expected_version,
        )

    @app.post("/lots/{lot_id}/final-inspection")
    def final_inspection(
        lot_id: str,
        body: FinalInspectionRequest,
        user: dict[str, str] = Depends(require_roles("inspector", "quality_head")),
    ) -> dict[str, Any]:
        return service.final_inspection(lot_id, body.result, body.note, user=user)

    # ------------------------------------------------------------ split / sort
    @app.post("/lots/{lot_id}/split")
    def split_lot(
        lot_id: str,
        body: SplitRequest,
        user: dict[str, str] = Depends(
            require_roles("inspector", "production_lead", "quality_head")
        ),
    ) -> dict[str, Any]:
        return service.split_lot(
            lot_id,
            user=user,
            source_bucket=body.source_bucket,
            good_qty=body.good_qty,
            rework_qty=body.rework_qty,
            scrap_qty=body.scrap_qty,
            expected_version=body.expected_version,
        )

    @app.post("/lots/{lot_id}/containment")
    def containment_signoff(
        lot_id: str,
        body: ContainmentRequest,
        user: dict[str, str] = Depends(require_roles("quality_head")),
    ) -> dict[str, Any]:
        return service.containment_signoff(
            lot_id,
            user=user,
            good_qty=body.good_qty,
            rework_qty=body.rework_qty,
            scrap_qty=body.scrap_qty,
            note=body.note,
        )

    # ---------------------------------------------------------- dispatch gate
    @app.get("/dispatch/check/{lot_id}")
    def dispatch_check(
        lot_id: str,
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
    ) -> JSONResponse:
        expected = service.api_key
        if not x_api_key or not hmac.compare_digest(str(x_api_key), str(expected)):
            return JSONResponse(
                status_code=401,
                content={
                    "lot_id": lot_id,
                    "allowed": False,
                    "status": "UNKNOWN",
                    "reason": "unauthorized",
                    "detail": "Valid X-API-Key required",
                },
            )
        try:
            result = service.dispatch_check(lot_id)
            return JSONResponse(status_code=200, content=result)
        except Exception:
            # Fail closed on any cache/service error.
            return JSONResponse(
                status_code=503,
                content={
                    "lot_id": lot_id,
                    "allowed": False,
                    "status": "UNKNOWN",
                    "reason": "service_unavailable",
                },
            )

    return app
