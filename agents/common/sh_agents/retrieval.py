"""RAG retrieval over Azure AI Search (docs/05 §5).

    AzureSearchRetriever(settings).search(agent, query, doc_types, k=5, audience=None) -> [(content, Citation)]
    get_retriever(settings) -> AzureSearchRetriever | None   (None when SEARCH_ENDPOINT is empty)
    build_filter(doc_types, audience) -> str                  OData filter used for every query
"""

from __future__ import annotations

import logging
import time
from typing import Any

from sh_agents.config import AgentSettings
from sh_agents.models import Citation
from sh_common.errors import DependencyUnavailable
from sh_common.telemetry import M, tracer

log = logging.getLogger(__name__)
SEARCH_SCOPE = "https://search.azure.com/.default"
COGNITIVE_SCOPE = "https://cognitiveservices.azure.com/.default"
DOC_TYPES = {"faq", "policy", "triage_protocol", "drug_reference", "lab_reference", "tariff_rules", "claim_rules"}


def _quote(v: str) -> str:
    return "'" + v.replace("'", "''") + "'"


def build_filter(doc_types: list[str], audience: str | None = None) -> str | None:
    parts: list[str] = []
    types = [d for d in doc_types if d in DOC_TYPES]
    if types:
        parts.append(f"search.in(doc_type, '{','.join(types)}', ',')")
    if audience:
        parts.append(f"audience eq {_quote(audience)}")
    return " and ".join(parts) or None


class AzureSearchRetriever:
    """Hybrid (BM25 + vector) retriever. ``search_client`` / ``embedder`` injectable for tests."""

    def __init__(self, settings: AgentSettings, search_client: Any | None = None,
                 embedder: Any | None = None) -> None:
        self.settings = settings
        self.index = settings.search_index
        self._client = search_client
        self._embedder = embedder

    def _search_client(self) -> Any:
        if self._client is None:
            from azure.identity.aio import DefaultAzureCredential
            from azure.search.documents.aio import SearchClient

            self._client = SearchClient(self.settings.search_endpoint, self.index, DefaultAzureCredential())
        return self._client

    def _embeddings(self) -> Any | None:
        if self._embedder is None and self.settings.embed_deployment and self.settings.aoai_endpoint:
            from azure.identity import DefaultAzureCredential, get_bearer_token_provider
            from langchain_openai import AzureOpenAIEmbeddings

            self._embedder = AzureOpenAIEmbeddings(
                azure_endpoint=self.settings.aoai_endpoint, azure_deployment=self.settings.embed_deployment,
                api_version=self.settings.aoai_api_version,
                azure_ad_token_provider=get_bearer_token_provider(DefaultAzureCredential(), COGNITIVE_SCOPE))
        return self._embedder

    async def _vector_queries(self, query: str, k: int) -> list[Any] | None:
        emb = self._embeddings()
        if emb is None:
            return None
        try:
            vec = await emb.aembed_query(query)
        except Exception:  # degrade to keyword search, never fail the answer on embeddings
            log.warning("rag.embedding_failed", extra={"index": self.index})
            return None
        from azure.search.documents.models import VectorizedQuery

        return [VectorizedQuery(vector=vec, k_nearest_neighbors=k, fields="content_vector")]

    async def search(self, agent: str, query: str, doc_types: list[str], k: int = 5,
                     audience: str | None = None) -> list[tuple[str, Citation]]:
        start = time.perf_counter()
        with tracer.start_as_current_span("rag.retrieve") as span:
            span.set_attribute("index", self.index)
            span.set_attribute("k", k)
            span.set_attribute("agent", agent)
            out: list[tuple[str, Citation]] = []
            try:
                client = self._search_client()
                kwargs: dict[str, Any] = {"search_text": query, "top": k,
                                          "filter": build_filter(doc_types, audience),
                                          "select": ["id", "content", "title", "source_uri", "section",
                                                     "doc_type"]}
                vq = await self._vector_queries(query, k)
                if vq:
                    kwargs["vector_queries"] = vq
                results = await client.search(**kwargs)
                async for doc in results:
                    out.append((doc.get("content", ""),
                                Citation(title=doc.get("title", ""), source_uri=doc.get("source_uri", ""),
                                         section=doc.get("section", ""), doc_id=doc.get("id", ""))))
                    if len(out) >= k:
                        break
            except Exception as e:
                span.set_attribute("error.code", "DEP_UNAVAILABLE")
                log.warning("rag.retrieve_failed", extra={"agent": agent, "error_code": "DEP_UNAVAILABLE"})
                raise DependencyUnavailable("Knowledge search unavailable") from e
            finally:
                span.set_attribute("hits", len(out))
                span.set_attribute("latency_ms", round((time.perf_counter() - start) * 1000, 1))
            if not out:
                M.rag_empty_results.add(1, {"agent": agent, "index": self.index})
            return out


def get_retriever(settings: AgentSettings | None = None) -> AzureSearchRetriever | None:
    settings = settings or AgentSettings()
    if not settings.search_endpoint:
        return None
    return AzureSearchRetriever(settings)
