from __future__ import annotations


class AutomationError(Exception):
    """Base class for errors the API turns into a clean message."""


class DefinitionError(AutomationError):
    """A workflow definition or a run request is not valid. `.messages` lists every problem found."""

    def __init__(self, messages: list[str] | str) -> None:
        self.messages = [messages] if isinstance(messages, str) else list(messages)
        super().__init__("; ".join(self.messages))


class LimitError(AutomationError):
    """Too many active runs for this person, or too large a request."""


class NotFound(AutomationError):
    """No such execution or task (or it belongs to someone else: the two are indistinguishable on purpose)."""


def next_step(reason: str) -> str:
    """One sentence on how to fix a failed build, from failure_help (root). Empty if that module is not importable."""
    try:
        import failure_help
        return failure_help.next_step(reason)
    except Exception:  # noqa: BLE001 - help text must never hide the real error
        return ""
