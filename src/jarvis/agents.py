"""Rejestr agentów, którym Jarvis może zlecić pracę."""

from __future__ import annotations

from dataclasses import dataclass

from jarvis.tasks.model import DEFAULT_AGENT


@dataclass(frozen=True)
class Agent:
    """Agent: nazwa (pole `agent` zadania) i opis możliwości dla modelu."""

    name: str
    description: str


AGENTS: dict[str, Agent] = {
    agent.name: agent
    for agent in (
        Agent(
            DEFAULT_AGENT,
            "programowanie w repozytorium z FRIDAY_WORKDIR: nowe funkcje, poprawki błędów, "
            "testy i dokumentacja",
        ),
    )
}


def describe_agents() -> str:
    """Lista agentów z możliwościami, po jednym w linii."""
    return "\n".join(f"- {agent.name}: {agent.description}" for agent in AGENTS.values())
