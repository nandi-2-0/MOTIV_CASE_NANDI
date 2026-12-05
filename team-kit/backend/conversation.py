"""Контекст разговора внутри действующей сессии абонента."""

from .support_continuity import HotspotFacts


def reset_conversation(session):
    session.previous = ()
    session.previous_kb = ""
    session.hotspot_facts = HotspotFacts()
    session.last_charge_scope = (None, None)
    session.last_payment_scope = (None, None)
    session.shown_operations = ()
    session.diagnostic_step = ""
    session.support_facts.clear()
    session.unresolved_turns = 0
    session.pending_request = ""
    session.proposals.clear()
    session.revision += 1
