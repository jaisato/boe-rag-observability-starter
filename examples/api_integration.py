"""Adaptation example for src/boe_rag/api/.

Override ``get_rag_service`` via ``app.dependency_overrides[get_rag_service]``
with the project's real service instance. The important part is the placement
of spans and metric calls.
"""

from __future__ import annotations

from typing import Annotated, Any, Protocol

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from boe_rag.observability import configure_telemetry
from boe_rag.rag_telemetry import (
    llm_span,
    observe_query,
    record_answer,
    record_llm_usage,
    record_retrieval,
    stage_span,
)


class QueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=8_000)
    top_k: int = Field(default=8, ge=1, le=50)


class RetrievalResult(Protocol):
    score: float


class GenerationResult(Protocol):
    answer: str
    input_tokens: int | None
    output_tokens: int | None


class RAGService(Protocol):
    vector_backend: str
    reranker_enabled: bool
    llm_provider: str
    llm_model: str
    low_score_threshold: float

    async def retrieve(self, query: str, top_k: int) -> list[RetrievalResult]: ...
    async def rerank(self, query: str, hits: list[RetrievalResult]) -> list[RetrievalResult]: ...
    async def generate(self, query: str, hits: list[RetrievalResult]) -> GenerationResult: ...


def get_rag_service() -> RAGService:
    raise HTTPException(status_code=503, detail="RAGService dependency not configured")


app = FastAPI(title="BOE Legal RAG")
configure_telemetry(app)
router = APIRouter()


@router.post("/query")
async def query_boe(
    payload: QueryRequest,
    rag_service: Annotated[RAGService, Depends(get_rag_service)],
) -> dict[str, Any]:
    with observe_query(
        top_k=payload.top_k,
        vector_backend=rag_service.vector_backend,
        reranker_enabled=rag_service.reranker_enabled,
    ) as query_span:
        with stage_span(
            "retrieve",
            **{
                "vector.backend": rag_service.vector_backend,
                "rag.retrieval.top_k": payload.top_k,
                "db.system.name": "postgresql"
                if rag_service.vector_backend == "pgvector"
                else rag_service.vector_backend,
            },
        ) as retrieval_span:
            hits = await rag_service.retrieve(payload.query, payload.top_k)
            low_score = record_retrieval(
                retrieval_span,
                result_count=len(hits),
                top_score=hits[0].score if hits else None,
                low_score_threshold=rag_service.low_score_threshold,
                vector_backend=rag_service.vector_backend,
            )
            # Put the decision on the query span so the tail sampler can see it
            # even when retrieval is a child span.
            query_span.set_attribute("rag.retrieval.low_score", low_score)

        if rag_service.reranker_enabled:
            with stage_span("rerank", **{"rag.reranker.enabled": True}):
                hits = await rag_service.rerank(payload.query, hits)

        with llm_span(
            provider=rag_service.llm_provider,
            model=rag_service.llm_model,
        ):
            generated = await rag_service.generate(payload.query, hits)
            record_llm_usage(
                provider=rag_service.llm_provider,
                model=rag_service.llm_model,
                input_tokens=generated.input_tokens,
                output_tokens=generated.output_tokens,
            )

        record_answer(
            query_span,
            answer=generated.answer,
            vector_backend=rag_service.vector_backend,
            reranker_enabled=rag_service.reranker_enabled,
        )

        # Do not add payload.query, generated.answer, hit text, IDs or prompts
        # to spans, metrics or logs.
        return {
            "answer": generated.answer,
            "sources": hits,
        }


app.include_router(router)
