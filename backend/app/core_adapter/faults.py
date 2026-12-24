"""What can go wrong when talking to the core, and which failures are worth repeating."""


class CoreError(Exception):
    """The message is an error code. Never a reply body, which can hold a member's details."""


class TemporaryFault(CoreError):
    """Busy, unreachable or unreadable. The request may still have been processed."""


class SessionExpired(TemporaryFault):
    """Also what the core says about a token it does not know."""


class CoreUnavailable(CoreError):
    """Still failing after every retry. The outcome of the last request is unknown."""


class CoreRefused(CoreError):
    """The core understood and said no, or the reply is not what we agreed. Do not repeat."""


class PolicyNotFound(CoreRefused):
    pass


BUSY_STATUSES = (408, 429)


def fault_for(code: str, status: int) -> CoreError:
    """`faultcode` blames the client even when the server is busy, so only ErrorCode counts."""
    if code == "SESSION_EXPIRED":
        return SessionExpired(code)
    if code == "POLICY_NOT_FOUND":
        return PolicyNotFound(code)
    if code in ("INVALID_REQUEST", "NOT_FOUND"):
        return CoreRefused(code)
    if code == "SYSTEM_BUSY" or status >= 500 or status in BUSY_STATUSES:
        return TemporaryFault(code)
    return CoreRefused(code)
