"""FastAPI application for InterPrep Vault."""

from __future__ import annotations

import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from prometheus_fastapi_instrumentator import Instrumentator
from psycopg import errors as pg_errors
from pydantic import BaseModel, Field, field_validator

from app.ai import (
    AIServiceError,
    build_note_embedding_input,
    embed_text,
    generate_star_answer,
)
from app.auth import (
    clear_auth_cookie,
    create_access_token,
    get_current_user,
    get_jwt_secret,
    hash_password,
    set_auth_cookie,
    validate_password_bytes,
    verify_password,
)
from app.db import (
    check_db_health,
    close_db_pool,
    db_cursor,
    format_vector,
    init_db_pool,
    rls_cursor,
)

load_dotenv()

logger = logging.getLogger("interprep_vault")
STATIC_DIR = Path(__file__).resolve().parent / "static"
EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Validate core secrets and manage the Neon connection pool."""
    get_jwt_secret()
    if not os.getenv("GEMINI_API_KEY", "").strip():
        logger.warning("GEMINI_API_KEY is not set; note embedding and STAR generation will return 503")
    await init_db_pool()
    try:
        yield
    finally:
        await close_db_pool()


app = FastAPI(
    title="InterPrep Vault",
    version="1.0.0",
    lifespan=lifespan,
)

Instrumentator(
    should_group_status_codes=False,
    excluded_handlers=["/metrics"],
).instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)


class AuthPayload(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if not EMAIL_REGEX.match(cleaned):
            raise ValueError("Enter a valid email address")
        return cleaned

    @field_validator("password")
    @classmethod
    def check_password_bytes(cls, value: str) -> str:
        validate_password_bytes(value)
        return value


class UserOut(BaseModel):
    id: UUID
    email: str
    created_at: datetime


class AuthResponse(BaseModel):
    user: UserOut
    access_token: str
    token_type: str = "bearer"


class NotePayload(BaseModel):
    title: str = Field(..., min_length=1, max_length=200)
    category: str = Field(..., min_length=1, max_length=80)
    content: str = Field(..., min_length=1, max_length=10000)

    @field_validator("title", "category", "content")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned


class NoteOut(BaseModel):
    id: UUID
    user_id: UUID
    title: str
    category: str
    content: str
    created_at: datetime
    updated_at: datetime


class PrepAnswerRequest(BaseModel):
    query: str = Field(..., min_length=3, max_length=4000)
    top_k: int = Field(default=3, ge=1, le=10)

    @field_validator("query")
    @classmethod
    def strip_query(cls, value: str) -> str:
        cleaned = value.strip()
        if len(cleaned) < 3:
            raise ValueError("Query must be at least 3 characters")
        return cleaned


class MatchedNoteOut(BaseModel):
    id: UUID
    title: str
    category: str
    content: str
    created_at: datetime
    similarity: float


class PrepAnswerResponse(BaseModel):
    query: str
    answer: str
    sources: list[MatchedNoteOut]


def _raise_ai_http_error(exc: AIServiceError) -> None:
    message = str(exc)
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if "not configured" in message
        else status.HTTP_502_BAD_GATEWAY
    )
    raise HTTPException(status_code=code, detail=message) from exc


@app.get("/", include_in_schema=False)
async def serve_spa() -> FileResponse:
    """Serve the single-page frontend from the same origin."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/health")
async def health() -> dict[str, str]:
    """Readiness probe verifying database connectivity."""
    try:
        ok = await check_db_health()
    except Exception as exc:
        logger.warning("Health check DB error: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database unavailable",
        ) from exc
    if not ok:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database check failed",
        )
    return {"status": "ok"}


@app.post("/auth/register", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
async def register(payload: AuthPayload, response: Response) -> AuthResponse:
    """Create a new user account and issue a session token."""
    password_hash = await asyncio.to_thread(hash_password, payload.password)
    try:
        async with db_cursor() as cur:
            await cur.execute(
                """
                INSERT INTO users (email, password_hash)
                VALUES (%s, %s)
                RETURNING id, email, created_at;
                """,
                (payload.email, password_hash),
            )
            user = await cur.fetchone()
    except pg_errors.UniqueViolation as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An account with that email already exists",
        ) from exc

    token = create_access_token(user["id"], user["email"])
    set_auth_cookie(response, token)
    return AuthResponse(user=UserOut(**user), access_token=token)


@app.post("/auth/login", response_model=AuthResponse)
async def login(payload: AuthPayload, response: Response) -> AuthResponse:
    """Authenticate an existing user and issue a session token."""
    async with db_cursor() as cur:
        await cur.execute(
            "SELECT id, email, password_hash, created_at FROM users WHERE email = %s;",
            (payload.email,),
        )
        user = await cur.fetchone()

    password_ok = bool(user) and await asyncio.to_thread(
        verify_password, payload.password, user["password_hash"]
    )
    if not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    token = create_access_token(user["id"], user["email"])
    set_auth_cookie(response, token)
    return AuthResponse(
        user=UserOut(id=user["id"], email=user["email"], created_at=user["created_at"]),
        access_token=token,
    )


@app.post("/auth/logout")
async def logout(response: Response) -> dict[str, str]:
    """Clear the HTTP-only authentication cookie."""
    clear_auth_cookie(response)
    return {"detail": "Logged out"}


@app.get("/auth/me", response_model=UserOut)
async def auth_me(current_user: dict = Depends(get_current_user)) -> UserOut:
    """Return the currently authenticated user."""
    async with db_cursor() as cur:
        await cur.execute(
            "SELECT id, email, created_at FROM users WHERE id = %s;",
            (str(current_user["id"]),),
        )
        user = await cur.fetchone()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return UserOut(**user)


@app.get("/notes", response_model=list[NoteOut])
async def list_notes(
    category: str | None = Query(default=None, max_length=80),
    current_user: dict = Depends(get_current_user),
) -> list[NoteOut]:
    """List the current user's prep notes under PostgreSQL RLS."""
    async with rls_cursor(current_user["id"]) as cur:
        if category and category.strip():
            await cur.execute(
                """
                SELECT id, user_id, title, category, content, created_at, updated_at
                FROM prep_notes
                WHERE category = %s
                ORDER BY created_at DESC;
                """,
                (category.strip(),),
            )
        else:
            await cur.execute(
                """
                SELECT id, user_id, title, category, content, created_at, updated_at
                FROM prep_notes
                ORDER BY created_at DESC;
                """
            )
        rows = await cur.fetchall()
    return [NoteOut(**row) for row in rows]


@app.get("/notes/{note_id}", response_model=NoteOut)
async def get_note(
    note_id: UUID,
    current_user: dict = Depends(get_current_user),
) -> NoteOut:
    """Fetch a single prep note by ID under PostgreSQL RLS."""
    async with rls_cursor(current_user["id"]) as cur:
        await cur.execute(
            """
            SELECT id, user_id, title, category, content, created_at, updated_at
            FROM prep_notes
            WHERE id = %s;
            """,
            (str(note_id),),
        )
        row = await cur.fetchone()
    if not row:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    return NoteOut(**row)


@app.post("/notes", response_model=NoteOut, status_code=status.HTTP_201_CREATED)
async def create_note(
    payload: NotePayload,
    current_user: dict = Depends(get_current_user),
) -> NoteOut:
    """Embed a new prep note and store it under PostgreSQL RLS."""
    embed_input = build_note_embedding_input(payload.title, payload.category, payload.content)
    try:
        vector = await embed_text(embed_input, task_type="RETRIEVAL_DOCUMENT")
    except AIServiceError as exc:
        _raise_ai_http_error(exc)

    vector_literal = format_vector(vector)
    try:
        async with rls_cursor(current_user["id"]) as cur:
            await cur.execute(
                """
                INSERT INTO prep_notes (user_id, title, category, content, embedding)
                VALUES (%s, %s, %s, %s, %s::vector)
                RETURNING id, user_id, title, category, content, created_at, updated_at;
                """,
                (
                    str(current_user["id"]),
                    payload.title,
                    payload.category,
                    payload.content,
                    vector_literal,
                ),
            )
            row = await cur.fetchone()
    except pg_errors.ForeignKeyViolation as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    return NoteOut(**row)


@app.put("/notes/{note_id}", response_model=NoteOut)
async def update_note(
    note_id: UUID,
    payload: NotePayload,
    current_user: dict = Depends(get_current_user),
) -> NoteOut:
    """Update a prep note and refresh its vector embedding under PostgreSQL RLS."""
    async with rls_cursor(current_user["id"]) as cur:
        await cur.execute("SELECT id FROM prep_notes WHERE id = %s;", (str(note_id),))
        existing = await cur.fetchone()
    if not existing:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")

    embed_input = build_note_embedding_input(payload.title, payload.category, payload.content)
    try:
        vector = await embed_text(embed_input, task_type="RETRIEVAL_DOCUMENT")
    except AIServiceError as exc:
        _raise_ai_http_error(exc)

    vector_literal = format_vector(vector)
    async with rls_cursor(current_user["id"]) as cur:
        await cur.execute(
            """
            UPDATE prep_notes
            SET title = %s,
                category = %s,
                content = %s,
                embedding = %s::vector,
                updated_at = now()
            WHERE id = %s
            RETURNING id, user_id, title, category, content, created_at, updated_at;
            """,
            (
                payload.title,
                payload.category,
                payload.content,
                vector_literal,
                str(note_id),
            ),
        )
        updated = await cur.fetchone()
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    return NoteOut(**updated)


@app.delete("/notes/{note_id}")
async def delete_note(
    note_id: UUID,
    current_user: dict = Depends(get_current_user),
) -> dict[str, str]:
    """Delete a prep note under PostgreSQL RLS."""
    async with rls_cursor(current_user["id"]) as cur:
        await cur.execute(
            "DELETE FROM prep_notes WHERE id = %s RETURNING id;",
            (str(note_id),),
        )
        deleted = await cur.fetchone()
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Note not found")
    return {"detail": "Deleted", "id": str(deleted["id"])}


@app.post("/prep-answer", response_model=PrepAnswerResponse)
async def prep_answer(
    payload: PrepAnswerRequest,
    current_user: dict = Depends(get_current_user),
) -> PrepAnswerResponse:
    """Embed an interview prompt, search the user's vault via pgvector, and draft a STAR answer."""
    try:
        query_vector = await embed_text(payload.query, task_type="RETRIEVAL_QUERY")
    except AIServiceError as exc:
        _raise_ai_http_error(exc)

    vector_literal = format_vector(query_vector)
    async with rls_cursor(current_user["id"]) as cur:
        await cur.execute("SET LOCAL hnsw.iterative_scan = 'relaxed_order';")
        await cur.execute(
            """
            SELECT id, title, category, content, created_at,
                   1 - (embedding <=> %s::vector) AS similarity
            FROM prep_notes
            WHERE embedding IS NOT NULL
            ORDER BY embedding <=> %s::vector
            LIMIT %s;
            """,
            (vector_literal, vector_literal, payload.top_k),
        )
        matched_rows = await cur.fetchall()

    try:
        answer = await generate_star_answer(payload.query, matched_rows)
    except AIServiceError as exc:
        _raise_ai_http_error(exc)

    sources = [MatchedNoteOut(**row) for row in matched_rows]
    return PrepAnswerResponse(query=payload.query, answer=answer, sources=sources)
