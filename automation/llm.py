"""The model call the planner uses, built the same way the rest of NitoCAD calls DeepSeek (OpenAI-compatible client, JSON mode)."""
from __future__ import annotations

from typing import Any


def deepseek_llm(settings: Any, client: Any = None):
    """-> llm(system, user) -> str. `client` can be passed in (tests); otherwise one is made from the server's settings on first use."""
    state = {"client": client}

    def llm(system: str, user: str) -> str:
        if state["client"] is None:
            from openai import OpenAI
            state["client"] = OpenAI(api_key=settings.DEEPSEEK_API_KEY, base_url=settings.DEEPSEEK_BASE_URL,
                                     timeout=float(settings.DEEPSEEK_TIMEOUT_SECONDS) * 3)
        model = getattr(settings, "AUTOMATION_PLANNER_MODEL", None) or settings.DEEPSEEK_DEFAULT_MODEL
        resp = state["client"].chat.completions.create(
            model=model, messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.0, response_format={"type": "json_object"}, extra_body={"thinking": {"type": "disabled"}})
        return (resp.choices[0].message.content or "").strip()
    return llm
