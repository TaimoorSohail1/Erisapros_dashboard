"""Server-only binding between a queued decision and its atomic field writes."""
from contextvars import ContextVar
active_decision=ContextVar('active_field_decision',default=None)
