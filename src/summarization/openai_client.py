"""Optional Responses adapter; one request, unchanged scientific input, no repair.

Importing this module never imports the optional SDK or reads credentials.
Provider exceptions are reduced to safe type/status diagnostics, not messages.
"""
from dataclasses import asdict, dataclass, field
from contextlib import ExitStack
from decimal import Decimal
import os
from time import perf_counter
from typing import Any, Callable

from summarization.ollama_client import ChatText


@dataclass(frozen=True)
class Pricing:
    """USD per million tokens, including cached input; output includes reasoning."""

    input: Decimal = Decimal("0.75")
    cached_input: Decimal = Decimal("0.075")
    output: Decimal = Decimal("4.50")

    def __post_init__(self):
        if any(not rate.is_finite() or rate < 0 for rate in (self.input, self.cached_input, self.output)):
            raise ValueError("Pricing must be finite and nonnegative")

    def to_dict(self) -> dict[str, str]:
        return {key: str(value) for key, value in asdict(self).items()}

    def estimate(self, usage: dict | None) -> float | None:
        """Return unknown rather than inventing a zero charge when usage is absent."""
        if not usage or usage.get("input_tokens") is None or usage.get("output_tokens") is None:
            return None
        incoming, outgoing = usage["input_tokens"], usage["output_tokens"]
        cached = (usage.get("input_tokens_details") or {}).get("cached_tokens", 0) or 0
        if not all(isinstance(value, int) and value >= 0 for value in (incoming, outgoing, cached)) or cached > incoming:
            return None
        return float((Decimal(incoming - cached) * self.input + Decimal(cached) * self.cached_input
                      + Decimal(outgoing) * self.output) / Decimal(1_000_000))


@dataclass(frozen=True)
class OpenAISettings:
    model: str = "gpt-5.4-mini"
    max_output_tokens: int = 900
    timeout_seconds: float = 120
    pricing: Pricing = field(default_factory=Pricing)

    def __post_init__(self):
        if self.model not in {"gpt-5.4-mini", "gpt-5.4-mini-2026-03-17"}:
            raise ValueError("Model requires reviewed availability and pricing")
        if not 1 <= self.max_output_tokens <= 128_000:
            raise ValueError("Invalid output token limit")
        if not 0 < self.timeout_seconds <= 1200:
            raise ValueError("Timeout must be in (0, 1200] seconds")

    @classmethod
    def from_env(cls) -> "OpenAISettings":
        """Read non-secret configuration; authentication is deferred until execution."""
        return cls(
            model=os.getenv("OPENAI_SUMMARY_MODEL", "gpt-5.4-mini"),
            max_output_tokens=int(os.getenv("OPENAI_SUMMARY_MAX_OUTPUT_TOKENS", "900")),
            timeout_seconds=float(os.getenv("OPENAI_SUMMARY_TIMEOUT_SECONDS", "120")),
            pricing=Pricing(*(Decimal(os.getenv(name, default)) for name, default in (
                ("OPENAI_INPUT_USD_PER_MILLION", "0.75"),
                ("OPENAI_CACHED_INPUT_USD_PER_MILLION", "0.075"),
                ("OPENAI_OUTPUT_USD_PER_MILLION", "4.50"),
            ))),
        )

    def to_dict(self) -> dict[str, Any]:
        return {"model": self.model, "max_output_tokens": self.max_output_tokens,
                "timeout_seconds": self.timeout_seconds, "pricing": self.pricing.to_dict()}

    def request(self, prompt: str) -> dict[str, Any]:
        """Keep the existing user message intact; no tools, schema or extra instructions."""
        return {"model": self.model, "input": [{"role": "user", "content": prompt}],
                "max_output_tokens": self.max_output_tokens, "reasoning": {"effort": "none"},
                "store": False}


def create_client(settings: OpenAISettings):
    """Use only OPENAI_API_KEY; never serialize the SDK client or exception messages."""
    key = os.environ.get("OPENAI_API_KEY")
    if not key or not key.strip():
        raise ValueError("OPENAI_API_KEY must be set in the environment")
    try:
        from openai import OpenAI
    except ImportError:
        raise RuntimeError("Install the optional openai extra") from None
    return OpenAI(api_key=key, base_url="https://api.openai.com/v1", max_retries=0,
                  timeout=settings.timeout_seconds)


class OpenAIResponseError(RuntimeError):
    """Safe public error: details and any partial text remain in the call record."""


class OpenAIChat:
    """Adapt one Responses call to the existing scientific summarizer's callable.

    checkpoint receives raw output before the production guards run. A consumed
    adapter never retries, switches models, or generates replacement claims.
    """

    def __init__(self, settings: OpenAISettings, client=None,
                 checkpoint: Callable[[dict], None] | None = None):
        self.settings = settings
        self.client = client
        self.checkpoint = checkpoint
        self.record: dict[str, Any] = {}

    def __call__(self, prompt: str, **kwargs) -> ChatText:
        if self.record:
            raise OpenAIResponseError("Only one request per summary is allowed")
        self.record = {"provider": "openai", "requested_model": self.settings.model,
                       "request": self.settings.request(prompt), "raw_response": None,
                       "raw_output": None, "usage": None, "estimated_cost_usd": None,
                       "pricing_usd_per_million": self.settings.pricing.to_dict(),
                       "status": "not_sent", "request_attempted": False, "elapsed_seconds": 0}
        started = perf_counter()
        try:
            with ExitStack() as resources:
                client = self.client if self.client is not None else resources.enter_context(create_client(self.settings))
                self.record.update(status="request_started", request_attempted=True)
                response = client.responses.create(**self.record["request"])
        except Exception as error:
            self.record.update(status="api_error", error_type=type(error).__name__,
                               http_status=getattr(error, "status_code", None))
        else:
            try:
                envelope = response.model_dump(mode="json")
                # Retain the envelope even if extracting its text subsequently fails.
                self.record["raw_response"] = envelope
                self.record.update(model_identity=envelope.get("model"), usage=envelope.get("usage"),
                                   status=envelope.get("status", "unknown"))
                self.record["estimated_cost_usd"] = self.settings.pricing.estimate(self.record["usage"])
                self.record["raw_output"] = response.output_text
                if not isinstance(self.record["raw_output"], str):
                    raise TypeError("Response text must be a string")
                if self.record["status"] == "completed" and not self.record["raw_output"].strip():
                    self.record["status"] = "empty_output"
            except Exception as error:
                self.record.update(status="response_error", error_type=type(error).__name__)
        self.record["elapsed_seconds"] = perf_counter() - started
        if self.checkpoint is not None:
            self.checkpoint(self.record)
        if self.record["status"] != "completed":
            raise OpenAIResponseError("OpenAI response was not usable; inspect provider diagnostics") from None
        return ChatText(self.record["raw_output"], self.record["model_identity"] or self.settings.model,
                        {"max_output_tokens": self.settings.max_output_tokens, "reasoning_effort": "none"})
