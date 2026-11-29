"""Provider routing around the unchanged six-section summarization boundary."""
import os

from summarization.scientific_summary import summarize_scientific


def summarize_scientific_record(paper: dict, *, provider: str | None = None,
                                settings=None, client=None, checkpoint=None) -> dict:
    """Ollama remains the exact default path; OpenAI adds auditable metadata."""
    provider = provider if provider is not None else os.getenv("SUMMARY_PROVIDER", "ollama")
    if provider == "ollama":
        return summarize_scientific(paper)
    if provider != "openai":
        raise ValueError("SUMMARY_PROVIDER must be ollama or openai")
    from summarization.openai_client import OpenAIChat, OpenAISettings
    settings = settings or OpenAISettings.from_env()
    chat = OpenAIChat(settings, client=client, checkpoint=checkpoint)
    result = summarize_scientific(paper, chat=chat, num_predict=settings.max_output_tokens)
    result["summary_provider"] = "openai"
    result["provider_diagnostics"] = chat.record
    return result
