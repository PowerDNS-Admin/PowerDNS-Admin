import pyotp
import pytest

from powerdnsadmin.lib.totp import (
    OTP_SECRET_MAX_LENGTH, LegacyTOTP, decoded_secret_bits,
    secret_is_legacy_length, secret_meets_enrollment_policy)

LEGACY_SECRET = 'JBSWY3DPEHPK3PXP'
COMPLIANT_SECRET = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'


def test_strict_pyotp_rejects_legacy_length_secrets():
    with pytest.raises(ValueError):
        pyotp.TOTP(LEGACY_SECRET)


def test_legacy_totp_accepts_and_verifies_short_secrets():
    totp = LegacyTOTP(LEGACY_SECRET)
    code = totp.at(2_000_000_000)
    assert len(code) == 6
    assert totp.verify(code, for_time=2_000_000_000)


def test_legacy_totp_rejects_secrets_below_the_legacy_floor():
    # Eight characters decode to 40 bits, weaker than any secret this
    # application ever generated (80 bits); verification fails closed.
    with pytest.raises(ValueError):
        LegacyTOTP('JBSWY3DP')


def test_enrollment_policy_accepts_compliant_secrets():
    assert secret_meets_enrollment_policy(COMPLIANT_SECRET)
    assert secret_meets_enrollment_policy(pyotp.random_base32())


def test_enrollment_policy_accepts_boundary_compliant_secrets():
    # 23 characters decode to exactly 112 bits, the strict pyotp floor;
    # 24 characters are 120 bits. Administrators importing enrollments
    # from other systems may legitimately carry these lengths.
    assert secret_meets_enrollment_policy('JBSWY3DPEHPK3PXPJBSWY3D')
    assert secret_meets_enrollment_policy('JBSWY3DPEHPK3PXPJBSWY3DP')


def test_legacy_totp_verifies_compliant_length_secrets():
    # Verification accepts anything at or above the 80-bit legacy floor,
    # including strictly compliant lengths.
    totp = LegacyTOTP('JBSWY3DPEHPK3PXPJBSWY3DP')
    assert totp.verify(totp.at(2_000_000_000), for_time=2_000_000_000)


def test_enrollment_policy_rejects_legacy_length_secrets():
    assert not secret_meets_enrollment_policy(LEGACY_SECRET)


def test_enrollment_policy_rejects_malformed_and_empty_secrets():
    assert not secret_meets_enrollment_policy('not valid base32 !!')
    assert not secret_meets_enrollment_policy('')
    assert not secret_meets_enrollment_policy(None)


def test_enrollment_policy_rejects_secrets_beyond_the_storage_column():
    oversized = 'A' * (OTP_SECRET_MAX_LENGTH + 1)
    assert not secret_meets_enrollment_policy(oversized)
    assert secret_meets_enrollment_policy('A' * OTP_SECRET_MAX_LENGTH)


def test_decoded_secret_bits_matches_base32_lengths():
    assert decoded_secret_bits('JBSWY3DPEHPK3PXP') == 80
    assert decoded_secret_bits('JBSWY3DPEHPK3PXPJBSWY3D') == 112
    assert decoded_secret_bits(COMPLIANT_SECRET) == 160


def test_legacy_classification_covers_the_transition_envelope():
    assert secret_is_legacy_length(LEGACY_SECRET)
    assert not secret_is_legacy_length('JBSWY3DPEHPK3PXPJBSWY3D')
    assert not secret_is_legacy_length(COMPLIANT_SECRET)


def test_legacy_classification_ignores_empty_and_malformed_secrets():
    assert not secret_is_legacy_length('')
    assert not secret_is_legacy_length(None)
    assert not secret_is_legacy_length('not valid base32 !!')
    assert decoded_secret_bits('not valid base32 !!') is None
