"""Adapters for the pilot's existing Bailian model configuration."""

from typing import Any

from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from openai import APIError
from pydantic import BaseModel

from src.kb.domain import Message, ProviderUnavailable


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
