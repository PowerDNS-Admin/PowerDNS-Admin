import re

import pyotp

from powerdnsadmin.models.base import db
from powerdnsadmin.models.history import History
from powerdnsadmin.models.setting import Setting
from powerdnsadmin.models.user import User


def csrf_token(response):
    match = re.search(
        rb'name="_csrf_token" value="([^"]+)"',
        response.data,
    )
    assert match is not None
    return match.group(1).decode('utf-8')


def login(client, app):
    page = client.get('/login')
    response = client.post(
        '/login',
        data={
            'username': app.config['TEST_ADMIN_USER'],
            'password': app.config['TEST_ADMIN_PASSWORD'],
            'auth_method': 'LOCAL',
            '_csrf_token': csrf_token(page),
        },
    )
    assert response.status_code == 302
    return response


def clear_otp(app, username):
    with app.app_context():
        account = User.query.filter_by(username=username).one()
        account.otp_secret = ''
        account.otp_pending_secret = None
        account.otp_last_used = None
        account.otp_failed_attempts = 0
        account.otp_locked_until = None
        account.otp_lockouts = 0
        db.session.commit()


def profile_otp_post(client, token, enable_otp, otp_token=None):
    data = {'enable_otp': enable_otp}
    if otp_token is not None:
        data['otp_token'] = otp_token
    return client.post(
        '/user/profile',
        json={
            'action': 'enable_otp',
            'data': data,
            '_csrf_token': token,
        },
    )


def enabled_history_count(app, username):
    return History.query.filter(
        History.msg.like(
            f'Two factor authentication enabled for user {username}%')
    ).count()


def wrong_token(secret):
    correct = pyotp.TOTP(secret).now()
    return '000000' if correct != '000000' else '000001'


def test_self_service_enrollment_is_inactive_until_confirmation(
        app, client, initial_data, test_admin_user):
    login(client, app)
    with app.app_context():
        enabled_before = enabled_history_count(app, test_admin_user)

    try:
        profile = client.get('/user/profile')
        token = csrf_token(profile)
        started = profile_otp_post(client, token, True)

        assert started.status_code == 200
        started_body = started.get_json()
        assert started_body['status'] == 'pending'
        pending_secret = started_body['otp_secret']
        assert pending_secret

        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            assert not account.otp_secret
            assert account.otp_pending_secret == pending_secret
            assert account.otp_last_used is None
            assert enabled_history_count(app, test_admin_user) == enabled_before

        enrolling = client.get('/user/profile')
        assert b'name="otp_confirmation_token"' in enrolling.data
        assert pending_secret.encode() in enrolling.data
        assert client.get('/user/qrcode').status_code == 200

        wrong = profile_otp_post(
            client, token, True, otp_token=wrong_token(pending_secret))
        assert wrong.status_code == 400
        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            assert not account.otp_secret
            assert account.otp_pending_secret == pending_secret
            assert enabled_history_count(app, test_admin_user) == enabled_before

        confirmed = profile_otp_post(
            client,
            token,
            True,
            otp_token=pyotp.TOTP(pending_secret).now(),
        )
        assert confirmed.status_code == 200
        confirmed_body = confirmed.get_json()
        assert confirmed_body['status'] == 'ok'
        assert confirmed_body['enabled'] is True

        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            assert account.otp_secret == pending_secret
            assert not account.otp_pending_secret
            assert account.otp_last_used is not None
            assert enabled_history_count(app, test_admin_user) == enabled_before + 1
        assert client.get('/user/qrcode').status_code == 404
    finally:
        clear_otp(app, test_admin_user)


def test_unconfirmed_enrollment_does_not_trigger_mfa_login(
        app, client, initial_data, test_admin_user):
    login(client, app)
    try:
        profile = client.get('/user/profile')
        started = profile_otp_post(client, csrf_token(profile), True)
        assert started.status_code == 200
        assert started.get_json()['status'] == 'pending'

        unauthenticated_client = app.test_client()
        login_page = unauthenticated_client.get('/login')
        password_response = unauthenticated_client.post(
            '/login',
            data={
                'username': app.config['TEST_ADMIN_USER'],
                'password': app.config['TEST_ADMIN_PASSWORD'],
                'auth_method': 'LOCAL',
                '_csrf_token': csrf_token(login_page),
            },
        )

        assert password_response.status_code == 302
        assert b'name="otptoken"' not in password_response.data
    finally:
        clear_otp(app, test_admin_user)


def test_pending_enrollment_can_be_cancelled_without_a_code(
        app, client, initial_data, test_admin_user):
    login(client, app)
    try:
        profile = client.get('/user/profile')
        token = csrf_token(profile)
        started = profile_otp_post(client, token, True)
        assert started.status_code == 200
        pending_secret = started.get_json()['otp_secret']

        cancelled = profile_otp_post(client, token, False)
        assert cancelled.status_code == 200
        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            assert not account.otp_secret
            assert not account.otp_pending_secret
            assert account.otp_secret != pending_secret
    finally:
        clear_otp(app, test_admin_user)


def test_stale_pending_enrollment_cannot_replace_an_active_secret(
        app, client, initial_data, test_admin_user):
    login(client, app)
    active_secret = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
    try:
        profile = client.get('/user/profile')
        token = csrf_token(profile)
        started = profile_otp_post(client, token, True)
        assert started.status_code == 200
        pending_secret = started.get_json()['otp_secret']

        # Simulates an administrator provisioning or restoring an active secret
        # after the user started self-service enrollment. Confirming the stale
        # pending secret must not silently replace that active enrollment.
        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            account.otp_secret = active_secret
            account.otp_last_used = 1
            db.session.commit()

        confirmed = profile_otp_post(
            client,
            token,
            True,
            otp_token=pyotp.TOTP(pending_secret).now(),
        )
        assert confirmed.status_code == 400
        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            assert account.otp_secret == active_secret
    finally:
        clear_otp(app, test_admin_user)


def test_active_but_unused_secret_is_not_disclosed_as_an_enrollment(
        app, client, initial_data, test_admin_user):
    login(client, app)
    active_secret = 'JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP'
    try:
        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            account.otp_secret = active_secret
            account.otp_pending_secret = None
            account.otp_last_used = None
            db.session.commit()

        profile = client.get('/user/profile')
        assert profile.status_code == 200
        assert active_secret.encode() not in profile.data
        assert client.get('/user/qrcode').status_code == 404
    finally:
        clear_otp(app, test_admin_user)


def test_forced_enrollment_is_inactive_until_welcome_confirmation(
        app, client, initial_data, test_admin_user, monkeypatch):
    current_time = 2_000_000_000
    monkeypatch.setattr(
        'powerdnsadmin.models.user.time.time', lambda: current_time)
    with app.app_context():
        Setting().set('otp_force', 'True')
        Setting().set('otp_field_enabled', 'True')
    clear_otp(app, test_admin_user)

    try:
        target = '/dashboard/v2/?from=direct-link'
        login_page = client.get(target, follow_redirects=True)
        password_response = client.post(
            '/login',
            data={
                'username': app.config['TEST_ADMIN_USER'],
                'password': app.config['TEST_ADMIN_PASSWORD'],
                'auth_method': 'LOCAL',
                '_csrf_token': csrf_token(login_page),
            },
        )
        assert password_response.status_code == 302
        assert password_response.headers['Location'].endswith('/welcome')

        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            assert not account.otp_secret
            pending_secret = account.otp_pending_secret
            assert pending_secret

        welcome = client.get('/welcome')
        assert welcome.status_code == 200
        assert pending_secret.encode() in welcome.data
        assert b'name="otptoken"' in welcome.data

        confirmed = client.post(
            '/welcome',
            data={
                'otptoken': pyotp.TOTP(pending_secret).at(current_time),
                '_csrf_token': csrf_token(welcome),
            },
        )
        assert confirmed.status_code == 302
        with app.app_context():
            account = User.query.filter_by(username=test_admin_user).one()
            assert account.otp_secret == pending_secret
            assert not account.otp_pending_secret
            assert account.otp_last_used == current_time // 30

        login_page = client.get(confirmed.headers['Location'], follow_redirects=True)
        challenge = client.post(
            '/login',
            data={
                'username': app.config['TEST_ADMIN_USER'],
                'password': app.config['TEST_ADMIN_PASSWORD'],
                'auth_method': 'LOCAL',
                '_csrf_token': csrf_token(login_page),
            },
        )
        assert challenge.status_code == 200
        assert b'name="otptoken"' in challenge.data

        completed = client.post(
            '/login',
            data={
                'otptoken': pyotp.TOTP(pending_secret).at(current_time + 30),
                '_csrf_token': csrf_token(challenge),
            },
        )
        assert completed.status_code == 302
        assert client.get(completed.headers['Location']).headers['Location'] == target
    finally:
        clear_otp(app, test_admin_user)
        with app.app_context():
            Setting().set('otp_force', 'False')
            Setting().set('otp_field_enabled', 'True')
