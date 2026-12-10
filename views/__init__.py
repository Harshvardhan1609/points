"""Streamlit page views package for ClassXP (lazy PEP 562 submodule loading)."""

from __future__ import annotations

from importlib import import_module
from typing import Any

__all__ = [
    "dashboard",
    "students",
    "points",
    "transactions",
    "leaderboard",
    "activities",
    "achievements",
    "reports",
    "settings",
]

_LAZY_SUBMODULES = frozenset(__all__) | {"auth", "categories", "common", "student_profile"}


def __getattr__(name: str) -> Any:
    if name in _LAZY_SUBMODULES:
        mod = import_module(f"views.{name}")
        globals()[name] = mod
        return mod
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
