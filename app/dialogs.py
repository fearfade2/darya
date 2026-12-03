"""Conversation namespaces. The Telegram peer and individual group author stay distinct."""
import asyncio
import time
from contextlib import contextmanager
from contextvars import ContextVar

# (Telegram chat, group author or 0 for private chat, context generation)
current_dialog = ContextVar('darya_dialog', default=None)
direct_model_request = ContextVar('direct_model_request', default=None)


@contextmanager
def measure_request(store, column):
    trace = direct_model_request.get()
    if not trace or trace[2] is not asyncio.current_task():
        yield
        return
    if column not in ('model_ms', 'reserve_ms', 'telegram_ms'):
        raise ValueError('Unknown timing column')
    start = time.monotonic()
    try:
        yield
    finally:
        elapsed = (time.monotonic() - start) * 1000
        store.execute(f"UPDATE direct_requests SET {column}=COALESCE({column},0)+? WHERE chat_id=? AND batch_id=?",
                      (elapsed, *trace[:2]))
