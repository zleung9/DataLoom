"""Unified Atlas API.

This is the first migration slice. It owns identity, permissions, API keys,
object metadata and immutable transfer records. Existing module handlers are
mounted behind this boundary as they are migrated.
"""

from __future__ import annotations

import sys
import re
from sqlalchemy import UniqueConstraint, func, or_
from sqlalchemy.exc import IntegrityError
from starlette.exceptions import HTTPException as StarletteError
from apps.api.modules.resources import router
from apps.api.services.transfers import transfer
import hashlib
import hmac
import json
import os
import secrets
import base64
import uuid
from .services import keyring
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

from fastapi import (
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Request,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    String,
    Text,
    create_engine,
    select,
    text,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    sessionmaker,
    Session,
)
from apps.api.modules.bench import BenchService

try:
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
except ImportError:  # pragma: no cover - the deployment base image provides it
    Argon2id = None


UTC = timezone.utc
MODULES = {"polymer", "literature", "bench"}
ROLE_SCOPES = {
    "member": {"read", "download"},
    "viewer": {"read", "download"},
    "contributor": {"read", "download", "upload"},
    "admin": {"read", "download", "upload", "admin"},
}


def hash_passphrase(value: str) -> str:
    """Hash a user passphrase with a memory-hard stdlib primitive.

    The encoded format keeps parameters with the digest so future upgrades can
    be introduced without changing the user table.
    """
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        value.encode("utf-8"),
        salt=salt,
        n=2**15,
        r=8,
        p=1,
        dklen=32,
        maxmem=64 * 1024 * 1024,
    )
    encode = lambda data: base64.urlsafe_b64encode(data).decode("ascii")
    return f"scrypt$32768$8$1${encode(salt)}${encode(digest)}"


def verify_passphrase(encoded: str, value: str) -> bool:
    try:
        if encoded.startswith("argon2id$"):
            if Argon2id is None:
                return False
            _, parameters, salt_text, expected_text = encoded.split("$", 3)
            params = dict(item.split("=", 1) for item in parameters.split(","))
            salt = base64.b64decode(salt_text)
            expected = base64.b64decode(expected_text)
            actual = Argon2id(
                salt=salt,
                length=len(expected),
                iterations=int(params["t"]),
                lanes=int(params["p"]),
                memory_cost=int(params["m"]),
            ).derive(value.encode("utf-8"))
            return hmac.compare_digest(actual, expected)
        scheme, n, r, p, salt, expected = encoded.split("$", 5)
        if scheme != "scrypt":
            return False
        actual = hashlib.scrypt(
            value.encode("utf-8"),
            salt=base64.urlsafe_b64decode(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=32,
            maxmem=64 * 1024 * 1024,
        )
        return hmac.compare_digest(actual, base64.urlsafe_b64decode(expected))
    except (TypeError, ValueError):
        return False


def utcnow() -> datetime:
    return datetime.now(UTC)


def is_expired(value: datetime | None) -> bool:
    if value is None:
        return False
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value <= utcnow()


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def create_engine_for(url: str):
    kwargs = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"
    revision: Mapped[int] = mapped_column(default=1)
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    username: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    passphrase_hash: Mapped[str] = mapped_column(Text)
    role: Mapped[str] = mapped_column(String(32), default="member")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_passphrase: Mapped[bool] = mapped_column(Boolean, default=False)
    legacy_id: Mapped[str | None] = mapped_column(
        String(120), unique=True, nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class AccountAccess(Base):
    __tablename__ = "account_access"
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    approved: Mapped[bool] = mapped_column(Boolean, default=False)
    allow_upload: Mapped[bool] = mapped_column(Boolean, default=False)


class AccessChange(Base):
    __tablename__ = "access_changes"
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    operation: Mapped[str] = mapped_column(String(32))
    previous: Mapped[str] = mapped_column(Text)
    updated: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class UserModuleRole(Base):
    __tablename__ = "user_module_roles"
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    module: Mapped[str] = mapped_column(String(32), index=True)
    role: Mapped[str] = mapped_column(String(32), default="viewer")


class SessionRecord(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class ApiKey(Base):
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(200))
    purpose: Mapped[str] = mapped_column(
        String(16), default="personal", server_default="personal"
    )
    ciphertext: Mapped[str | None] = mapped_column(Text)
    key_version: Mapped[str | None] = mapped_column(String(40))
    prefix: Mapped[str] = mapped_column(String(32), index=True)
    secret_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    scopes_json: Mapped[str] = mapped_column(Text, default="[]")
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_used_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )

    @property
    def scopes(self) -> set[str]:
        return set(json.loads(self.scopes_json or "[]"))


class KeyEvent(Base):
    __tablename__ = "key_events"
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    key_id: Mapped[str] = mapped_column(ForeignKey("api_keys.id"), index=True)
    operation: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class StoredFile(Base):
    __tablename__ = "files"
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    module: Mapped[str] = mapped_column(String(32), index=True)
    resource_type: Mapped[str] = mapped_column(String(80), index=True)
    resource_id: Mapped[str] = mapped_column(String(200), index=True)
    original_name: Mapped[str] = mapped_column(String(512))
    object_key: Mapped[str] = mapped_column(String(800), unique=True)
    media_type: Mapped[str] = mapped_column(
        String(200), default="application/octet-stream"
    )
    size: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class TransferEvent(Base):
    __tablename__ = "transfer_events"
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    chunk_file: Mapped[str | None] = mapped_column(Text)
    chunk_offset: Mapped[int | None] = mapped_column(BigInteger)
    external_id: Mapped[str | None] = mapped_column(Text)
    version: Mapped[str | None] = mapped_column(Text)
    api_key_id: Mapped[str | None] = mapped_column(
        ForeignKey("api_keys.id"), index=True
    )
    operation: Mapped[str] = mapped_column(String(16), index=True)
    module: Mapped[str] = mapped_column(String(32), index=True)
    resource_type: Mapped[str] = mapped_column(String(80))
    resource_id: Mapped[str] = mapped_column(String(200))
    file_id: Mapped[str | None] = mapped_column(
        ForeignKey("files.id"), nullable=True, index=True
    )
    status: Mapped[str] = mapped_column(String(20), index=True)
    bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str] = mapped_column(String(80), index=True)
    client_ip: Mapped[str] = mapped_column(String(100), default="")
    user_agent: Mapped[str] = mapped_column(String(512), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class BenchSubmission(Base):
    __tablename__ = "bench_submissions"
    __table_args__ = (UniqueConstraint("user_id", "idempotency_key"),)
    id: Mapped[str] = mapped_column(
        String(32), primary_key=True, default=lambda: uuid.uuid4().hex
    )
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    dataset_id: Mapped[str] = mapped_column(String(200), index=True)
    question_id: Mapped[str] = mapped_column(String(200), index=True)
    model_id: Mapped[str] = mapped_column(String(200), index=True)
    payload: Mapped[str] = mapped_column(Text, default="{}")
    schema_version: Mapped[str] = mapped_column(String(40))
    idempotency_key: Mapped[str] = mapped_column(String(200), index=True)
    request_id: Mapped[str] = mapped_column(String(80), index=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./atlas.db")
POLYMER_DATABASE_URL = os.getenv("POLYMER_DATABASE_URL", "")
STORAGE_ROOT = Path(os.getenv("ATLAS_STORAGE_ROOT", "./storage")).resolve()
WEB_ROOT = Path(__file__).resolve().parents[1] / "web"
engine = create_engine_for(DATABASE_URL)
SessionLocal = sessionmaker(engine, expire_on_commit=False)
PolymerEngine = (
    create_engine_for(POLYMER_DATABASE_URL) if POLYMER_DATABASE_URL else None
)
Base.metadata.create_all(engine)
STORAGE_ROOT.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="DataLoom API", version="0.5.1")
app.mount("/static", StaticFiles(directory=str(WEB_ROOT)), name="static")


@app.middleware("http")
async def identify(request, call_next):
    import time

    started = time.perf_counter()
    rid = request.headers.get("X-Request-ID", "")
    request.state.rid = (
        rid
        if re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", rid) and not rid.startswith("ak_")
        else uuid.uuid4().hex
    )
    try:
        response = await call_next(request)
    except Exception as exc:
        print("Atlas error", request.state.rid, type(exc).__name__, flush=True)
        response = JSONResponse(
            {
                "detail": "服务暂时不可用，请稍后重试",
                "code": "server_error",
                "request_id": request.state.rid,
            },
            500,
        )
    response.headers["Server-Timing"] = (
        f"app;dur={(time.perf_counter() - started) * 1000:.1f}"
    )
    response.headers["X-Request-ID"] = request.state.rid
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@app.exception_handler(StarletteError)
async def atlas_http_error(request: Request, exc: HTTPException):
    request_id = request.state.rid
    code = {
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        410: "gone",
        409: "conflict",
        422: "validation_error",
    }.get(exc.status_code, "request_failed")
    detail = exc.detail if isinstance(exc.detail, str) else "请求失败"
    detail = {
        "API Key required": "此操作必须使用 API Key",
        "Invalid or expired API Key": "API Key 无效、过期或已撤销",
        "Login session required": "请先登录",
        "Invalid or expired session": "会话已过期，请重新登录",
        "User is disabled": "账户已停用",
        "Invalid credentials": "用户名或 Passphrase 不正确",
        "Username or email already exists": "用户名或邮箱已存在",
        "Passphrase reset required": "需要重设 Passphrase，请联系管理员",
        "User not found": "用户不存在",
        "API Key not found": "密钥不存在",
        "Not Found": "资源不存在",
        "Unknown module": "未知模块",
        "Method Not Allowed": "不支持此操作",
    }.get(detail, detail)
    if detail.startswith(("Missing scope", "Role cannot grant", "No read")):
        detail = "权限不足，需要 " + detail.split()[-1]
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": detail, "code": code, "request_id": request_id},
    )


@app.exception_handler(RequestValidationError)
async def atlas_validation_error(request: Request, exc: RequestValidationError):
    request_id = request.state.rid
    route = request.url.path.split("/")[3:]
    detail = "请求参数不正确"
    if route and (
        route[0] in ("uploads", "exports", "data")
        or route[:2]
        in (["polymer", "uploads"], ["polymer", "batches"], ["bench", "evaluations"])
    ):
        fields = [
            ".".join(
                str(k)
                for k in item["loc"]
                if isinstance(k, int)
                or str(k)
                in {
                    "body",
                    "header",
                    "files",
                    "path",
                    "metadata",
                    "sha256",
                    "size",
                    "module",
                    "target",
                    "resources",
                    "Upload-Offset",
                }
            )
            for item in exc.errors()[:4]
        ]
        detail += " · " + ", ".join(fields)
        with SessionLocal() as db:
            obj = exc.body if isinstance(exc.body, dict) else {}
            m = route[0] if route[0] in MODULES else obj.get("module")
            if (
                route[0] == "uploads"
                and len(route) > 1
                and db.bind.dialect.name == "postgresql"
            ):
                m = db.scalar(
                    text("select module from transfer_jobs where id=:id"),
                    dict(id=route[1]),
                )
            if not isinstance(m, str) or m not in MODULES:
                m = "unknown"
            try:
                with transfer(
                    sys.modules[__name__],
                    db,
                    request,
                    m,
                    "download" if route[0] == "exports" else "upload",
                    "invalid-request",
                    route[0],
                    route[1] if route[0] == "uploads" and len(route) > 1 else None,
                ):
                    raise HTTPException(422, detail)
            except HTTPException as error:
                if error.status_code in (401, 403):
                    return await atlas_http_error(request, error)
    return JSONResponse(
        status_code=422,
        content={
            "detail": detail,
            "code": "validation_error",
            "request_id": request_id,
        },
    )


class RegisterBody(BaseModel):
    username: str = Field(min_length=3, max_length=120, pattern=r"^[A-Za-z0-9_.-]+$")
    email: str = Field(min_length=5, max_length=320)
    passphrase: str = Field(min_length=12, max_length=256)


class LoginBody(BaseModel):
    username: str
    passphrase: str


class ApiKeyBody(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    scopes: list[str] = Field(
        default_factory=lambda: ["polymer:read", "literature:read", "bench:read"]
    )
    temporary: bool = False
    expires_in_days: int = Field(default=30, ge=1, le=3650, strict=True)
    replace_id: str | None = None


class Grant(BaseModel):
    revision: int
    modules: dict[str, str] = Field(default_factory=dict)
    active: bool | None = None
    model_config = {"extra": "forbid"}


class ModuleRoleBody(BaseModel):
    role: str = Field(pattern=r"^(none|viewer|contributor|admin)$")


class BenchEvaluationBody(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=200)
    question_id: str = Field(min_length=1, max_length=200)
    model_id: str = Field(min_length=1, max_length=200)
    schema_version: str = Field(min_length=1, max_length=40)
    answer: str = ""
    reasoning: str = ""
    verdict: str = ""
    score: str | float | None = None
    basis: str = ""
    idempotency_key: str = Field(default="", max_length=200)


def db_session():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


Db = Annotated[Session, Depends(db_session)]


def bearer(value: str | None) -> str | None:
    if not value:
        return None
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token or len(token) < 24:
        return None
    return token.strip()


def authenticate_api_key(db: Session, authorization: str | None) -> tuple[User, ApiKey]:
    raw = bearer(authorization)
    if not raw or not raw.startswith("ak_"):
        raise HTTPException(status_code=401, detail="API Key required")
    key = db.scalar(select(ApiKey).where(ApiKey.secret_hash == hash_secret(raw)))
    if not key or key.revoked_at or is_expired(key.expires_at):
        raise HTTPException(status_code=401, detail="Invalid or expired API Key")
    user = db.get(User, key.user_id)
    if not user or not user.is_active or user.must_change_passphrase:
        raise HTTPException(status_code=403, detail="User is disabled")
    key.last_used_at = utcnow()
    db.commit()
    return user, key


def authenticate_session(db: Session, authorization: str | None) -> User:
    raw = bearer(authorization)
    if not raw or raw.startswith("ak_"):
        raise HTTPException(status_code=401, detail="Login session required")
    session = db.scalar(
        select(SessionRecord).where(SessionRecord.token_hash == hash_secret(raw))
    )
    if not session or is_expired(session.expires_at):
        raise HTTPException(status_code=401, detail="Invalid or expired session")
    user = db.get(User, session.user_id)
    if not user or not user.is_active or user.must_change_passphrase:
        raise HTTPException(status_code=403, detail="User is disabled")
    return user


def authenticate_user_or_api_key(db: Session, authorization: str | None) -> User:
    raw = bearer(authorization)
    if raw and raw.startswith("ak_"):
        return authenticate_api_key(db, authorization)[0]
    return authenticate_session(db, authorization)


def require_scope(key: ApiKey, module: str, operation: str):
    if module not in MODULES:
        raise HTTPException(status_code=404, detail="Unknown module")
    needed = f"{module}:{operation}"
    if needed not in key.scopes and f"{module}:admin" not in key.scopes:
        raise HTTPException(status_code=403, detail=f"Missing scope {needed}")


def assigned_role(db, user, module):
    binding = db.scalar(
        select(UserModuleRole).where(
            UserModuleRole.user_id == user.id, UserModuleRole.module == module
        )
    )
    return binding.role if binding else ("admin" if user.role == "admin" else "viewer")


def module_scopes(db: Session, user: User, module: str) -> set[str]:
    if not user or not user.is_active or user.must_change_passphrase:
        return set()
    return ROLE_SCOPES.get(assigned_role(db, user, module), set())


@app.get("/healthz")
def health():
    return {"status": "ok", "service": "atlas-app", "version": app.version}


@app.get("/", response_class=HTMLResponse)
def portal_home():
    return FileResponse(WEB_ROOT / "index.html")


@app.get("/api/v1/modules")
def module_index():
    return {
        "modules": [
            {"id": module, "path": f"#/{module}", "api": f"/api/v1/{module}"}
            for module in sorted(MODULES)
        ]
    }


@app.get("/api/v1/modules/{module}/summary")
def module_summary(module: str, db: Db, authorization: str | None = Header(None)):
    authorize_module_read(db, authorization, module)
    if module not in MODULES:
        raise HTTPException(status_code=404, detail="Unknown module")
    if module == "bench":
        return {
            "module": module,
            "datasets": db.execute(
                text("select count(*) from atlas_bench.live_datasets")
            ).scalar_one(),
            "questions": db.execute(
                text("select count(*) from atlas_bench.live_questions")
            ).scalar_one(),
            "answers": db.execute(
                text("select count(*) from atlas_bench.live_results")
            ).scalar_one(),
        }
    if module == "literature":
        return {
            "module": module,
            "papers": db.execute(
                text("select count(*) from atlas_literature.live_papers")
            ).scalar_one(),
        }
    if PolymerEngine is None:
        return {"module": module, "status": "database_not_configured"}
    with PolymerEngine.connect() as connection:
        return {
            "module": module,
            "datasets": connection.execute(
                text("select count(*) from live_datasets")
            ).scalar_one(),
            "files": connection.execute(
                text("select count(*) from live_files")
            ).scalar_one(),
            "versions": connection.execute(
                text("select count(*) from live_versions")
            ).scalar_one(),
        }


@app.get("/api/v1/catalog/bench")
@app.get("/api/v1/bench/datasets")
def bench_datasets(
    authorization: str | None = Header(default=None),
    db: Db = None,
    q: str = "",
    limit: int = 20,
    offset: int = 0,
):
    authorize_module_read(db, authorization, "bench")
    return BenchService(db).datasets(q, limit, offset)


@app.get("/api/v1/bench/datasets/{dataset_id}")
def bench_dataset(
    dataset_id: str, authorization: str | None = Header(default=None), db: Db = None
):
    authorize_module_read(db, authorization, "bench")
    row = BenchService(db).dataset(dataset_id)
    if not row:
        raise HTTPException(status_code=404, detail="评测集不存在")
    return row


@app.get("/api/v1/bench/datasets/{dataset_id}/questions")
def bench_questions(
    dataset_id: str,
    authorization: str | None = Header(default=None),
    db: Db = None,
    q: str = "",
    model: str = "",
    verdict: str = "",
    limit: int = 20,
    offset: int = 0,
):
    authorize_module_read(db, authorization, "bench")
    return BenchService(db).questions(dataset_id, q, model, verdict, limit, offset)


@app.get("/api/v1/bench/datasets/{dataset_id}/questions/{question_id}")
def bench_question(
    dataset_id: str,
    question_id: str,
    authorization: str | None = Header(default=None),
    db: Db = None,
):
    authorize_module_read(db, authorization, "bench")
    row = BenchService(db).question(dataset_id, question_id)
    if not row:
        raise HTTPException(status_code=404, detail="评测题目不存在")
    return row


@app.get("/api/v1/bench/datasets/{dataset_id}/evaluations")
def bench_evaluations(
    dataset_id: str,
    q: str = "",
    authorization: str | None = Header(default=None),
    db: Db = None,
    model: str = "",
    verdict: str = "",
    limit: int = 20,
    offset: int = 0,
):
    authorize_module_read(db, authorization, "bench")
    return BenchService(db).evaluations(dataset_id, model, verdict, limit, offset, q)


@app.get("/api/v1/bench/models")
def bench_models(
    q: str = "",
    limit: int = 20,
    offset: int = 0,
    authorization: str | None = Header(default=None),
    db: Db = None,
):
    authorize_module_read(db, authorization, "bench")
    return BenchService(db).models(q, limit, offset)


@app.post("/api/v1/bench/evaluations", status_code=201)
def submit_bench_evaluation(
    body: BenchEvaluationBody,
    request: Request,
    authorization: str | None = Header(default=None),
    db: Db = None,
):
    with transfer(
        sys.modules[__name__],
        db,
        request,
        "bench",
        "upload",
        "evaluation",
        body.dataset_id,
    ) as event:
        idem = request.headers.get("Idempotency-Key") or body.idempotency_key
        if (
            not idem.strip()
            or len(idem) > 200
            or not body.answer.strip()
            or not body.model_id.strip()
        ):
            raise HTTPException(422, "请填写模型、作答和幂等键")
        if body.schema_version not in {"1", "1.0", "v1"}:
            raise HTTPException(422, "不支持的 schema_version")
        body.idempotency_key = idem
        data = body.model_dump()
        payload = json.dumps(data, ensure_ascii=False, sort_keys=True)
        event.bytes = len(payload.encode())
        event.sha256 = hash_secret(payload)
        event.version = body.schema_version
        user_id = event.user_id
        stmt = select(BenchSubmission).where(
            BenchSubmission.user_id == user_id, BenchSubmission.idempotency_key == idem
        )
        record = db.scalar(stmt)
        repeat = True
        if not record:
            if not db.execute(
                text(
                    "select 1 from atlas_bench.live_questions where dataset_id=:d and question_id=:q"
                ),
                dict(d=body.dataset_id, q=body.question_id),
            ).first():
                raise HTTPException(404, "题目不存在")
            try:
                with db.begin_nested():
                    record = BenchSubmission(
                        user_id=user_id,
                        dataset_id=body.dataset_id,
                        question_id=body.question_id,
                        model_id=body.model_id,
                        payload=payload,
                        schema_version=body.schema_version,
                        idempotency_key=idem,
                        request_id=event.request_id,
                    )
                    db.add(record)
                    db.flush()
                repeat = False
            except IntegrityError:
                record = db.scalar(stmt)
                if not record:
                    raise
        if json.loads(record.payload) != data:
            raise HTTPException(409, "该幂等键已用于不同内容")
        event.external_id = record.id
        return dict(
            submission_id=record.id, idempotent=repeat, request_id=record.request_id
        )


def submission_row(r):
    return dict(
        submission_id=r.id,
        dataset_id=r.dataset_id,
        question_id=r.question_id,
        model_id=r.model_id,
        schema_version=r.schema_version,
        request_id=r.request_id,
        created_at=r.created_at,
    )


def paged(db, query, limit, offset, serialize):
    limit, offset = max(1, min(100, limit)), max(0, offset)
    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery()))
    return dict(
        items=[serialize(r) for r in db.scalars(query.limit(limit).offset(offset))],
        limit=limit,
        offset=offset,
        total=total,
    )


@app.get("/api/v1/bench/submissions")
def bench_submissions(
    db: Db,
    authorization: str | None = Header(None),
    q: str = "",
    limit: int = 20,
    offset: int = 0,
):
    user = authorize_module_read(db, authorization, "bench")
    b = BenchSubmission
    stmt = (
        select(b)
        .where(
            b.user_id == user.id,
            or_(
                *[
                    col.icontains(q, autoescape=True)
                    for col in [b.dataset_id, b.model_id, b.question_id, b.id]
                ]
            ),
        )
        .order_by(b.created_at.desc())
    )
    return paged(db, stmt, limit, offset, submission_row)


@app.get("/api/v1/bench/submissions/{sid}")
def submission(sid: str, db: Db, authorization: str | None = Header(None)):
    user = authorize_module_read(db, authorization, "bench")
    r = db.get(BenchSubmission, sid)
    if not r or r.user_id != user.id:
        raise HTTPException(404, "提交记录不存在")
    return dict(submission_row(r), payload=json.loads(r.payload))


def authorize_module_read(db: Session, authorization: str | None, module: str) -> User:
    raw = bearer(authorization)
    if raw and raw.startswith("ak_"):
        user, key = authenticate_api_key(db, authorization)
        require_scope(key, module, "read")
    else:
        user = authenticate_session(db, authorization)
    if "read" not in module_scopes(db, user, module):
        raise HTTPException(status_code=403, detail=f"No read access to {module}")
    return user


@app.get("/api/v1/auth/me")
def current_user(authorization: str | None = Header(default=None), db: Db = None):
    user = authenticate_session(db, authorization)
    roles = {module: assigned_role(db, user, module) for module in MODULES}
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role,
        "modules": roles,
    }


@app.post("/api/v1/auth/logout", status_code=204)
def logout(authorization: str | None = Header(default=None), db: Db = None):
    raw = bearer(authorization)
    if raw and not raw.startswith("ak_"):
        session = db.scalar(
            select(SessionRecord).where(SessionRecord.token_hash == hash_secret(raw))
        )
        if session:
            db.delete(session)
            db.commit()


@app.post("/api/v1/auth/register", status_code=201)
def register(body: RegisterBody, db: Db):
    body.email = body.email.lower().strip()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+", body.email):
        raise HTTPException(422, "邮箱格式不正确")
    if db.scalar(
        select(User).where(
            (User.username == body.username) | (User.email == body.email)
        )
    ):
        raise HTTPException(status_code=409, detail="Username or email already exists")
    # Serialize first-account bootstrap.
    if db.bind.dialect.name == "postgresql":
        db.execute(text("select pg_advisory_xact_lock(501123)"))
    initial_role = "admin" if db.scalar(select(User.id).limit(1)) is None else "member"
    user = User(
        username=body.username,
        email=body.email.lower(),
        passphrase_hash=hash_passphrase(body.passphrase),
        role=initial_role,
    )
    db.add(user)
    db.flush()
    for module in MODULES:
        db.add(
            UserModuleRole(
                user_id=user.id,
                module=module,
                role="admin" if initial_role == "admin" else "contributor",
            )
        )
    db.commit()
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "role": user.role,
    }


@app.post("/api/v1/auth/login")
def login(body: LoginBody, request: Request, db: Db):
    user = db.scalar(select(User).where(User.username == body.username))
    if not user:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not verify_passphrase(user.passphrase_hash, body.passphrase):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not user.is_active:
        raise HTTPException(403, "账户已停用")
    if user.must_change_passphrase:
        raise HTTPException(status_code=403, detail="Passphrase reset required")
    # An HTTP login session must never unlock key material on a TLS listener.
    raw = (
        "tls." if request.scope["scheme"] == "https" else ""
    ) + secrets.token_urlsafe(48)
    db.add(
        SessionRecord(
            user_id=user.id,
            token_hash=hash_secret(raw),
            expires_at=utcnow() + timedelta(hours=12),
        )
    )
    db.commit()
    return {
        "access_token": raw,
        "token_type": "bearer",
        "expires_in": 43200,
        "user": {"id": user.id, "username": user.username, "role": user.role},
    }


def personal_session(request, authorization, db, user):
    if request.scope["scheme"] == "https" and bearer(authorization).startswith("tls."):
        return
    origin = os.getenv("ATLAS_HTTP_ORIGIN", "")
    if (
        origin
        and request.scope["scheme"] == "http"
        and str(request.base_url).rstrip("/") == origin
        and request.headers.get("origin", origin) == origin
    ):
        return
    raise HTTPException(403, "当前入口未启用个人密钥管理")


@app.post("/api/v1/auth/api-keys", status_code=201)
def create_api_key(
    request: Request,
    body: ApiKeyBody,
    authorization: str | None = Header(default=None),
    db: Db = None,
):
    raw_user = authenticate_session(db, authorization)
    if not body.temporary:
        personal_session(request, authorization, db, raw_user)
    if not body.scopes:
        raise HTTPException(422, "请至少选择一项权限")
    for scope in body.scopes:
        module, _, action = scope.partition(":")
        if module not in MODULES or action not in module_scopes(db, raw_user, module):
            raise HTTPException(status_code=403, detail=f"Role cannot grant {scope}")
    raw = "ak_live_" + secrets.token_urlsafe(32)
    key = ApiKey(
        user_id=raw_user.id,
        id=uuid.uuid4().hex,
        purpose="temporary" if body.temporary else "personal",
        name=(body.name or "").strip() or ("Web" if body.temporary else "Personal"),
        prefix=raw[:16],
        secret_hash=hash_secret(raw),
        scopes_json=json.dumps(sorted(set(body.scopes))),
    )
    if body.temporary:
        if len(body.scopes) != 1 or body.scopes[0].split(":")[-1] not in (
            "upload",
            "download",
        ):
            raise HTTPException(403, "临时密钥仅限单一传输权限")
        key.expires_at = utcnow() + timedelta(minutes=10)
    elif body.expires_in_days:
        key.expires_at = utcnow() + timedelta(days=body.expires_in_days)
    if not body.temporary:
        keyring.seal(key, raw)
    db.add(key)
    db.flush()
    if body.replace_id:
        old = db.get(ApiKey, body.replace_id, with_for_update=True)
        if (
            body.temporary
            or not old
            or old.user_id != raw_user.id
            or old.purpose != "personal"
            or old.revoked_at
            or is_expired(old.expires_at)
        ):
            raise HTTPException(409, "原密钥不可换发")
        if keyring.open_key(key) != raw:
            raise HTTPException(503, "新密钥校验失败")
        old.revoked_at = utcnow()
        db.add(KeyEvent(user_id=raw_user.id, key_id=old.id, operation="revoke"))
    db.add(KeyEvent(user_id=raw_user.id, key_id=key.id, operation="create"))
    db.commit()
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "scopes": sorted(key.scopes),
        "expires_at": key.expires_at,
        "api_key": raw,
    }


@app.get("/api/v1/auth/api-keys")
def list_api_keys(authorization: str | None = Header(default=None), db: Db = None):
    user = authenticate_session(db, authorization)
    keys = db.scalars(
        select(ApiKey)
        .where(ApiKey.user_id == user.id, ApiKey.purpose == "personal")
        .order_by(ApiKey.created_at.desc())
    ).all()
    return [
        {
            "id": k.id,
            "recoverable": bool(k.ciphertext and k.key_version),
            "expired": is_expired(k.expires_at),
            "scopes": sorted(k.scopes),
            "created_at": k.created_at,
            "expires_at": k.expires_at,
            "revoked_at": k.revoked_at,
            "last_used_at": k.last_used_at,
        }
        for k in keys
    ]


@app.post("/api/v1/auth/api-keys/{key_id}/reveal")
def reveal_key(
    key_id: str,
    request: Request,
    authorization: str | None = Header(default=None),
    db: Db = None,
):
    user = authenticate_session(db, authorization)
    personal_session(request, authorization, db, user)
    key = db.scalar(
        select(ApiKey)
        .where(
            ApiKey.id == key_id, ApiKey.user_id == user.id, ApiKey.purpose == "personal"
        )
        .with_for_update()
    )
    if not key:
        raise HTTPException(404, "无此个人密钥")
    if key.revoked_at or is_expired(key.expires_at):
        raise HTTPException(410, "密钥已失效")
    raw = keyring.open_key(key)
    if not secrets.compare_digest(hash_secret(raw), key.secret_hash):
        raise HTTPException(503, "密钥完整性校验失败")
    db.add(KeyEvent(user_id=user.id, key_id=key.id, operation="reveal"))
    db.commit()
    return {"api_key": raw}


@app.post("/api/v1/auth/api-keys/{key_id}/revoke", status_code=204)
@app.delete("/api/v1/auth/api-keys/{key_id}", status_code=204)
def revoke_api_key(
    key_id: str, authorization: str | None = Header(default=None), db: Db = None
):
    user = authenticate_session(db, authorization)
    key = db.get(ApiKey, key_id, with_for_update=True)
    if not key or key.user_id != user.id:
        raise HTTPException(status_code=404, detail="API Key not found")
    if key.revoked_at:
        return
    key.revoked_at = utcnow()
    db.add(KeyEvent(user_id=user.id, key_id=key.id, operation="revoke"))
    db.commit()


def managed(db, actor):
    return sorted(m for m in MODULES if "admin" in module_scopes(db, actor, m))


def update_grant(db, actor, uid, body):
    allowed = managed(db, actor)
    if (
        not allowed
        or not set(body.modules) <= set(allowed)
        or (body.active is not None and actor.role != "admin")
    ):
        raise HTTPException(403, "无权更改该范围")
    u = db.scalar(select(User).where(User.id == uid).with_for_update())
    if not u or u.id == actor.id or u.role == "admin":
        raise HTTPException(403, "不能更改本人或平台管理员")
    roles = {
        r.module: r for r in db.scalars(select(UserModuleRole).filter_by(user_id=uid))
    }

    def snapshot():
        return dict(
            active=u.is_active,
            revision=u.revision,
            modules={m: roles[m].role if m in roles else "viewer" for m in allowed},
        )

    before = snapshot()
    if body.revision != u.revision:
        raise HTTPException(409, "已被修改，请刷新。当前 " + json.dumps(before))
    for m, role in body.modules.items():
        if role not in ("none", "viewer", "contributor", "admin"):
            raise HTTPException(422, "未知权限")
        if m not in roles:
            roles[m] = UserModuleRole(user_id=uid, module=m)
            db.add(roles[m])
        roles[m].role = role
    if body.active is not None:
        u.is_active = body.active
    if before != snapshot():
        u.revision += 1
        db.add(
            AccessChange(
                actor_id=actor.id,
                user_id=uid,
                operation="grants",
                previous=json.dumps(before),
                updated=json.dumps(snapshot()),
            )
        )
    return snapshot()


@app.patch("/api/v1/admin/users/{uid}")
def grant(uid: str, body: Grant, db: Db, authorization: str | None = Header(None)):
    result = update_grant(db, authenticate_session(db, authorization), uid, body)
    db.commit()
    return result


@app.put("/api/v1/admin/users/{uid}/modules/{module}")
def set_module_role(
    uid: str,
    module: str,
    body: ModuleRoleBody,
    db: Db,
    authorization: str | None = Header(None),
):
    actor = authenticate_user_or_api_key(db, authorization)
    if bearer(authorization).startswith("ak_"):
        require_scope(authenticate_api_key(db, authorization)[1], module, "admin")
    u = db.get(User, uid, with_for_update=True)
    if not u:
        raise HTTPException(404, "用户不存在")
    result = update_grant(
        db, actor, uid, Grant(modules={module: body.role}, revision=u.revision)
    )
    db.commit()
    return dict(result, role=body.role, module=module, user_id=uid, changed_by=actor.id)


@app.get("/api/v1/admin/users")
def users(
    db: Db,
    authorization: str | None = Header(None),
    q: str = "",
    limit: int = 20,
    offset: int = 0,
    active: bool | None = None,
    role: str = "",
    module: str = "",
    targets: bool = False,
):
    actor = authenticate_session(db, authorization)
    allowed = managed(db, actor)
    if not allowed:
        raise HTTPException(403, "需要管理员权限")
    query = (
        select(User)
        .where(
            or_(
                User.username.icontains(q, autoescape=True),
                User.email.icontains(q, autoescape=True),
            )
        )
        .order_by(User.username)
    )
    if active is not None:
        query = query.where(User.is_active == active)
    if role:
        query = query.where(
            User.id.in_(
                select(UserModuleRole.user_id).where(
                    UserModuleRole.role == role,
                    UserModuleRole.module.in_(
                        [m for m in allowed if not module or module == m]
                    ),
                )
            )
        )
    if targets:
        return [
            dict(id=u.id, revision=u.revision)
            for u in db.scalars(query)
            if u.id != actor.id and u.role != "admin"
        ]
    result = paged(
        db,
        query,
        limit,
        offset,
        lambda u: dict(
            id=u.id,
            username=u.username,
            email=u.email,
            active=u.is_active,
            revision=u.revision,
            editable=u.id != actor.id and u.role != "admin",
            modules={m: "admin" if u.role == "admin" else "viewer" for m in allowed},
        ),
    )
    rows = {x["id"]: x for x in result["items"]}
    for r in db.scalars(
        select(UserModuleRole).where(
            UserModuleRole.user_id.in_(list(rows)), UserModuleRole.module.in_(allowed)
        )
    ):
        rows[r.user_id]["modules"][r.module] = r.role
    return result


@app.get("/api/v1/polymer/uploads")
@app.get("/api/v1/transfers")
def transfers(
    request: Request,
    db: Db,
    authorization: str | None = Header(None),
    q: str = "",
    limit: int = 20,
    offset: int = 0,
    all_users: bool = False,
):
    e = TransferEvent
    query = select(e).order_by(e.started_at.desc(), e.id)
    if (bearer(authorization) or "").startswith("ak_"):
        u, key = authenticate_api_key(db, authorization)
        authorized_modules = [
            m
            for m in MODULES
            if any(f"{m}:{action}" in key.scopes for action in module_scopes(db, u, m))
        ]
        query = query.where(e.module.in_(authorized_modules))
    else:
        u = authenticate_session(db, authorization)
    if not all_users:
        query = query.where(
            e.module.in_([m for m in MODULES if module_scopes(db, u, m)])
        )
    uploads = request.url.path.endswith("/uploads")
    if uploads:
        authorize_module_read(db, authorization, "polymer")
        query = query.where(e.module == "polymer", e.operation == "upload")
    if all_users:
        if (
            u.role != "admin"
            or (bearer(authorization) or "").startswith("ak_")
            or uploads
        ):
            raise HTTPException(403, "需要平台管理员会话")
    else:
        query = query.where(e.user_id == u.id)
    if q:
        query = query.where(
            or_(
                *[
                    col.icontains(q, autoescape=True)
                    for col in [
                        e.module,
                        e.resource_id,
                        e.external_id,
                        e.request_id,
                        e.status,
                        e.operation,
                    ]
                ]
            )
        )

    def serialize(r):
        obj = db.get(StoredFile, r.file_id) if r.file_id else None
        key = db.get(ApiKey, r.api_key_id) if r.api_key_id else None
        return dict(
            id=r.id,
            user_id=r.user_id,
            api_key_id=r.api_key_id,
            chunk_file=r.chunk_file,
            chunk_offset=r.chunk_offset,
            key_prefix=key.id[:10] if key else None,
            task_id=r.external_id
            if r.resource_type.startswith("job-")
            or r.resource_type in ("archive", "chunk")
            else None,
            operation=r.operation,
            module=r.module,
            resource_type=r.resource_type,
            resource_id=r.resource_id,
            version=r.version,
            paper_id=r.resource_id if r.module == "literature" else None,
            file_id=r.file_id or r.external_id,
            name=obj.original_name if obj else None,
            status=r.status,
            bytes=r.bytes,
            sha256=r.sha256,
            request_id=r.request_id,
            started_at=r.started_at,
            completed_at=r.completed_at,
            error=r.error,
        )

    if not uploads and not request.query_params:
        return [serialize(r) for r in db.scalars(query.limit(500))]
    return paged(db, query, limit, offset, serialize)


from apps.api.modules import feedback

app.include_router(feedback.router(sys.modules[__name__]))
app.include_router(router(sys.modules[__name__]))

# Declare bearer authorization without letting documentation dependencies
# intercept denials before the audited endpoints execute.
_original_openapi = app.openapi


def documented_api():
    schema = _original_openapi()
    schema.setdefault("components", {}).setdefault("securitySchemes", {})[
        "AtlasKey"
    ] = {
        "type": "http",
        "scheme": "bearer",
        "description": "使用对应模块的 API Key，传输时不接受登录会话。",
    }
    for path, methods in schema["paths"].items():
        for method, op in methods.items():
            if method not in ("get", "post", "patch"):
                continue
            if (
                path.startswith(
                    (
                        "/api/v1/uploads",
                        "/api/v1/exports",
                        "/api/v1/downloads",
                        "/api/v1/files/",
                        "/api/v1/data/",
                    )
                )
                or "/download" in path
                or "/figures/" in path
                or path.endswith("/preview")
                or (
                    method == "post"
                    and path.startswith(
                        ("/api/v1/bench/evaluations", "/api/v1/polymer/")
                    )
                )
            ):
                op["security"] = [{"AtlasKey": []}]
                if (
                    path.endswith(("/uploads", "/exports"))
                    and method == "post"
                    and "/polymer/" not in path
                ):
                    op["parameters"] = [
                        {
                            "in": "header",
                            "name": "Idempotency-Key",
                            "required": False,
                            "schema": {"type": "string", "maxLength": 200},
                        }
                    ]
                if method == "get" and (
                    "/download" in path or "/files/" in path or "/figures/" in path
                ):
                    op["responses"]["200"] = {
                        "description": "文件内容，X-Atlas-SHA256 为原始文件摘要",
                        "content": {
                            "application/octet-stream": {
                                "schema": {"type": "string", "format": "binary"}
                            }
                        },
                    }
    return schema


app.openapi = documented_api
