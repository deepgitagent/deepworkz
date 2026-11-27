"""Thin Claude wrapper. Degrades gracefully when no API key is set."""
import os
import json
import re

MODEL = os.environ.get("FINANCE_MODEL", "claude-sonnet-5")


def have_llm():
    return bool(os.environ.get("ANTHROPIC_API_KEY"))


def _client():
    from anthropic import Anthropic
    return Anthropic()


def complete_json(system, user, max_tokens=4000):
    """Call Claude and parse a JSON object/array from the reply. Returns None if unavailable."""
    if not have_llm():
        return None
    client = _client()
    msg = client.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    text = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text")
    return _extract_json(text)


def complete_text(system, user, max_tokens=1500):
    if not have_llm():
        return None
    client = _client()
    msg = client.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()


def _extract_json(text):
    """Pull the first JSON array/object out of a model reply."""
    if not text:
        return None
    # strip code fences
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    # fallback: find the outermost [...] or {...}
    for open_c, close_c in (("[", "]"), ("{", "}")):
        s, e = text.find(open_c), text.rfind(close_c)
        if s != -1 and e != -1 and e > s:
            try:
                return json.loads(text[s : e + 1])
            except Exception:
                continue
    return None
