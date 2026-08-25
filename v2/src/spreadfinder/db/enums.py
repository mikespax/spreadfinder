from enum import StrEnum


class EarningsSession(StrEnum):
    BMO = "bmo"
    AMC = "amc"
    DURING_MARKET = "during_market"
    UNKNOWN = "unknown"


class ConfirmationClass(StrEnum):
    OFFICIAL = "official"
    VENDOR_CONFIRMED = "vendor_confirmed"
    CORROBORATED = "corroborated"
    ESTIMATED = "estimated"
    CONFLICT = "conflict"
    UNKNOWN = "unknown"


class EligibilityState(StrEnum):
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    INVALIDATED = "invalidated"


class OptionType(StrEnum):
    PUT = "put"
    CALL = "call"


class SpreadSide(StrEnum):
    BULL_PUT = "bull_put"
    BEAR_CALL = "bear_call"


class FeedType(StrEnum):
    REALTIME = "realtime"
    DELAYED = "delayed"
    INDICATIVE = "indicative"
    HISTORICAL = "historical"
    FIXTURE = "fixture"
    UNKNOWN = "unknown"


class JobState(StrEnum):
    PENDING = "pending"
    LEASED = "leased"
    COMPLETED = "completed"
    RETRY = "retry"
    TERMINAL_FAILED = "terminal_failed"


class SignalState(StrEnum):
    SELECTED = "selected"
    INVALIDATED = "invalidated"
    ORDER_INTENT_CREATED = "order_intent_created"


class OrderDesiredState(StrEnum):
    WORKING = "working"
    CANCEL = "cancel"
    TERMINAL = "terminal"


class PositionState(StrEnum):
    OPENING = "opening"
    OPEN = "open"
    CLOSING = "closing"
    CLOSED = "closed"
    EXPIRED = "expired"
    ASSIGNED = "assigned"
    UNRECONCILED = "unreconciled"
