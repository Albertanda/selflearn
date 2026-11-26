"""Opt-in request accounting used only by subject indexing jobs."""
from contextlib import contextmanager
from contextvars import ContextVar

_REQUEST_METER = ContextVar("subject_index_request_meter", default=None)


@contextmanager
def request_meter_scope(meter):
    token = _REQUEST_METER.set(meter)
    try:
        yield
    finally:
        _REQUEST_METER.reset(token)


def current_request_meter():
    return _REQUEST_METER.get()


async def post_embedding(client, url, **kwargs):
    meter = current_request_meter()
    if meter is None:
        return await client.post(url, **kwargs)
    with meter.attempt(kwargs.get("json") or {}, kind="embedding") as attempt:
        attempt.mark_sent()
        response = await client.post(url, **kwargs)
        try:
            data = response.json()
        except ValueError:
            data = {}
        attempt.settle(data, success=response.status_code < 400)
        return response


def post_parser_file(client, url, **kwargs):
    """Count file submissions independently of polling and archive downloads."""
    meter = current_request_meter()
    if meter is None:
        return client.post(url, **kwargs)
    with meter.attempt({}, kind="file") as attempt:
        attempt.mark_sent()
        response = client.post(url, **kwargs)
        attempt.settle({}, success=response.status_code < 400)
        return response
