from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Config(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    llm_provider: Literal["ollama", "cloud"] = "ollama"
    ollama_model: str = "qwen2.5:7b"
    ollama_url: str = "http://127.0.0.1:11434"
    cloud_model: str = "gpt-4o-mini"
    cloud_url: str = "https://api.openai.com/v1"
    cloud_api_key: SecretStr = SecretStr("")
    embedding_model: str = "intfloat/multilingual-e5-small"
    sqlite_path: Path = Path("data/studyai.db")
    chroma_path: Path = Path("data/chroma")
    upload_path: Path = Path("data/uploads")
    max_file_mb: int = Field(20, ge=1, le=100)
    chunk_size: int = Field(400, ge=16, le=508)
    chunk_overlap: int = Field(64, ge=0)
    top_k: int = Field(5, ge=1, le=15)
    temperature: float = Field(0.2, ge=0, le=2)
    context_chars: int = Field(14000, ge=6000, le=30000)
    min_similarity: float | None = Field(None, ge=-1, le=1)
    timeout_seconds: float = Field(120, gt=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    @model_validator(mode="after")
    def check_window(self):
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("Перекрытие должно быть меньше размера фрагмента")
        return self
