"""Post-authentication session lifecycle helpers.

These are shared by every auth mechanism (local, LDAP, OAuth, OIDC, SAML) once
a user's identity has been established, so they live here rather than in any
one provider's route module.
"""
import json
from flask import current_app, has_request_context, session, redirect, url_for, request, g
from flask_login import login_user, logout_user, current_user

from ..models.setting import Setting
from ..models.history import History


_AUTH_SESSION_KEYS = (
    'user_id',
    'github_token',
    'google_token',
    'azure_token',
    'oidc_token',
    'authentication_type',
    'remote_user',
    'github_oauthredir',
    'google_oauthredir',
    'azure_oauthredir',
    'oidc_oauthredir',
    'samlUserdata',
    'samlNameId',
    'samlSessionIndex',
    'pending_totp_user_id',
    'pending_totp_auth_method',
    'pending_totp_remember',
    'pending_totp_session_version',
    'welcome_user_id',
    'next',
)


def client_ip():
    """Client address for an audit row.

    The first address in X-Forwarded-For is the one recorded for sign-in
    history. Later proxies append their own addresses.
    """
    forwarded = request.headers.getlist('X-Forwarded-For')
    if forwarded:
        request_ip = forwarded[0].split(',')[0].strip()
    else:
        request_ip = request.remote_addr
    if not request_ip:
        return ''
    return str(request_ip).replace('\x00', '')[:255]


def browser_session_authenticated():
    """Whether ``current_user`` is backed by this browser session.

    Basic Authorization and REMOTE_USER identities are request credentials,
    not proof that the sensitive self-service session state belongs to the
    same account.
    """
    if not current_user.is_authenticated:
        return False
    if getattr(g, '_request_loader_authenticated', False):
        return False
    return str(session.get('_user_id') or '') == str(current_user.get_id())


def record_user_event(msg, username, created_by, source_ip=None, **fields):
    """Record a user or role change.

    The activity message stays the action. The client address is stored on
    the row and shown in the detail table, not in the message text.
    """
    if source_ip is None:
        source_ip = client_ip() if has_request_context() else ''
    else:
        source_ip = str(source_ip).replace('\x00', '')[:255]
    detail = {'username': username, 'ip_address': source_ip}
    detail.update({
        key: value for key, value in fields.items() if value is not None
    })
    current_app.logger.info(
        '%s from %s', msg, source_ip or 'unknown')
    History(
        msg=msg[:256],
        detail=json.dumps(detail),
        created_by=created_by,
    ).add()


def record_two_factor_change(username, enabled, created_by=None):
    """Record a two-factor enrollment or removal, including the client address."""
    source_ip = client_ip()
    if not created_by:
        if getattr(current_user, 'is_authenticated', False):
            created_by = current_user.username
        else:
            created_by = username
    History(
        msg='Two factor authentication {0} for user {1} from {2}'.format(
            'enabled' if enabled else 'disabled',
            username,
            source_ip or 'unknown'),
        detail=json.dumps({
            'username': username,
            'ip_address': source_ip,
        }),
        created_by=created_by,
    ).add()


def record_otp_login_failure(username, authenticator, attempts, limit,
                             locked_until=None, lock_minutes=None):
    """Record one rejected login-form code, including its place in the limit.

    The history row stays searchable as ``User {username} authentication``.
    The counter makes each attempt distinct. The row that reaches the limit
    also carries the automatic unlock time.
    """
    from ..lib.password_login import format_unlock_time

    request_ip = client_ip()
    counter = 'attempt {0} of {1}'.format(attempts, limit)
    unlock = format_unlock_time(locked_until) if locked_until else None
    if unlock and lock_minutes:
        length = _lock_length(lock_minutes)
        summary = '{0}, locked for {1} until {2}'.format(counter, length, unlock)
    elif unlock:
        summary = '{0}, locked until {1}'.format(counter, unlock)
    else:
        summary = counter
    current_app.logger.warning(
        "User {} failed to authenticate via {} from {} on /login ({}).".format(
            username, authenticator, request_ip, summary))
    History(
        msg='User {} authentication failed ({})'.format(username, summary)[:256],
        detail=json.dumps({
            'username': username,
            'authenticator': authenticator,
            'ip_address': request_ip,
            'success': 0,
            'attempt': attempts,
            'attempt_limit': limit,
            'locked_until': unlock,
            'path': '/login',
        }),
        created_by='System',
    ).add()


def _lock_length(minutes):
    minutes = int(minutes)
    if minutes % (24 * 60) == 0 and minutes >= 24 * 60:
        days = minutes // (24 * 60)
        return '{0} day{1}'.format(days, '' if days == 1 else 's')
    if minutes % 60 == 0 and minutes >= 60:
        hours = minutes // 60
        return '{0} hour{1}'.format(hours, '' if hours == 1 else 's')
    return '{0} minute{1}'.format(minutes, '' if minutes == 1 else 's')


def signin_history(username, authenticator, success):
    request_ip = client_ip()

    # Write log
    if success:
        str_success = 'succeeded'
        current_app.logger.info(
            "User {} authenticated successfully via {} from {}".format(
                username, authenticator, request_ip))
    else:
        str_success = 'failed'
        current_app.logger.warning(
            "User {} failed to authenticate via {} from {}".format(
                username, authenticator, request_ip))

    # Write history
    History(msg='User {} authentication {}'.format(username, str_success),
            detail=json.dumps({
                'username': username,
                'authenticator': authenticator,
                'ip_address': request_ip,
                'success': 1 if success else 0
            }),
            created_by='System').add()


# Prepare user to enter /welcome screen, otherwise they won't have permission to do so
def prepare_welcome_user(user_id):
    logout_user()
    session.pop('authentication_type', None)
    session['welcome_user_id'] = user_id


# Handle user login, write history and, if set, handle showing the register_otp QR code.
# if Setting for OTP on first login is enabled, and OTP field is also enabled,
# but user isn't using it yet, enable OTP, get QR code and display it, logging the user out.
def authenticate_user(user, authenticator, remember=False):
    # ``remember`` is ignored. Remember-me cookies authenticate with no
    # password once SECRET_KEY is known, and this deployment's session
    # timeout is what limits a browser login.
    del remember
    login_user(user, remember=False)
    # Do not keep using the anonymous/pre-authentication server-side session
    # after the user's identity has changed. Besides preventing session
    # fixation, this gives the authenticated session its own fresh expiry
    # instead of inheriting the lifetime of a login page that may have been
    # open for a long time.
    current_app.session_interface.regenerate(session)
    session['session_version'] = user.session_version or 0
    if authenticator in ('LOCAL', 'LDAP'):
        session['authentication_type'] = authenticator
    session.permanent = True
    session.modified = True
    signin_history(user.username, authenticator, True)
    if Setting().get('otp_force') and Setting().get('otp_field_enabled') and not user.otp_secret \
            and session['authentication_type'] not in ['OAuth']:
        user.update_profile(enable_otp=True)
        record_two_factor_change(user.username, True)
        user_id = current_user.id
        prepare_welcome_user(user_id)
        return redirect(url_for('index.welcome'))
    return redirect(url_for('index.login'))


def clear_session():
    """Remove authentication state without discarding unrelated session data.

    Flask-Login owns its internal session keys, so let ``logout_user`` clear
    those and set the remember-cookie cleanup marker. Authlib state keys are
    dynamic and therefore need prefix-based removal.
    """
    for key in _AUTH_SESSION_KEYS:
        session.pop(key, None)
    for key in tuple(session):
        if key.startswith('_state_'):
            session.pop(key, None)
    logout_user()
