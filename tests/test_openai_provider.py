"""Mocked provider tests. No test is allowed to contact a network service."""
import copy
from decimal import Decimal
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace

import pytest

from evidence.security import safe_source_block
from evidence.selector import build_summary_payload
from summarization import providers
from summarization.openai_client import OpenAIChat, OpenAIResponseError, OpenAISettings, Pricing, create_client
from summarization.scientific_summary import NOT_ESTABLISHED, PROMPT, SECTIONS


PAPER_FIXTURE = Path(__file__).parent / "fixtures/scientific/kolta-provider-paper.json"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def blocked(*args, **kwargs):
        raise AssertionError("Network access is prohibited in tests")
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.delenv("SUMMARY_PROVIDER", raising=False)


@pytest.fixture
def paper():
    return json.loads(PAPER_FIXTURE.read_text(encoding="utf-8"))


def generated():
    sections = {key: {"text": NOT_ESTABLISHED, "passage_ids": []} for key in SECTIONS}
    sections["quantitative_findings"] = {
        "text": "KolTa ranks first on Drug (0.738).", "passage_ids": ["P5bf056f56e75c18c4840"]}
    return json.dumps(sections)


def response(text=None, status="completed", usage=True):
    envelope = {
        "id": "resp_mock", "model": "gpt-5.4-mini-2026-03-17", "status": status,
        "output": [{"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": generated() if text is None else text}]}],
        "usage": {"input_tokens": 1000, "output_tokens": 100,
                  "input_tokens_details": {"cached_tokens": 200},
                  "output_tokens_details": {"reasoning_tokens": 0}} if usage else None,
        "incomplete_details": {"reason": "max_output_tokens"} if status == "incomplete" else None,
    }
    return SimpleNamespace(output_text=envelope["output"][0]["content"][0]["text"],
                           model_dump=lambda **kwargs: copy.deepcopy(envelope))


def client_for(result=None, error=None):
    calls = []
    def create(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        return result
    return SimpleNamespace(responses=SimpleNamespace(create=create)), calls


def test_default_ollama_is_unchanged_and_does_not_load_sdk(paper, monkeypatch):
    expected = {"unchanged": True}
    monkeypatch.setattr(providers, "summarize_scientific", lambda record: expected)
    monkeypatch.setitem(sys.modules, "openai", None)
    assert providers.summarize_scientific_record(paper) is expected


def test_openai_preserves_prompt_citations_and_records_cost(paper):
    client, calls = client_for(response())
    checkpoints = []
    summary = providers.summarize_scientific_record(
        paper, provider="openai", client=client, settings=OpenAISettings(), checkpoint=checkpoints.append)
    assert len(calls) == 1
    expected_prompt = PROMPT.format(
        title=safe_source_block(paper["title"], 300), evidence=build_summary_payload(paper)["summary_input"],
    )
    assert calls[0]["input"] == [{"role": "user", "content": expected_prompt}]
    assert "instructions" not in calls[0] and "tools" not in calls[0] and "text" not in calls[0]
    assert calls[0]["store"] is False
    assert summary["generation_mode"] == "extractive_fallback"
    assert summary["claim_policy"] == "source_passages_only_v1"
    assert summary["scientific_sections"]["quantitative_findings"]["passage_ids"] == ["P5bf056f56e75c18c4840"]
    diagnostic = summary["provider_diagnostics"]
    assert diagnostic["model_identity"] == "gpt-5.4-mini-2026-03-17"
    assert diagnostic["estimated_cost_usd"] == pytest.approx(.001065)
    assert diagnostic["elapsed_seconds"] >= 0
    assert checkpoints[0]["raw_output"] == generated()
    assert summary["attempted_model_identity"] == diagnostic["model_identity"]
    assert summary.get("model_identity") is None


@pytest.mark.parametrize("text,status,expected", [
    ('{"research_question":', "incomplete", "incomplete"),
    ("not JSON", "completed", "completed"),
    ("", "completed", "empty_output"),
    ("", "failed", "failed"),
    ("", "cancelled", "cancelled"),
])
def test_failed_generation_keeps_raw_output_and_labeled_fallback(paper, text, status, expected):
    client, calls = client_for(response(text, status))
    summary = providers.summarize_scientific_record(paper, provider="openai", client=client)
    assert len(calls) == 1
    assert summary["generation_mode"] == "extractive_fallback"
    assert summary["generation_issues"]
    assert summary["provider_diagnostics"]["status"] == expected
    assert summary["provider_diagnostics"]["raw_output"] == text
    assert any("Source passage (unverified)" in s["text"] for s in summary["scientific_sections"].values())


def test_unsupported_numbers_are_withheld_and_never_repaired(paper):
    text = generated().replace("0.738", "99.999")
    client, calls = client_for(response(text))
    summary = providers.summarize_scientific_record(paper, provider="openai", client=client)
    assert len(calls) == 1
    assert "quantitative_findings" in summary["withheld_sections"]
    assert "99.999" not in summary["tldr"]
    assert summary["provider_diagnostics"]["raw_output"] == text


@pytest.mark.parametrize("failure", ["serialization", "text"])
def test_response_decoding_failure_is_checkpointed_without_retry(paper, failure, caplog):
    envelope = response().model_dump()

    class BrokenResponse:
        def model_dump(self, **kwargs):
            if failure == "serialization":
                raise ValueError("secret-error-content")
            return envelope

        @property
        def output_text(self):
            raise ValueError("secret-error-content")

    client, calls = client_for(BrokenResponse())
    checkpoints = []
    summary = providers.summarize_scientific_record(
        paper, provider="openai", client=client, checkpoint=checkpoints.append)
    assert len(calls) == 1
    assert summary["generation_mode"] == "extractive_fallback"
    record = summary["provider_diagnostics"]
    assert record["status"] == "response_error"
    assert record["elapsed_seconds"] >= 0
    assert checkpoints == [record]
    assert record["raw_response"] == (envelope if failure == "text" else None)
    assert "secret-error-content" not in json.dumps(summary) + caplog.text


@pytest.mark.parametrize("error", [TimeoutError("secret-error-content"), RuntimeError("secret-error-content")])
def test_errors_do_not_retry_log_secrets_or_invent_zero_cost(paper, error, caplog):
    client, calls = client_for(error=error)
    summary = providers.summarize_scientific_record(paper, provider="openai", client=client)
    record = summary["provider_diagnostics"]
    assert len(calls) == 1
    assert record["status"] == "api_error"
    assert record["estimated_cost_usd"] is None
    assert record["usage"] is None
    assert "secret-error-content" not in json.dumps(summary) + caplog.text


def test_client_reads_only_environment_key_and_disables_retries(monkeypatch):
    options = []
    monkeypatch.setenv("OPENAI_API_KEY", "test-only-credential")
    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=lambda **kwargs: options.append(kwargs)))
    create_client(OpenAISettings(timeout_seconds=17))
    assert options == [{"api_key": "test-only-credential", "base_url": "https://api.openai.com/v1",
                        "max_retries": 0, "timeout": 17}]
    monkeypatch.delenv("OPENAI_API_KEY")
    with pytest.raises(ValueError, match="OPENAI_API_KEY"):
        create_client(OpenAISettings())


def test_no_second_request_and_missing_usage_is_unknown():
    client, calls = client_for(response(usage=False))
    chat = OpenAIChat(OpenAISettings(), client)
    chat("exact source")
    assert chat.record["estimated_cost_usd"] is None
    with pytest.raises(OpenAIResponseError):
        chat("different source")
    assert len(calls) == 1


def test_pricing_config_and_validation(monkeypatch):
    monkeypatch.setenv("OPENAI_INPUT_USD_PER_MILLION", "2")
    assert OpenAISettings.from_env().pricing.input == Decimal(2)
    with pytest.raises(ValueError):
        Pricing(input=Decimal("NaN"))
    with pytest.raises(ValueError):
        OpenAISettings(model="unreviewed-model")
    assert Pricing().estimate({"input_tokens": 10, "output_tokens": 5,
                               "input_tokens_details": {"cached_tokens": 20}}) is None


def test_official_sdk_responses_serialization_with_mock_transport(monkeypatch):
    openai = pytest.importorskip("openai")
    import httpx
    seen = []
    def transport(request):
        seen.append(json.loads(request.content))
        envelope = response().model_dump()
        envelope.update(object="response", created_at=0)
        return httpx.Response(200, json=envelope)
    with openai.OpenAI(api_key="test-only", max_retries=0,
                       http_client=httpx.Client(transport=httpx.MockTransport(transport))) as sdk:
        result = OpenAIChat(OpenAISettings(), sdk)("unchanged scientific prompt")
    assert result == generated()
    assert seen[0]["input"][0]["content"] == "unchanged scientific prompt"


@pytest.mark.parametrize("failure", ["timeout", "429", "500"])
def test_official_sdk_errors_and_timeouts_do_not_retry(paper, failure, caplog):
    openai = pytest.importorskip("openai")
    import httpx
    attempts = []
    def transport(request):
        attempts.append(1)
        if failure == "timeout":
            raise httpx.ReadTimeout("test credential must not appear in diagnostics", request=request)
        return httpx.Response(int(failure), json={"error": {
            "message": "test credential must not appear in diagnostics", "type": "test_error"}})
    with openai.OpenAI(api_key="test-only", max_retries=0, timeout=1,
                       http_client=httpx.Client(transport=httpx.MockTransport(transport))) as sdk:
        summary = providers.summarize_scientific_record(paper, provider="openai", client=sdk)
    assert attempts == [1]
    assert summary["generation_mode"] == "extractive_fallback"
    record = summary["provider_diagnostics"]
    assert record["status"] == "api_error"
    assert record["error_type"] == ({"timeout": "APITimeoutError", "429": "RateLimitError",
                                      "500": "InternalServerError"}[failure])
    assert "test credential must not appear" not in json.dumps(summary) + caplog.text


def test_checkpoint_precedes_validation_and_failure_cannot_trigger_retry(paper):
    client, calls = client_for(response())
    def checkpoint(record):
        assert record["raw_output"] == generated()
        raise OSError("Test disk failure")
    summary = providers.summarize_scientific_record(paper, provider="openai", client=client, checkpoint=checkpoint)
    assert summary["generation_mode"] == "extractive_fallback"
    assert summary["generation_issues"][0]["error_type"] == "OSError"
    assert len(calls) == 1
