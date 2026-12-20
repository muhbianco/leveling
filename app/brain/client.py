"""Chamada ao Claude pela API nativa (SDK oficial `anthropic`), tratada como I/O remoto instável.

- `messages.create` com o esquema da resposta em `output_config.format` e o esforço em
  `output_config.effort`; o pensamento do Opus 5.5 é sempre adaptativo (não se manda `thinking`) e
  `temperature` não existe mais (400 no 5.x). A validação é local (`Advice.model_validate_json`):
  assim a chamada que volta cortada (`max_tokens`) ou recusada ainda tem o uso medido e o custo
  entra no teto.
- Prazo: 300 s por tentativa (o SDK tenta de novo 2 vezes em 408/409/429/5xx e queda de conexão) e
  um prazo total de 900 s. A chamada roda na tarefa do cérebro, nunca no laço do mercado.
- O prompt de sistema leva `cache_control` (5 min): paga quando as chamadas vêm em sequência.
- Nada de segredo no prompt: só o estado do mercado e os apelidos públicos do book.
- A chave vem do arquivo de segredos, relido a cada chamada (`key_source`): trocar a chave não pede
  restart, e ela nunca passa pelo Env do processo (o Portainer e o docker inspect mostram o Env).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import anthropic
from anthropic import AsyncAnthropic, transform_schema
from pydantic import ValidationError

from app.brain.advice import Advice

logger = logging.getLogger(__name__)

Effort = Literal["low", "medium", "high", "xhigh", "max"]
MAX_TOKENS = 32_000
ATTEMPT_TIMEOUT_S = 300.0
DEADLINE_S = 900.0
MAX_RETRIES = 2
# US$ por milhão de tokens: entrada, saída (o pensamento conta como saída), cache lido e cache
# gravado (5 min = 1,25 x entrada). Preços da doc da Anthropic em 01/12/2026.
PRICES: dict[str, tuple[float, float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20, 5.0),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10, 2.5),
}


def _schema() -> dict[str, Any]:
    """O esquema da resposta, com todo campo de `Chaves` obrigatório (o padrão de `ouro_fracao`
    é só para ler os conselhos gravados antes dele)."""
    schema = transform_schema(Advice.model_json_schema())
    chaves = schema.get("$defs", {}).get("Chaves")
    if isinstance(chaves, dict) and isinstance(chaves.get("properties"), dict):
        chaves["required"] = list(chaves["properties"])
        for prop in chaves["properties"].values():
            if isinstance(prop, dict) and "default" in str(prop.get("description", "")):
                prop.pop("description", None)
            if isinstance(prop, dict):
                prop.pop("default", None)
    return schema


SCHEMA: dict[str, Any] = _schema()


@dataclass(frozen=True, slots=True)
class CallResult:
    advice: Advice | None
    error: str | None
    model: str
    effort: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    latency_ms: int = 0
    cost_usd: float = 0.0
    request_id: str | None = None
    stop_reason: str | None = None


class Advisor(Protocol):
    @property
    def model(self) -> str: ...

    @property
    def effort(self) -> str: ...

    def has_key(self) -> bool:
        """Lê o arquivo de segredos: chamar fora do laço (`asyncio.to_thread`)."""
        ...

    async def advise(self, system: str, prompt: str) -> CallResult: ...


def cost_usd(model: str, input_tokens: int, output_tokens: int, read: int, write: int) -> float:
    p_in, p_out, p_read, p_write = PRICES[model]
    total = input_tokens * p_in + output_tokens * p_out + read * p_read + write * p_write
    return round(total / 1_000_000, 6)


class ClaudeAdvisor:
    def __init__(self, key_source: Callable[[], str], model: str, effort: Effort) -> None:
        if model not in PRICES:
            raise ValueError(f"modelo sem preço conhecido: {model}")
        self.model = model
        self.effort: Effort = effort
        self._key_source = key_source
        self._key = ""
        self._client: AsyncAnthropic | None = None

    def has_key(self) -> bool:
        return bool(self._key_source())

    async def _client_for(self, key: str) -> AsyncAnthropic:
        """O cliente da chave atual; a chave trocada no arquivo ganha cliente novo."""
        if self._client is not None and key == self._key:
            return self._client
        old = self._client
        self._client = AsyncAnthropic(
            api_key=key, timeout=ATTEMPT_TIMEOUT_S, max_retries=MAX_RETRIES
        )
        self._key = key
        if old is not None:
            await old.close()
        return self._client

    async def advise(self, system: str, prompt: str) -> CallResult:
        started = time.monotonic()

        def failed(error: str, request_id: str | None = None) -> CallResult:
            latency = int((time.monotonic() - started) * 1000)
            return CallResult(
                None, error, self.model, self.effort, latency_ms=latency, request_id=request_id
            )

        key = await asyncio.to_thread(self._key_source)
        if not key:
            return failed("sem a chave da API (ANTHROPIC_API_KEY no secrets.env)")
        client = await self._client_for(key)
        try:
            async with asyncio.timeout(DEADLINE_S):
                message = await client.messages.create(
                    model=self.model,
                    max_tokens=MAX_TOKENS,
                    system=[
                        {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
                    ],
                    messages=[{"role": "user", "content": prompt}],
                    output_config={
                        "effort": self.effort,
                        "format": {"type": "json_schema", "schema": SCHEMA},
                    },
                )
        except TimeoutError:
            return failed(f"sem resposta em {int(DEADLINE_S)} s")
        except anthropic.APIStatusError as exc:
            request_id = exc.response.headers.get("request-id")
            logger.warning("brain call failed: status %s request %s", exc.status_code, request_id)
            return failed(f"API respondeu {exc.status_code}", request_id)
        except anthropic.APIConnectionError as exc:  # inclui APITimeoutError
            logger.warning("brain call failed: %s", type(exc).__name__)
            return failed(f"sem conexão com a API ({type(exc).__name__})")

        latency = int((time.monotonic() - started) * 1000)
        usage = message.usage
        read = usage.cache_read_input_tokens or 0
        write = usage.cache_creation_input_tokens or 0
        base = CallResult(
            advice=None,
            error=None,
            model=self.model,
            effort=self.effort,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read=read,
            cache_write=write,
            latency_ms=latency,
            cost_usd=cost_usd(self.model, usage.input_tokens, usage.output_tokens, read, write),
            request_id=message._request_id,
            stop_reason=message.stop_reason,
        )
        logger.info(
            "brain call model=%s effort=%s in=%s out=%s cache_read=%s cache_write=%s "
            "latency_ms=%s cost_usd=%.4f stop=%s request=%s",
            self.model,
            self.effort,
            usage.input_tokens,
            usage.output_tokens,
            read,
            write,
            latency,
            base.cost_usd,
            message.stop_reason,
            message._request_id,
        )
        if message.stop_reason in ("refusal", "max_tokens"):
            return _with(base, error=f"resposta interrompida ({message.stop_reason})")
        text = next((b.text for b in message.content if b.type == "text"), "")
        try:
            advice = Advice.model_validate_json(text)
        except ValidationError:
            return _with(base, error="resposta fora do esquema")
        return _with(base, advice=advice)


def _with(base: CallResult, advice: Advice | None = None, error: str | None = None) -> CallResult:
    return CallResult(
        advice,
        error,
        base.model,
        base.effort,
        base.input_tokens,
        base.output_tokens,
        base.cache_read,
        base.cache_write,
        base.latency_ms,
        base.cost_usd,
        base.request_id,
        base.stop_reason,
    )
