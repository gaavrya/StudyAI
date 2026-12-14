import json

import httpx
from pydantic import BaseModel


class Evidence(BaseModel):
    number: int
    quote: str


class AnswerBlock(BaseModel):
    markdown: str
    evidence: list[Evidence]


class GroundedResponse(BaseModel):
    blocks: list[AnswerBlock]


class Provider:
    """HTTP-адаптер для двух протоколов потоковой генерации."""

    def __init__(self, config, preferences):
        self.local = preferences.provider == "ollama"
        self.model = config.ollama_model if self.local else config.cloud_model
        self.base = (config.ollama_url if self.local else config.cloud_url).rstrip("/")
        self.temperature = preferences.temperature
        self.timeout = config.timeout_seconds
        self.key = "" if self.local else config.cloud_api_key.get_secret_value()

    def client(self, timeout):
        if not self.local and not self.key:
            raise ValueError("Задайте CLOUD_API_KEY в .env и перезапустите сервер")
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        return httpx.AsyncClient(headers=headers, timeout=timeout)

    async def check(self):
        async with self.client(8) as client:
            response = await client.get(
                self.base + ("/api/tags" if self.local else "/models")
            )
            response.raise_for_status()
            key, field = ("models", "name") if self.local else ("data", "id")
            return self.model in [m[field] for m in response.json()[key]]

    def generate(self, messages):
        return self._stream(messages, structured=False)

    def grounded(self, messages):
        return self._stream(messages, structured=True)

    async def _stream(self, messages, structured):
        payload = dict(model=self.model, messages=messages, stream=True)
        if self.local:
            payload["options"] = dict(
                temperature=self.temperature, num_ctx=16384, num_predict=1536
            )
        else:
            payload.update(temperature=self.temperature, max_tokens=1536)
        if structured:
            if self.local:
                payload["format"] = GroundedResponse.model_json_schema()
            else:
                payload["response_format"] = {"type": "json_object"}
        url = self.base + ("/api/chat" if self.local else "/chat/completions")
        async with self.client(self.timeout) as client:
            async with client.stream("POST", url, json=payload) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line:
                        continue
                    if self.local:
                        packet = json.loads(line)
                        if "error" in packet:
                            raise RuntimeError("Ошибка генерации Ollama")
                        yield packet["message"]["content"]
                        if packet.get("done"):
                            return
                    elif line.startswith("data:"):
                        data = line[5:].strip()
                        if data == "[DONE]":
                            return
                        for choice in json.loads(data)["choices"][:1]:
                            yield choice["delta"].get("content") or ""
        raise RuntimeError("Провайдер прервал поток")
