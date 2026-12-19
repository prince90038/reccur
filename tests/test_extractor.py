"""Unit tests for the Gemini extractor and local response cache (mocked, 0 API calls)."""

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from reccur.extractor import (
    ExtractionCache,
    extract,
    extract_with_metadata,
)
from reccur.schemas import EmailType


class FakeLLMClient:
    """Deterministic fake client recording call count and returning canned JSON."""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def generate_json(
        self,
        *,
        email_text: str,
        system_prompt: str,
        model: str,
        temperature: float,
        json_schema: dict[str, Any],
    ) -> tuple[str, dict[str, int] | None]:
        self.calls.append(
            {
                "email_text": email_text,
                "system_prompt": system_prompt,
                "model": model,
                "temperature": temperature,
                "json_schema": json_schema,
            }
        )
        return self._responses.pop(0), {
            "prompt_tokens": 100,
            "output_tokens": 40,
            "total_tokens": 140,
        }


def _valid_receipt_json(amount: str = "299.00") -> str:
    return json.dumps(
        {
            "email_type": "receipt",
            "items": [
                {
                    "merchant": "Disney+ Hotstar",
                    "plan_name": "Super",
                    "account_hint": "HDFC-4821",
                    "amount": amount,
                    "currency": "INR",
                    "frequency": "quarterly",
                    "event_date": "2026-01-17",
                    "next_renewal_date": "2026-04-17",
                    "confidence": 0.96,
                }
            ],
        }
    )


def test_extract_caches_on_content_hash_prompt_version_and_model(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache.json"
    cache = ExtractionCache(cache_path)
    client = FakeLLMClient([_valid_receipt_json("299.00"), _valid_receipt_json("349.00")])

    first = extract_with_metadata(
        "Paid Rs. 299.00",
        content_hash="hash_1",
        prompt_version="extract_v1",
        model="gemini-2.5-flash",
        cache=cache,
        client=client,
    )
    assert first.from_cache is False
    assert first.result.items[0].amount == Decimal("299.00")
    assert len(client.calls) == 1

    # Reload cache from disk and rerun identically -> 0 extra LLM calls.
    reloaded = ExtractionCache(cache_path)
    second = extract_with_metadata(
        "Paid Rs. 299.00",
        content_hash="hash_1",
        prompt_version="extract_v1",
        model="gemini-2.5-flash",
        cache=reloaded,
        client=client,
    )
    assert second.from_cache is True
    assert second.result.items[0].amount == Decimal("299.00")
    assert len(client.calls) == 1

    # Changing prompt_version MUST miss cache and call the LLM again.
    third = extract_with_metadata(
        "Paid Rs. 299.00",
        content_hash="hash_1",
        prompt_version="extract_v2",
        model="gemini-2.5-flash",
        cache=reloaded,
        client=client,
    )
    assert third.from_cache is False
    assert third.result.items[0].amount == Decimal("349.00")
    assert len(client.calls) == 2


def test_extract_changes_key_when_model_changes(tmp_path: Path) -> None:
    cache = ExtractionCache(tmp_path / "cache.json")
    client = FakeLLMClient([_valid_receipt_json("100.00"), _valid_receipt_json("200.00")])

    extract(
        "Sample email",
        content_hash="same_hash",
        prompt_version="v1",
        model="model-a",
        cache=cache,
        client=client,
    )
    extract(
        "Sample email",
        content_hash="same_hash",
        prompt_version="v1",
        model="model-b",
        cache=cache,
        client=client,
    )
    assert len(client.calls) == 2


def test_extract_does_not_cache_invalid_output(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache.json"
    cache = ExtractionCache(cache_path)
    bad_json = json.dumps(
        {
            "email_type": "promo",
            "items": [
                {"merchant": "Spotify", "amount": "119.00", "currency": "INR", "confidence": 0.9}
            ],
        }
    )
    client = FakeLLMClient([bad_json])

    with pytest.raises(ValidationError):
        extract(
            "Promo text",
            content_hash="bad_hash",
            prompt_version="v1",
            model="gemini-2.5-flash",
            cache=cache,
            client=client,
        )

    assert cache.get(content_hash="bad_hash", prompt_version="v1", model="gemini-2.5-flash") is None
    assert not cache_path.exists()


def test_extract_handles_promo_with_empty_items(tmp_path: Path) -> None:
    cache = ExtractionCache(tmp_path / "cache.json")
    promo_json = json.dumps({"email_type": "promo", "items": []})
    client = FakeLLMClient([promo_json])

    result = extract(
        "Flash sale!",
        content_hash="promo_1",
        model="gemini-2.5-flash",
        cache=cache,
        client=client,
    )
    assert result.email_type == EmailType.PROMO
    assert result.items == []
