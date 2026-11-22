from typing import Literal

from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RAG_", hide_input_in_errors=True)

    postgres_password: SecretStr = Field(min_length=1)
    chat_base_url: HttpUrl
    chat_api_key: SecretStr = Field(min_length=1)
    chat_model: str = "qwen4-max"
    embedding_base_url: HttpUrl
    embedding_api_key: SecretStr = Field(min_length=1)
    embedding_model: str = "text-embedding-v4"
    embedding_dimensions: Literal["512"] = "512"
    timeout_seconds: float = Field(default=30, gt=0, le=60)

    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username="rag",
            password=self.postgres_password.get_secret_value(),
            host="db",
            database="rag",
        )

    def embeddings(self) -> OpenAIEmbeddings:
        return OpenAIEmbeddings(
            model=self.embedding_model,
            base_url=str(self.embedding_base_url),
            api_key=self.embedding_api_key,
            dimensions=int(self.embedding_dimensions),
            chunk_size=10,
            check_embedding_ctx_length=False,
            model_kwargs={"encoding_format": "float"},
            request_timeout=self.timeout_seconds,
            max_retries=0,
        )

    def chat(self) -> ChatOpenAI:
        return ChatOpenAI(
            model=self.chat_model,
            base_url=str(self.chat_base_url),
            api_key=self.chat_api_key,
            use_responses_api=False,
            temperature=0,
            max_tokens=1200,
            timeout=self.timeout_seconds,
            max_retries=0,
            extra_body={"enable_thinking": False},
        )
