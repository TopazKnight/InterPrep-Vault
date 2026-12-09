"""Google Gemini embeddings and STAR-method interview answer generation."""

from __future__ import annotations

import asyncio
import logging
import os

from google import genai
from google.genai import types

from app.db import EMBEDDING_DIM

logger = logging.getLogger("interprep_vault.ai")
GEMINI_TIMEOUT_SECONDS = 30.0

_client: genai.Client | None = None
_client_api_key: str | None = None

SYSTEM_PROMPT = """You are an interview preparation coach helping a candidate craft an authentic, structured STAR-method response.
Rules:
1. Ground every specific project, system, decision, and metric strictly in the retrieved candidate notes provided below.
2. Never invent metrics, employers, or outcomes not present in the notes.
3. Structure the answer clearly with **Situation**, **Task**, **Action**, and **Result** headings.
4. Reference the relevant note title(s) briefly so the candidate knows which story they are drawing from.
5. If the retrieved notes do not adequately cover the question, state the gap honestly and suggest what experience note the candidate should add."""


class AIServiceError(RuntimeError):
    """Raised when embedding or LLM generation fails or is unconfigured."""


def _get_embedding_model() -> str:
    return os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001").strip() or "gemini-embedding-001"


def _get_chat_model() -> str:
    return os.getenv("GEMINI_CHAT_MODEL", "gemini-3.5-flash-lite").strip() or "gemini-3.5-flash-lite"


def _get_client() -> genai.Client:
    global _client, _client_api_key
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise AIServiceError("GEMINI_API_KEY is not configured on the server")
    if _client is None or _client_api_key != api_key:
        _client = genai.Client(api_key=api_key)
        _client_api_key = api_key
    return _client


def build_note_embedding_input(title: str, category: str, content: str) -> str:
    """Format note fields consistently for semantic indexing."""
    return f"Category: {category}\nTitle: {title}\n\n{content}"


async def embed_text(text: str, *, task_type: str = "RETRIEVAL_DOCUMENT") -> list[float]:
    """Generate a 768-dimensional embedding vector with Gemini."""
    client = _get_client()
    try:
        response = await asyncio.wait_for(
            client.aio.models.embed_content(
                model=_get_embedding_model(),
                contents=text,
                config=types.EmbedContentConfig(
                    task_type=task_type,
                    output_dimensionality=EMBEDDING_DIM,
                ),
            ),
            timeout=GEMINI_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.exception("Gemini embedding request failed")
        raise AIServiceError("Failed to generate text embedding") from exc

    embeddings = getattr(response, "embeddings", None) or []
    if not embeddings or not getattr(embeddings[0], "values", None):
        raise AIServiceError("Embedding response did not contain vector values")

    values = [float(v) for v in embeddings[0].values]
    if len(values) != EMBEDDING_DIM:
        raise AIServiceError(
            f"Unexpected embedding dimension {len(values)}; expected {EMBEDDING_DIM}"
        )
    return values


async def generate_star_answer(query: str, matched_notes: list[dict]) -> str:
    """Synthesize a tailored STAR-method answer grounded in the user's matched notes."""
    if not matched_notes:
        return (
            "No matching prep notes were found in your vault for this prompt.\n\n"
            "Add at least one note describing a relevant project, challenge, or leadership story, "
            "then generate again so the response can be grounded in your own experience.\n\n"
            "**Situation**\nDescribe the context, team, and constraints.\n\n"
            "**Task**\nClarify your specific responsibility or goal.\n\n"
            "**Action**\nDetail the technical or leadership steps you personally drove.\n\n"
            "**Result**\nShare measurable impact, lessons learned, or follow-up improvements."
        )

    context_blocks: list[str] = []
    for idx, note in enumerate(matched_notes, start=1):
        similarity = note.get("similarity")
        sim_str = f"{float(similarity):.3f}" if similarity is not None else "n/a"
        context_blocks.append(
            f"[Note {idx}] Title: {note['title']} | Category: {note['category']} | Similarity: {sim_str}\n"
            f"{note['content']}"
        )

    prompt = (
        f"Interview question or job description:\n{query}\n\n"
        "Candidate's retrieved vault notes:\n"
        + "\n\n---\n\n".join(context_blocks)
        + "\n\nWrite a concise, interview-ready STAR-method answer grounded in the notes above."
    )

    client = _get_client()
    try:
        response = await asyncio.wait_for(
            client.aio.models.generate_content(
                model=_get_chat_model(),
                contents=prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=0.4,
                ),
            ),
            timeout=GEMINI_TIMEOUT_SECONDS,
        )
    except Exception as exc:
        logger.exception("Gemini STAR generation request failed")
        raise AIServiceError("Failed to generate STAR interview answer") from exc

    text = (getattr(response, "text", None) or "").strip()
    if not text:
        raise AIServiceError("Gemini returned an empty response")
    return text
