"""Core CRM — общий скелет AI-native CRM.

Слои и их зависимости объявлены в ``pyproject.toml`` (``[tool.importlinter]``):
``api`` → ``adapters`` → ``app`` → ``domain``. Домен не знает ничего о том, что
снаружи, включая pydantic.
"""

__all__ = ["__version__"]

__version__ = "0.6.0"
