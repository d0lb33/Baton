"""Correlate one-shot Hx service requests on an authorized mailbox session."""
from dataclasses import dataclass
from typing import Callable

from . import MailError, hx_frames

# Limit the transport to single-reply operations understood by the mail client.
_FAMILIES = {"4.30": {"sync"}, "6.55": {"fetch"}, "26.16": {"sync"}, "2.32": {"sync"}, "2.19": {"sync"}, "4.50": {"sync"},
             "13.31": {"sync", "fetch"}, "32.36": {"search"}, "2.34": {"sync"}, "4.45": {"sync"}, "2.6": {"sync"},
             "2.26": {"sync"}, "2.28": {"sync"}, "0.34": {"sync"}, "0.41": {"sync"},
             "26.22": {"sync"}, "26.23": {"sync"}}


def _root(document):
    fields = hx_frames._fields(document)
    root = next(fields)[0]
    for _ in fields:
        pass
    return root


@dataclass(frozen=True, repr=False)
class InitialReply:
    """One received frame with the provider's expected, in-memory correlation fields."""
    expected: dict
    frame: bytes
    operation: str | None = None


def validated_reply(frame, expected, operation, accept):
    """Do not consume any application data until the full response checks out."""
    try:
        reply, result = hx_frames.split(frame, allow_empty=True)
        if hx_frames.correlation(reply) != expected:
            raise MailError("Hx reply did not match the request.", code="hx_reply_mismatch")
        status = hx_frames.service_status(reply)
        if status == 16:
            raise MailError("Device policy compliance required.", code="hx_policy_required")
        if status != 0 or accept(reply) is not True:
            raise MailError("Hx service did not confirm success.", code="hx_service_error")
        root = _root(result)
        if operation is not None and root != operation:
            raise MailError("Unexpected Hx operation in reply.", code="hx_reply_mismatch")
        return result
    except (TypeError, ValueError, KeyError, StopIteration):
        raise MailError("Invalid Hx response frame.", code="invalid_hx_frame") from None


class HxChannel:
    """Adapter for HxClient. The owner supplies session setup and status validation.

    envelope(root) must create a fresh envelope. post(frame) must make exactly
    one authenticated exchange. accept(reply_envelope) must explicitly confirm
    success using session-specific status rules. No fallback or automatic retry.
    """
    def __init__(self, *, envelope: Callable[[str], bytes], post: Callable[[bytes], bytes],
                 accept: Callable[[bytes], bool], allow_submit=False):
        if not all(callable(f) for f in (envelope, post, accept)):
            raise ValueError("Hx session callbacks required")
        self._envelope = envelope
        self._post = post
        self._accept = accept
        self._used = set()
        self._allow_submit = allow_submit is True

    def initial_reply(self, received: InitialReply):
        """Validate a provider's initial response without posting any requests."""
        try:
            expected = received.expected
            number = expected[hx_frames.REQUEST_ID]
            if type(number) is not int or number in self._used:
                raise MailError("Invalid or reused Hx request envelope.", code="invalid_hx_envelope")
            self._used.add(number)
            return validated_reply(received.frame, expected, received.operation, self._accept)
        except (ValueError, KeyError, TypeError, StopIteration):
            raise MailError("Invalid initial Hx service frame.", code="invalid_hx_frame") from None

    def __call__(self, application: bytes) -> bytes:
        try:
            operation = _root(application)
            families = _FAMILIES.get(operation)
            if operation == "1.62" and self._allow_submit:
                families = {"sync"}
            if not families:
                raise MailError("Unsupported Hx operation.", code="unsupported_hx_operation")
            envelope = self._envelope(operation)
            key = hx_frames.correlation(envelope)
            number = key[hx_frames.REQUEST_ID]
            if key[hx_frames.FAMILY] not in families or number in self._used:
                raise MailError("Invalid or reused Hx request envelope.", code="invalid_hx_envelope")
            frame = hx_frames.request(envelope, application)
            self._used.add(number)
            return validated_reply(self._post(frame), key, operation, self._accept)
        except MailError:
            raise
        except (ValueError, StopIteration):
            raise MailError("Invalid Hx service frame.", code="invalid_hx_frame") from None
        except Exception:
            raise MailError("Hx channel request failed.", code="hx_channel_error") from None
