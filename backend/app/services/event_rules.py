"""Pure transition rules, independently testable without a database."""

TRANSITIONS = {
    "activate": ("pending", "active"),
    "request-close": ("active", "closing"),
    "close": ("closing", "closed"),
}


def next_status(current: str, action: str) -> str:
    if action == "invalidate":
        if current in {"pending", "active", "closing"}:
            return "invalid"
        raise ValueError("Terminal events cannot be invalidated")
    if action not in TRANSITIONS:
        raise ValueError("Unknown event action")
    required, target = TRANSITIONS[action]
    if current != required:
        raise ValueError("Illegal event status transition")
    return target
