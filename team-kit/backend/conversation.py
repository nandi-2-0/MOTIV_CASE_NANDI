"""Контекст разговора внутри действующей сессии абонента."""

from .agent_core.contracts import Dialogue
from .support_continuity import HotspotFacts


def reset_conversation(session):
    session.dialogue = Dialogue()
    session.previous = ()
    session.previous_kb = ""
    session.roaming_destination = ""
    session.recent_turns.clear()
    session.hotspot_facts = HotspotFacts()
    session.last_charge_scope = (None, None)
    session.last_payment_scope = (None, None)
    session.pending_payment_verification = False
    session.shown_operations = ()
    session.shown_service_ids = ()
    session.diagnostic_step = ""
    session.diagnostic_reason = None
    session.last_handoff_summary = ""
    session.support_facts.clear()
    session.unresolved_turns = 0
    session.pending_request = ""
    session.proposals.clear()
    session.revision += 1
