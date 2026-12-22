"""Dovaria AI: a live agent with per-person memory, tasks, and gates.

Free routes only. The model key comes from the environment
(OPENROUTER_API_KEY); no secret lives in this package.
"""
from .agent import DovariaAI

__all__ = ["DovariaAI"]
