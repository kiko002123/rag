"""Adapters for the pilot's existing Bailian model configuration."""

import asyncio
from typing import Any

import httpx
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from openai import APIError
from pydantic import BaseModel

from src.kb.domain import Message, ProviderUnavailable, Ranking


class BailianEmbeddingProvider:
    def __init__(self, **options: Any):
        self.client = OpenAIEmbeddings(**options)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        try:
            return await self.client.aembed_documents(texts)
        except APIError as error:
            raise ProviderUnavailable("Document embeddings unavailable") from error

    async def aembed_query(self, text: str) -> list[float]:
        try:
            return await self.client.aembed_query(text)
        except APIError as error:
            raise ProviderUnavailable("Query embedding unavailable") from error


class BailianGenerationProvider:
    def __init__(self, schema: type[BaseModel], **options: Any):
        self.client = ChatOpenAI(**options).with_structured_output(schema, method="json_schema", strict=True)

    async def ainvoke(self, messages: list[Message]) -> object:
        try:
            result = await self.client.ainvoke(messages)
        except APIError as error:
            raise ProviderUnavailable("Structured generation unavailable") from error
        return result.model_dump(mode="json") if isinstance(result, BaseModel) else result


class BailianRerankProvider:
    def __init__(self, *, url: str, model: str, api_key: str, timeout: float):
        self.url = url
        self.model = model
        self.api_key = api_key
        self.timeout = timeout

    async def arerank(self, query: str, candidates: list[str]) -> Ranking:
        payload = {"model": self.model, "input": {"query": query, "documents": candidates},
                   "parameters": {"return_documents": False}}
        try:
            async with asyncio.timeout(self.timeout), httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(self.url, json=payload, headers={"Authorization": f"Bearer {self.api_key}"})
                response.raise_for_status()
                rows = response.json()["output"]["results"]
                if not isinstance(rows, list) or not rows:
                    raise ValueError("empty reranking output")
                return [(row["index"], float(row["relevance_score"])) for row in rows]
        except (httpx.HTTPError, TimeoutError, TypeError, KeyError, ValueError, OverflowError) as error:
            raise ProviderUnavailable("Reranking unavailable") from error
