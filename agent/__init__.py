"""AI-buddy agent. Importing does not connect to the database or call models."""

from agent.service import Agent, answer

__all__ = ["Agent", "answer"]
