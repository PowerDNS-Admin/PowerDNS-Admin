"""Shared-secret policy for time-based one-time codes.

pyotp 2.12 enforces the NIST SP 800-63B-4 minimum of 112 bits for the
decoded secret when a handler is constructed. Enrollments stored before
that release are 80 bits (16 base32 characters) because this application
generated them that way, so strict construction would lock every
enrolled user out after the upgrade. Verification therefore uses the
documented ``min_secret_length_bits`` subclass hook with a floor at the
size this application used to generate, while every write path must
satisfy strict construction so no new non-compliant secret enters the
system.
"""

import base64

import pyotp

# Width of ``User.otp_secret``. Longer secrets would be truncated on
# storage and silently break the enrollment they were meant to create.
OTP_SECRET_MAX_LENGTH = 64


def decoded_secret_bits(secret):
    """Decoded bit length of a base32 secret, or ``None`` when malformed."""
    if not secret:
        return None
    padded = secret
    missing_padding = len(padded) % 8
    if missing_padding:
        padded += '=' * (8 - missing_padding)
    try:
        return len(base64.b32decode(padded, casefold=True)) * 8
    except ValueError:
        return None


def secret_is_legacy_length(secret):
    """Return whether an enrolled secret sits below the strict bit floor.

    Empty and malformed values are not legacy enrollments, so they do not
    count here. The floor comes from pyotp itself rather than a copy of
    the number, in case a future release raises it again.
    """
    bits = decoded_secret_bits(secret)
    return bits is not None and bits < pyotp.OTP.min_secret_length_bits


class LegacyTOTP(pyotp.TOTP):
    """TOTP handler that still accepts already-enrolled legacy secrets.

    pyotp documents ``min_secret_length_bits`` as the subclass extension
    point for the decoded-secret floor. Eighty bits is the size this
    application generated before pyotp 2.12 (16 base32 characters), so
    every enrollment it ever produced keeps verifying. Anything weaker —
    which the application never generated — fails closed instead of
    being accepted indefinitely. Write paths never use this class, so
    the leniency cannot produce new weak enrollments.
    """

    min_secret_length_bits = 80


def secret_meets_enrollment_policy(secret):
    """Return whether strict pyotp accepts the secret for new enrollment.

    Construction validates both the base32 encoding and the NIST 112-bit
    decoded-length floor, which is exactly the policy for secrets written
    from now on. ``binascii.Error`` subclasses ``ValueError``, so one
    except clause covers malformed input as well. Secrets must also fit
    the storage column or a later write would truncate them.
    """
    if not secret or len(secret) > OTP_SECRET_MAX_LENGTH:
        return False
    try:
        pyotp.TOTP(secret)
    except ValueError:
        return False
    return True
