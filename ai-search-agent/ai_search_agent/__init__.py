"""Minimal AI web search agent built on the Serqo Search API.

Flow: question -> Serqo Google web search -> trimmed title/url/snippet context
-> optional OpenAI-compatible LLM answer with numbered citations.

All HTTP is implemented with the Python standard library. See ``cli.py`` for
the command-line entry point.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
