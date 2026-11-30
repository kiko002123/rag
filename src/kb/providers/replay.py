"""Record successful provider results and replay them without a network client."""

import copy
import hashlib
import json
from pathlib import Path
from typing import Any, cast

from src.kb.domain import EmbeddingProvider, GenerationProvider, Message, ProviderUnavailable, Ranking, RerankProvider


class ReplayMiss(ProviderUnavailable):
    """The recording does not contain this exact provider request."""


def serialize(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def request_key(operation: str, arguments: tuple) -> str:
    return hashlib.sha256(serialize([operation, *arguments]).encode()).hexdigest()


class Recording:
    def __init__(self):
        self._responses: dict[str, Any] = {}

    def record(self, operation: str, arguments: tuple, result: object) -> None:
        key = request_key(operation, arguments)
        value = json.loads(serialize(result))
        if key in self._responses and self._responses[key] != value:
            raise ValueError("Provider recording has conflicting results for the same request")
        self._responses[key] = value

    def replay(self, operation: str, arguments: tuple) -> Any:
        key = request_key(operation, arguments)
        if key not in self._responses:
            raise ReplayMiss(f"No recorded result for {operation}")
        return copy.deepcopy(self._responses[key])

    def save(self, path: Path) -> None:
        payload = serialize({"version": 1, "responses": self._responses}) + "\n"
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(payload)

    @classmethod
    def load(cls, path: Path) -> "Recording":
        payload = json.loads(path.read_bytes())
        if not isinstance(payload, dict) or set(payload) != {"version", "responses"} or payload["version"] != 1:
            raise ValueError("Invalid provider recording format")
        responses = payload["responses"]
        if not isinstance(responses, dict) or any(
            len(key) != 64 or not all(char in "0123456789abcdef" for char in key) for key in responses
        ):
            raise ValueError("Invalid provider recording keys")
        recording = cls()
        recording._responses = responses
        return recording


class RecordingProvider:
    def __init__(
        self, recording: Recording, *, embedding: EmbeddingProvider, generation: GenerationProvider,
        rerank: RerankProvider | None = None,
    ):
        self.recording = recording
        self.embedding = embedding
        self.generation = generation
        self.rerank = rerank

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        result = await self.embedding.aembed_documents(texts)
        self.recording.record("embed_documents", (texts,), result)
        return result

    async def aembed_query(self, text: str) -> list[float]:
        result = await self.embedding.aembed_query(text)
        self.recording.record("embed_query", (text,), result)
        return result

    async def ainvoke(self, messages: list[Message]) -> object:
        result = await self.generation.ainvoke(messages)
        self.recording.record("generate", (messages,), result)
        return result

    async def arerank(self, query: str, candidates: list[str]) -> Ranking:
        if self.rerank is None:
            raise ProviderUnavailable("No rerank provider configured for recording")
        result = await self.rerank.arerank(query, candidates)
        self.recording.record("rerank", (query, candidates), result)
        return result


class ReplayProvider:
    def __init__(self, recording: Recording):
        self.recording = recording

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return cast(list[list[float]], self.recording.replay("embed_documents", (texts,)))

    async def aembed_query(self, text: str) -> list[float]:
        return cast(list[float], self.recording.replay("embed_query", (text,)))

    async def ainvoke(self, messages: list[Message]) -> object:
        return self.recording.replay("generate", (messages,))

    async def arerank(self, query: str, candidates: list[str]) -> Ranking:
        return [(index, score) for index, score in self.recording.replay("rerank", (query, candidates))]
