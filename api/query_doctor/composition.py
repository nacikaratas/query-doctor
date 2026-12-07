from __future__ import annotations

from .application.ports import Explainer
from .application.service import QueryDoctor
from .config import Settings
from .infrastructure.explainer import LLMExplainer, OpenAICompatibleChat, TemplateExplainer
from .infrastructure.pg import PgDatabase


def build_explainer(settings: Settings) -> Explainer:
    if settings.llm_provider == "openai":
        chat = OpenAICompatibleChat(
            settings.llm_base_url,
            settings.llm_api_key.get_secret_value(),
            settings.llm_model,
            settings.llm_timeout_seconds,
        )
        return LLMExplainer(chat)
    return TemplateExplainer()


def build_doctor(settings: Settings) -> QueryDoctor:
    """The composition root: the only place where ports are wired to adapters."""
    return QueryDoctor(PgDatabase(settings.database_url, settings.statement_timeout_ms), build_explainer(settings))
