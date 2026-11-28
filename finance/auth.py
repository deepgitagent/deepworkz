"""Lightweight profile auth. Each profile has its own database file, so profiles can't
see each other's data. PINs are stored hashed in profiles.json (local, git-ignored).

Note: this is simple home-use privacy (SHA-256 PIN), not bank-grade security.
"""
import os
import re
import json
import hashlib

_BASE = os.path.dirname(os.path.dirname(__file__))
PROFILES_FILE = os.path.join(_BASE, "profiles.json")
_LEGACY_DB = os.path.join(_BASE, "finance.db")


def _load():
    if os.path.exists(PROFILES_FILE):
        with open(PROFILES_FILE) as f:
            return json.load(f)
    # bootstrap: adopt any existing finance.db as the first profile ("Sankhadeep")
    data = {"profiles": {}}
    if os.path.exists(_LEGACY_DB):
        data["profiles"]["sankhadeep"] = {"name": "Sankhadeep", "pin": None, "db": "finance.db"}
    _save(data)
    return data


def _save(data):
    with open(PROFILES_FILE, "w") as f:
        json.dump(data, f, indent=2)


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") or "profile"


def _hash(pin):
    return hashlib.sha256(str(pin).encode()).hexdigest()


def list_profiles():
    """{slug: {name, has_pin}}"""
    return {s: {"name": p["name"], "has_pin": bool(p.get("pin"))}
            for s, p in _load()["profiles"].items()}


def db_path_for(slug):
    p = _load()["profiles"].get(slug)
    fname = p["db"] if p else f"finance_{slug}.db"
    return os.path.join(_BASE, fname)


def has_pin(slug):
    p = _load()["profiles"].get(slug)
    return bool(p and p.get("pin"))


def verify(slug, pin):
    p = _load()["profiles"].get(slug)
    return bool(p and p.get("pin") == _hash(pin))


def set_pin(slug, pin):
    data = _load()
    if slug in data["profiles"]:
        data["profiles"][slug]["pin"] = _hash(pin)
        _save(data)


def create_profile(name, pin):
    """Create a NEW profile with its own fresh database. Returns slug, or None if it exists."""
    data = _load()
    slug = _slug(name)
    if slug in data["profiles"]:
        return None
    data["profiles"][slug] = {"name": name, "pin": _hash(pin), "db": f"finance_{slug}.db"}
    _save(data)
    return slug
