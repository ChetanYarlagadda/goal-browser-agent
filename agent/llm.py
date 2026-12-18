"""Ollama chat with a JSON schema, plus a scripted policy for tests."""
from __future__ import annotations

import json
import os

import httpx

OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
MODEL = os.getenv("AGENT_MODEL", "qwen3:4b")
NUM_CTX = int(os.getenv("AGENT_NUM_CTX", "8192"))


class OllamaLLM:
    def __init__(self, model: str = MODEL) -> None:
        self.model = model
        self._think_flag = True         # dropped on first refusal by a model without thinking

    def json(self, system: str, user: str, schema: dict) -> dict:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "format": schema,
            # num_ctx is always set: Ollama's default can ask for more memory than the machine has.
            "options": {"num_ctx": NUM_CTX, "temperature": 0},
        }
        if self._think_flag:
            body["think"] = False
        r = httpx.post(f"{OLLAMA_URL}/api/chat", json=body, timeout=300)
        if r.status_code == 400 and self._think_flag:
            self._think_flag = False
            return self.json(system, user, schema)
        r.raise_for_status()
        content = r.json()["message"]["content"].rsplit("</think>", 1)[-1]
        return json.loads(content)


class ScriptedLLM:
    """Replays a fixed list of actions, then says done. The verifier always agrees.
    Lets the loop, the guard and the browser be tested without a model."""

    def __init__(self, actions: list[dict], answer: str = "done") -> None:
        self.actions = list(actions)
        self.answer = answer

    def json(self, system: str, user: str, schema: dict) -> dict:
        if "achieved" in schema["properties"]:
            return {"evidence": "scripted", "achieved": True, "missing": ""}
        if self.actions:
            return self.actions.pop(0)
        return {"thought": "finished", "action": "done", "text": self.answer}
