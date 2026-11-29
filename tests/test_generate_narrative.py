from digest_core.config import MAX_NARRATIVE_CONTEXT_CHARS, MAX_NARRATIVE_PAPERS
from summarization.narrative import build_trend_input, generate_weekly_narrative


def test_generate_weekly_narrative_uses_editorial_framing_without_inference(monkeypatch):
    calls = []
    monkeypatch.setattr("summarization.ollama_client.get_installed_model_names", lambda: ())

    def fake_chat(model, messages, options):
        calls.append(model)
        if len(calls) == 1:
            raise RuntimeError(
                "model requires more system memory (3.2 GiB) than is available (3.1 GiB) (status code: 500)"
            )
        return {"message": {"content": "editorial intro"}}

    monkeypatch.setattr("summarization.narrative.ollama.chat", fake_chat)

    text = generate_weekly_narrative([
        {
            "title": "Example",
            "topic": "Molecular Representation Learning",
            "tldr": "A summary.",
        }
    ])

    assert text.startswith("Editorial reading guide:")
    assert not calls


def test_build_trend_input_limits_prompt_size():
    summaries = [
        {
            "title": f"Paper {index}",
            "topic": f"Topic {index}",
            "tldr": "A" * 1200,
        }
        for index in range(MAX_NARRATIVE_PAPERS + 3)
    ]

    context = build_trend_input(summaries)

    assert context.count("Topic: ") == MAX_NARRATIVE_PAPERS
    assert len(context) <= MAX_NARRATIVE_CONTEXT_CHARS


def test_narrative_does_not_require_model_availability_or_invent_themes(monkeypatch):
    def unavailable(*args, **kwargs):
        raise RuntimeError("Local model unavailable")

    monkeypatch.setattr("summarization.narrative.chat_with_model_fallbacks", unavailable)
    text = generate_weekly_narrative([{"tldr": "A source-specific summary."}])

    assert text == (
        "Editorial reading guide: Review the individual papers and their cited source passages. "
        "Source associations are not independent scientific verification."
    )


def test_narrative_skips_inference_when_source_text_is_unusable(monkeypatch):
    def unexpected_call(*args, **kwargs):
        raise AssertionError("No inference is needed for empty context")

    monkeypatch.setattr("summarization.narrative.chat_with_model_fallbacks", unexpected_call)
    assert generate_weekly_narrative([{"tldr": ""}]) == (
        "No usable featured summary text was available for narrative synthesis."
    )


def test_openai_narrative_uses_featured_summaries(monkeypatch):
    prompts = []
    monkeypatch.setenv("NARRATIVE_PROVIDER", "openai")
    monkeypatch.setattr("summarization.openai_client.OpenAIChat", lambda settings: lambda prompt: prompts.append(prompt) or "Generated introduction.")
    result = generate_weekly_narrative([
        {"tldr": "Featured evidence.", "topic": "Chemistry"},
        {"tldr": "Brief paper.", "brief": True},
    ])
    assert result == "Generated introduction."
    assert "Featured evidence." in prompts[0]
    assert "Brief paper." not in prompts[0]


def test_openai_narrative_failure_uses_reading_guide(monkeypatch):
    monkeypatch.setenv("NARRATIVE_PROVIDER", "openai")
    def fail(settings):
        raise RuntimeError("unavailable")
    monkeypatch.setattr("summarization.openai_client.OpenAIChat", fail)
    assert generate_weekly_narrative([{"tldr": "A summary."}]).startswith("Editorial reading guide:")
