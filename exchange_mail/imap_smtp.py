"""Single-attempt SMTP submission. Approval and send reservations live in the caller."""
from contextlib import suppress
import smtplib
import ssl

import certifi

from . import MailError, imap_providers


def _rejected():
    return MailError("The SMTP server did not accept the message. The draft was retained.", code="send_rejected")


def submit(snapshot, password, *, provider="yahoo", before_data=None):
    """Accept all envelope recipients before DATA. Never retry a partial transaction."""
    if not snapshot.recipients or not snapshot.data or not snapshot.sender:
        raise _rejected()
    service = imap_providers.get(provider)
    smtp = None
    started = False
    try:
        context = ssl.create_default_context(cafile=certifi.where())
        smtp = smtplib.SMTP_SSL(service.smtp_host, service.smtp_port, context=context, timeout=30)
        smtp.set_debuglevel(0)
        smtp.login(snapshot.sender, password)
        if smtp.mail(snapshot.sender)[0] != 250:
            raise _rejected()
        for address in snapshot.recipients:
            if smtp.rcpt(address)[0] not in (250, 251, 252):
                # Closing the session before DATA also abandons accepted RCPTs.
                raise _rejected()
        # A slow TLS handshake or long RCPT list may outlive a managed grant.
        if before_data:
            before_data()
        started = True
        status, _ = smtp.data(snapshot.data)
        if 400 <= status < 600:
            raise _rejected()
        if status != 250:  # A malformed final reply cannot prove non-delivery.
            raise smtplib.SMTPException()
    except smtplib.SMTPDataError:
        raise _rejected() from None
    except (OSError, EOFError, ValueError, smtplib.SMTPException):
        if started:
            raise MailError("Submission outcome unknown. Check Sent before doing anything else.",
                            code="send_unconfirmed") from None
        raise _rejected() from None
    finally:
        if smtp is not None:
            # Never convert acceptance into a failure if the peer closes after its final 250.
            with suppress(OSError, smtplib.SMTPException):
                smtp.close()
