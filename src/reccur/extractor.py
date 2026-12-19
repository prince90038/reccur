"""Gemini structured-output extractor with versioned prompt and local disk cache."""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from dotenv import load_dotenv
from google import genai
from google.genai import types

from reccur.schemas import ExtractionResult

DEFAULT_MODEL = "gemini-2.5-flash"
DEFAULT_CACHE_PATH = Path("data/cache/extractions.json")

PROMPT_VERSION = "extract_v2"

SYSTEM_PROMPT = """You classify emails and extract recurring subscription billing data.

Return JSON matching the provided schema.

Classification rules (`email_type`):
- `receipt`: successful subscription payment, invoice, or UPI AutoPay/mandate debit.
- `renewal_reminder`: upcoming auto-renewal notice before a charge happens.
- `trial_ending`: free trial expiring soon.
- `payment_failed`: declined or failed subscription payment/renewal attempt.
- `refund`: refund issued/confirmed for a subscription charge.
- `cancellation`: confirmation that a subscription/auto-renewal was cancelled.
- `price_change`: notification that a subscription's recurring price is changing.
- `promo`: marketing/promotional offer, discount, or upsell (not an actual billing event).
- `other`: non-subscription emails (OTP, ATM withdrawal, salary/NEFT credit, P2P transfer,
  one-time e-commerce orders, newsletters).

Item extraction rules (`items`):
- For `promo` and `other`, return an empty list: `[]`.
- For multi-item receipts (e.g., Apple or Google Play bundles), return one item per recurring
  service line item (not the combined total).
- For `refund`, ALWAYS return a positive amount (never negative).
- For `price_change`, set `amount` to the NEW upcoming price.
- For `cancellation` and `trial_ending`, omit `amount` (null) if no price is mentioned.
- Format `amount` as a plain decimal string without currency symbols or commas (e.g., "1499.00").
- Use uppercase ISO 4217 3-letter `currency` codes (e.g., "INR", "USD", "EUR").
- Use ISO `YYYY-MM-DD` dates for `event_date` and `next_renewal_date`; use null if absent.
- Only extract `merchant`, `plan_name`, and `account_hint` if present in the email; do not invent
  missing values.
- For `merchant`, use the specific recurring service/product name rather than just the parent
  company (e.g., "Amazon Prime" not "Amazon", "YouTube Premium" not "YouTube"; on multi-item
  receipts, use each line item's service name such as "Apple iCloud+" or "Apple Music").
  For bank/UPI mandate alerts, use the merchant being paid, NOT the bank.
- Set `confidence` between 0.0 and 1.0 reflecting how sure you are about the extraction.
"""


class LLMClient(Protocol):
    """Minimal protocol implemented by GeminiClient and fake test clients."""

    def generate_json(
        self,
        *,
        email_text: str,
        system_prompt: str,
        model: str,
        temperature: float,
        json_schema: dict[str, Any],
    ) -> tuple[str, dict[str, int] | None]:
        """Return (raw_json_text, optional_token_usage)."""
        ...


class GeminiClient:
    """Thin wrapper around google-genai for structured JSON generation."""

    def __init__(self, api_key: str | None = None) -> None:
        load_dotenv()
        resolved_key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
        if not resolved_key:
            raise RuntimeError("Missing GEMINI_API_KEY or GOOGLE_API_KEY in environment or .env")
        self._client = genai.Client(api_key=resolved_key)

    def generate_json(
        self,
        *,
        email_text: str,
        system_prompt: str,
        model: str,
        temperature: float,
        json_schema: dict[str, Any],
    ) -> tuple[str, dict[str, int] | None]:
        response = self._client.models.generate_content(
            model=model,
            contents=email_text,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=temperature,
                response_mime_type="application/json",
                response_json_schema=json_schema,
            ),
        )
        raw_text = response.text or ""
        usage: dict[str, int] | None = None
        if response.usage_metadata is not None:
            usage = {
                "prompt_tokens": int(response.usage_metadata.prompt_token_count or 0),
                "output_tokens": int(response.usage_metadata.candidates_token_count or 0),
                "total_tokens": int(response.usage_metadata.total_token_count or 0),
            }
        return raw_text, usage


class ExtractionCache:
    """JSON file cache keyed on (content_hash, prompt_version, model)."""

    def __init__(self, path: str | Path = DEFAULT_CACHE_PATH) -> None:
        self.path = Path(path)
        self._entries: dict[str, dict[str, Any]] = {}
        if self.path.is_file():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                self._entries = data

    @staticmethod
    def make_key(content_hash: str, prompt_version: str, model: str) -> str:
        return f"{content_hash}|{prompt_version}|{model}"

    def get(
        self,
        *,
        content_hash: str,
        prompt_version: str,
        model: str,
    ) -> dict[str, Any] | None:
        key = self.make_key(content_hash, prompt_version, model)
        return self._entries.get(key)

    def set(
        self,
        *,
        content_hash: str,
        prompt_version: str,
        model: str,
        result: ExtractionResult,
        usage: dict[str, int] | None = None,
    ) -> None:
        key = self.make_key(content_hash, prompt_version, model)
        self._entries[key] = {
            "content_hash": content_hash,
            "prompt_version": prompt_version,
            "model": model,
            "result": result.model_dump(mode="json"),
            "usage": usage,
        }
        self._save()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(self._entries, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        tmp_path.replace(self.path)


@dataclass(frozen=True)
class ExtractOutcome:
    """Result plus cache/telemetry metadata from one extract() call."""

    result: ExtractionResult
    from_cache: bool
    latency_ms: float
    usage: dict[str, int] | None
    model: str
    prompt_version: str


def get_configured_model() -> str:
    """Return GEMINI_MODEL from environment/.env or the default model."""
    load_dotenv()
    return os.getenv("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def _hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def extract_with_metadata(
    email_text: str,
    *,
    content_hash: str | None = None,
    prompt_version: str = PROMPT_VERSION,
    system_prompt: str = SYSTEM_PROMPT,
    model: str | None = None,
    temperature: float = 0.0,
    cache: ExtractionCache | None = None,
    client: LLMClient | None = None,
) -> ExtractOutcome:
    """Extract structured billing data with caching and strict Pydantic validation."""
    resolved_model = model or get_configured_model()
    resolved_hash = content_hash or _hash_text(email_text)

    if cache is not None:
        cached = cache.get(
            content_hash=resolved_hash,
            prompt_version=prompt_version,
            model=resolved_model,
        )
        if cached is not None:
            parsed = ExtractionResult.model_validate(cached["result"])
            return ExtractOutcome(
                result=parsed,
                from_cache=True,
                latency_ms=0.0,
                usage=cached.get("usage"),
                model=resolved_model,
                prompt_version=prompt_version,
            )

    active_client = client or GeminiClient()
    started = time.perf_counter()
    raw_json, usage = active_client.generate_json(
        email_text=email_text,
        system_prompt=system_prompt,
        model=resolved_model,
        temperature=temperature,
        json_schema=ExtractionResult.model_json_schema(),
    )
    latency_ms = (time.perf_counter() - started) * 1000.0
    parsed = ExtractionResult.model_validate_json(raw_json)

    if cache is not None:
        cache.set(
            content_hash=resolved_hash,
            prompt_version=prompt_version,
            model=resolved_model,
            result=parsed,
            usage=usage,
        )

    return ExtractOutcome(
        result=parsed,
        from_cache=False,
        latency_ms=latency_ms,
        usage=usage,
        model=resolved_model,
        prompt_version=prompt_version,
    )


def extract(
    email_text: str,
    *,
    content_hash: str | None = None,
    prompt_version: str = PROMPT_VERSION,
    system_prompt: str = SYSTEM_PROMPT,
    model: str | None = None,
    temperature: float = 0.0,
    cache: ExtractionCache | None = None,
    client: LLMClient | None = None,
) -> ExtractionResult:
    """Turn cleaned email text into a validated ExtractionResult."""
    return extract_with_metadata(
        email_text,
        content_hash=content_hash,
        prompt_version=prompt_version,
        system_prompt=system_prompt,
        model=model,
        temperature=temperature,
        cache=cache,
        client=client,
    ).result
