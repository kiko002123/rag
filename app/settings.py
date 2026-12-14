from pathlib import Path

from pydantic import BaseModel, Field, HttpUrl, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

from app.pilot_config import CONFIG, check_embedding_dimension
from src.kb.domain import EmbeddingProvider, GenerationProvider, RerankProvider
from src.kb.providers.bailian import BailianEmbeddingProvider, BailianGenerationProvider, BailianRerankProvider
from src.kb.retrieval import Profile
from src.kb.telemetry import DEFAULT_EVENTS


class IndexSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RAG_", env_ignore_empty=True, hide_input_in_errors=True)

    postgres_password: SecretStr = Field(min_length=1)
    embedding_base_url: HttpUrl
    embedding_api_key: SecretStr = Field(min_length=1)
    embedding_model: str = CONFIG["embedding"]["model"]
    embedding_dimensions: str = str(CONFIG["embedding"]["dim"])
    timeout_seconds: float = Field(default=CONFIG["provider"]["timeout_seconds"], gt=0,
                                   le=CONFIG["provider"]["timeout_max_seconds"])
    telemetry_file: Path = DEFAULT_EVENTS

    @field_validator("embedding_dimensions")
    @classmethod
    def validate_embedding_dimension(cls, value: str) -> str:
        check_embedding_dimension(value)
        return value

    def database_url(self) -> URL:
        database = CONFIG["database"]
        return URL.create(
            database["driver"],
            username=database["username"],
            password=self.postgres_password.get_secret_value(),
            host=database["host"],
            database=database["name"],
        )

    def embeddings(self) -> EmbeddingProvider:
        embedding = CONFIG["embedding"]
        return BailianEmbeddingProvider(
            model=self.embedding_model,
            base_url=str(self.embedding_base_url),
            api_key=self.embedding_api_key,
            dimensions=int(self.embedding_dimensions),
            chunk_size=embedding["batch_size"],
            check_embedding_ctx_length=embedding["check_context_length"],
            model_kwargs={"encoding_format": embedding["encoding_format"]},
            request_timeout=self.timeout_seconds,
            max_retries=embedding["max_retries"],
        )


def build_chat(schema: type[BaseModel], *, model: str, base_url: str, api_key: SecretStr,
               timeout: float, **client_options) -> GenerationProvider:
    """Use the same structured generation settings with or without an indexed database."""
    chat = CONFIG["chat"]
    return BailianGenerationProvider(
        schema, model=model, base_url=base_url, api_key=api_key,
        use_responses_api=chat["use_responses_api"], temperature=chat["temperature"],
        max_tokens=chat["max_tokens"], timeout=timeout, max_retries=chat["max_retries"],
        extra_body={"enable_thinking": chat["enable_thinking"]}, **client_options,
    )


class Settings(IndexSettings):
    chat_base_url: HttpUrl
    chat_api_key: SecretStr = Field(min_length=1)
    chat_model: str = CONFIG["chat"]["model"]
    retrieval_profile: Profile = CONFIG["retrieval"]["profile"]
    dialogue_cloud_approved: bool = False
    rerank_url: HttpUrl | None = None
    rerank_api_key: SecretStr | None = None
    rerank_model: str = Field(default=CONFIG["rerank"]["model"], min_length=1)
    rerank_timeout_seconds: float = Field(default=CONFIG["rerank"]["timeout_seconds"], gt=0,
                                          le=CONFIG["provider"]["timeout_max_seconds"])
    telemetry_redaction_file: Path | None = None

    def chat(self, schema: type[BaseModel]) -> GenerationProvider:
        if self.chat_model.startswith("deepseek-"):
            from src.kb.providers.deepseek import DeepSeekProvider
            return DeepSeekProvider(self)
        return build_chat(schema, model=self.chat_model, base_url=str(self.chat_base_url),
                          api_key=self.chat_api_key, timeout=self.timeout_seconds)

    def reranking(self) -> RerankProvider | None:
        if self.rerank_url is None:
            return None
        key = self.rerank_api_key or self.embedding_api_key
        return BailianRerankProvider(url=str(self.rerank_url), model=self.rerank_model,
                                     api_key=key.get_secret_value(), timeout=self.rerank_timeout_seconds)
