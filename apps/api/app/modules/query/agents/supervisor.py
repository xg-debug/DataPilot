from __future__ import annotations

from app.modules.query.agents.intent_agent import IntentPacket


class Supervisor:
    """Route normalized IntentPacket to the appropriate domain specialist agent."""

    @staticmethod
    def route(intent: IntentPacket) -> str:
        if intent.intent_type in {"attribution", "deep_analysis"}:
            return "AnalysisAgent"
        return "QueryAgent"
