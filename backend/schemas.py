from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


class Input(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class Rename(Input):
    title: str = Field(min_length=1, max_length=100)


class Question(Input):
    content: str = Field(min_length=1, max_length=3000)


class Preferences(Input):
    provider: Literal["ollama", "cloud"]
    top_k: int = Field(ge=1, le=15)
    temperature: float = Field(ge=0, le=2)


class Chat(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str


class Document(BaseModel):
    id: str
    chat_id: str
    original_name: str
    file_size: int
    page_count: int
    chunk_count: int
    status: str
    created_at: str


class Source(BaseModel):
    number: int
    document_id: str | None
    document_name: str
    page_number: int
    chunk_id: str
    excerpt: str
    distance: float


class Message(BaseModel):
    id: str
    role: str
    content: str
    html: str
    status: str
    created_at: str
    model: str
    sources: list[Source]
