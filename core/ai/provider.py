"""LLM provider abstraction.

AI_PROVIDER=gemini (default)  -> Google Gemini generateContent REST API (GEMINI_API_KEY, GEMINI_MODEL)
AI_PROVIDER=openai_compat     -> any OpenAI-compatible chat API, e.g. xAI Grok (AI_API_KEY, AI_MODEL, AI_BASE_URL)

Only the standard library is used (urllib), so the serverless bundle stays small. Keys are read from the
environment on the server and never reach the browser.

Internal message format (provider-neutral):
  {"role": "user", "text": str}
  {"role": "assistant", "text": str, "tool_calls": [{"id", "name", "args"}], "raw": <provider content>}
  {"role": "tool", "results": [{"id", "name", "result": dict}]}
"""
import base64
import json
import logging
import os
import time
import urllib.error
import urllib.request

log = logging.getLogger("core")
TIMEOUT = 45


class AIError(Exception):
    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


# Google answers these when a model is overloaded or out of free quota; another model usually works.
RETRYABLE = {429, 500, 502, 503, 504}


class AINotConfigured(AIError):
    pass


def _post(url, body, headers):
    data = json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        log.warning("AI HTTP %s: %s", e.code, detail)
        if e.code == 429:
            raise AIError("AI xizmati band (so'rovlar limiti). Bir daqiqadan keyin urinib ko'ring", 429)
        if e.code in (500, 502, 503, 504):
            raise AIError("AI xizmati hozir band. Birozdan keyin qayta urinib ko'ring", e.code)
        raise AIError(f"AI xizmati xato qaytardi ({e.code})", e.code)
    except (urllib.error.URLError, TimeoutError) as e:
        log.warning("AI network error: %s", e)
        raise AIError("AI xizmatiga ulanib bo'lmadi")


class GeminiProvider:
    name = "gemini"

    def __init__(self):
        self.key = os.environ.get("GEMINI_API_KEY", "").strip()
        primary = os.environ.get("GEMINI_MODEL", "gemini-flash-latest").strip()
        fallbacks = os.environ.get("GEMINI_FALLBACK_MODELS", "gemini-flash-lite-latest,gemini-2.5-flash")
        self.models = list(dict.fromkeys([primary] + [m.strip() for m in fallbacks.split(",") if m.strip()]))
        self.model = self.models[0]
        self._locked = False  # once a model has answered in this request, stay on it (thought signatures)
        if not self.key:
            raise AINotConfigured("GEMINI_API_KEY sozlanmagan")

    def _url(self, model=None):
        return f"https://generativelanguage.googleapis.com/v1beta/models/{model or self.model}:generateContent"

    def _call(self, body):
        """Retry overloaded calls, then fall back to the next model (only before any model has answered)."""
        candidates = [self.model] if self._locked else self.models[self.models.index(self.model):]
        last = None
        for model in candidates:
            for attempt in range(2):
                try:
                    data = _post(self._url(model), body, {"x-goog-api-key": self.key})
                    if model != self.model:
                        log.warning("AI fallback: %s -> %s", self.model, model)
                    self.model, self._locked = model, True
                    return data
                except AIError as e:
                    last = e
                    if e.status == 404 and len(candidates) > 1:
                        break  # model name retired: try the next one
                    if e.status not in RETRYABLE:
                        raise
                    if e.status == 429:
                        break  # quota is per model: go straight to the next one
                    time.sleep(1.5 * (attempt + 1))
        raise last

    def _contents(self, messages):
        out = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "parts": [{"text": m["text"]}]})
            elif m["role"] == "assistant":
                # Echo the model's own content verbatim so thought signatures are preserved.
                out.append(m.get("raw") or {"role": "model", "parts": [{"text": m.get("text", "")}]})
            elif m["role"] == "tool":
                parts = []
                for r in m["results"]:
                    fr = {"name": r["name"], "response": {"result": r["result"]}}
                    if r.get("id"):
                        fr["id"] = r["id"]
                    parts.append({"functionResponse": fr})
                out.append({"role": "user", "parts": parts})
        return out

    def chat(self, system, messages, tools):
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": self._contents(messages),
            "generationConfig": {"maxOutputTokens": 1200},
        }
        if tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t["description"], "parameters": t["parameters"]} for t in tools]}]
        data = self._call(body)
        cands = data.get("candidates") or []
        if not cands:
            raise AIError("AI javob bermadi")
        content = cands[0].get("content") or {"role": "model", "parts": []}
        content.setdefault("role", "model")
        text, calls = [], []
        for i, part in enumerate(content.get("parts", [])):
            if part.get("thought"):
                continue
            if "text" in part:
                text.append(part["text"])
            if "functionCall" in part:
                fc = part["functionCall"]
                calls.append({"id": fc.get("id") or f"call_{i}", "name": fc.get("name"), "args": fc.get("args") or {}})
        return {"role": "assistant", "text": "".join(text).strip(), "tool_calls": calls, "raw": content}

    def extract_json(self, prompt, image_bytes, mime, schema):
        body = {
            "contents": [{"role": "user", "parts": [
                {"inlineData": {"mimeType": mime, "data": base64.b64encode(image_bytes).decode()}},
                {"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema,
                                 "maxOutputTokens": 4000},
        }
        data = self._call(body)
        try:
            parts = data["candidates"][0]["content"]["parts"]
            txt = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            return json.loads(txt)
        except (KeyError, IndexError, ValueError):
            raise AIError("Rasmdan ma'lumot o'qib bo'lmadi")


class OpenAICompatProvider:
    """xAI Grok and other OpenAI-compatible APIs."""
    name = "openai_compat"

    def __init__(self):
        self.key = os.environ.get("AI_API_KEY", "").strip()
        self.model = os.environ.get("AI_MODEL", "grok-4.3").strip()
        self.base = os.environ.get("AI_BASE_URL", "https://api.x.ai/v1").rstrip("/")
        if not self.key:
            raise AINotConfigured("AI_API_KEY sozlanmagan")

    def _messages(self, system, messages):
        out = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["text"]})
            elif m["role"] == "assistant":
                msg = {"role": "assistant", "content": m.get("text") or ""}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                          "function": {"name": c["name"], "arguments": json.dumps(c["args"])}}
                                         for c in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                for r in m["results"]:
                    out.append({"role": "tool", "tool_call_id": r["id"], "content": json.dumps(r["result"])})
        return out

    def chat(self, system, messages, tools):
        body = {"model": self.model, "messages": self._messages(system, messages), "max_tokens": 1200}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        data = _post(f"{self.base}/chat/completions", body, {"Authorization": f"Bearer {self.key}"})
        try:
            msg = data["choices"][0]["message"]
        except (KeyError, IndexError):
            raise AIError("AI javob bermadi")
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"].get("arguments") or "{}")
            except ValueError:
                args = {}
            calls.append({"id": c["id"], "name": c["function"]["name"], "args": args})
        return {"role": "assistant", "text": (msg.get("content") or "").strip(), "tool_calls": calls}

    def extract_json(self, prompt, image_bytes, mime, schema):
        uri = f"data:{mime};base64,{base64.b64encode(image_bytes).decode()}"
        body = {"model": self.model, "response_format": {"type": "json_object"}, "max_tokens": 4000,
                "messages": [{"role": "user", "content": [
                    {"type": "image_url", "image_url": {"url": uri}},
                    {"type": "text", "text": prompt + "\nReturn only JSON matching this schema: " + json.dumps(schema)}]}]}
        data = _post(f"{self.base}/chat/completions", body, {"Authorization": f"Bearer {self.key}"})
        try:
            return json.loads(data["choices"][0]["message"]["content"])
        except (KeyError, IndexError, ValueError, TypeError):
            raise AIError("Rasmdan ma'lumot o'qib bo'lmadi")


def get_provider():
    name = os.environ.get("AI_PROVIDER", "gemini").strip().lower()
    if name in ("none", "off", ""):
        raise AINotConfigured("AI o'chirilgan")
    if name == "openai_compat":
        return OpenAICompatProvider()
    return GeminiProvider()


def is_configured():
    try:
        get_provider()
        return True
    except AINotConfigured:
        return False
