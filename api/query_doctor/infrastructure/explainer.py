from __future__ import annotations

import logging
from typing import Any

import httpx

from ..application.ports import ChatProvider, Explainer, Explanation
from ..application.prompt import build_prompt
from ..domain.plan import Plan
from ..domain.rules import Finding

log = logging.getLogger(__name__)


class TemplateExplainer:
    """Deterministic explanation straight from the rule engine. Needs no key, never hallucinates;
    it is the default and the fallback when an LLM call fails."""

    def explain(self, sql: str, plan: Plan, findings: list[Any]) -> Explanation:
        typed: list[Finding] = [f for f in findings if isinstance(f, Finding)]
        if plan.analyzed and plan.root.total_time:
            slowest = max(plan.nodes(), key=lambda n: n.exclusive_time or 0.0)
            share = 100 * (slowest.exclusive_time or 0.0) / plan.root.total_time
            where = (
                f"The query ran in {plan.execution_time:.1f} ms. {share:.0f}% of that was spent in "
                f"{slowest.label} (node {slowest.node_id})."
            )
        else:
            where = f"The planner estimates a total cost of {plan.total_cost:,.0f} (the query was not executed)."
        if not typed:
            return Explanation(
                f"{where} No rule fired: the plan looks reasonable for this query. If it is still slow, "
                "look at how often it runs (calls) rather than at a single execution.",
                "template",
            )
        lines = [where, "", "What stands out:"]
        for i, finding in enumerate(typed[:4], start=1):
            lines.append(f"{i}. {finding.message}")
        lines += ["", "Do this first: " + typed[0].recommendation]
        if len(typed) > 1:
            lines.append(f"Then: {typed[1].recommendation}")
        return Explanation("\n".join(lines), "template")


class OpenAICompatibleChat:
    """Chat completions over the OpenAI wire format: works with Gemini's OpenAI endpoint, Groq,
    Ollama (``http://localhost:11434/v1``) and OpenAI itself."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.name = model
        self._url = base_url.rstrip("/") + "/chat/completions"
        self._model = model
        self._headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = client or httpx.Client(timeout=timeout)

    def complete(self, system: str, user: str) -> str:
        response = self._client.post(
            self._url,
            headers=self._headers,
            json={
                "model": self._model,
                "temperature": 0.2,
                "max_tokens": 600,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
            },
        )
        response.raise_for_status()
        content = response.json()["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty completion")
        return content.strip()


class LLMExplainer:
    """Asks a chat model to explain the plan; falls back to the template on any failure."""

    def __init__(self, chat: ChatProvider, fallback: Explainer | None = None) -> None:
        self._chat = chat
        self._fallback = fallback or TemplateExplainer()

    def explain(self, sql: str, plan: Plan, findings: list[Any]) -> Explanation:
        typed = [f for f in findings if isinstance(f, Finding)]
        system, user = build_prompt(sql, plan, typed)
        try:
            return Explanation(self._chat.complete(system, user), self._chat.name)
        except (httpx.HTTPError, ValueError, KeyError, IndexError) as error:
            log.warning("LLM explanation failed (%s); using the template", error)
            return self._fallback.explain(sql, plan, findings)
