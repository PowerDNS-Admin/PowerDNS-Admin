import base64
import datetime
import re
import string
import time

from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required
from zxcvbn import zxcvbn

from ..lib import utils
from ..lib.auth_throttle import (
    THROTTLE_MESSAGE,
    AuthenticationThrottled,
    ThrottleStoreUnavailable,
    active_retry_after,
    authentication_source,
    credentials_bounded,
    record_malformed,
)
from ..lib.password_login import (
    OTP_FAILURE_LIMIT,
    OTP_FAILURE_MESSAGE,
    clear_otp_failures,
    otp_enrollment_confirmation_blocked,
    otp_failure_state,
    otp_failures_blocked,
    otp_lock_message,
    password_login_blocked,
    register_otp_failure,
)
from ..models.base import db
from ..models.setting import Setting
from ..models.user import Anonymous, User
from ..services.email import send_account_verification
from ..services.token import confirm_token
from . import oauth as oauth_routes
from . import saml as saml_routes
from .auth_session import (
    authenticate_user,
    clear_session,
    prepare_welcome_user,
    record_otp_login_failure,
    record_two_factor_change,
    record_user_event,
    signin_history,
)
from .base import captcha, local_login_target, login_manager

index_bp = Blueprint('index',
                     __name__,
                     template_folder='templates',
                     url_prefix='/')

# The password check that opened this challenge is not renewed by the
# session idle timer. Five minutes or five wrong codes ends it.
PENDING_TOTP_SECONDS = 300
PENDING_TOTP_ATTEMPTS = OTP_FAILURE_LIMIT


@index_bp.before_request
def before_request():
    # Check if user is anonymous
    g.user = current_user
    login_manager.anonymous_user = Anonymous

    # Manage session timeout
    session.permanent = True
    current_app.permanent_session_lifetime = datetime.timedelta(minutes=int(Setting().get('session_timeout')))
    session.modified = True

    # Check site is in maintenance mode
    maintenance = Setting().get('maintenance')
    if maintenance and current_user.is_authenticated and current_user.role.name not in [
        'Administrator', 'Operator'
    ]:
        return render_template('maintenance.html')


@index_bp.route('/', methods=['GET'])
@login_required
def index():
    return redirect(url_for('dashboard.dashboard'))


@index_bp.route('/ping', methods=['GET'])
def ping():
    return make_response('ok')


@index_bp.route('/healthcheck', methods=['GET'])
def healthcheck():
    from ..lib.auth_throttle import throttle_store_ready

    if not throttle_store_ready():
        return make_response('authentication throttling unavailable\n', 503)
    return make_response('ok')


def _throttle_login(saml_enabled, retry_after):
    response = make_response(render_template(
        'login.html',
        saml_enabled=saml_enabled,
        error=THROTTLE_MESSAGE,
    ), 429)
    response.headers['Retry-After'] = str(max(1, int(retry_after)))
    response.headers['Cache-Control'] = 'no-store'
    return response


@index_bp.route('/login', methods=['GET', 'POST'])
def login():
    SAML_ENABLED = current_app.config.get('SAML_ENABLED', False)

    if g.user is not None and current_user.is_authenticated:
        target = local_login_target(session.pop('next', None))
        return redirect(target or url_for('dashboard.dashboard'))

    # Flask allows HEAD on a GET route. HEAD must render the page, not fall
    # through the POST branch or return nothing.
    reading = request.method in ('GET', 'HEAD')

    # Restarting is navigation, never a submission: a POST must not wipe the
    # pending challenge it is trying to complete.
    if reading and request.args.get('restart'):
        clear_pending_totp()

    pending_totp_user_id = session.get('pending_totp_user_id')
    if pending_totp_user_id is not None and not pending_totp_open():
        clear_pending_totp()
        pending_totp_user_id = None
        if request.method == 'POST':
            return render_template(
                'login.html',
                saml_enabled=SAML_ENABLED,
                error='The sign-in code expired. Please sign in again.')

    if pending_totp_user_id is not None:
        pending_totp_user = db.session.get(User, pending_totp_user_id)
        if pending_totp_user is None or not pending_totp_user.otp_secret:
            clear_pending_totp()
            if request.method == 'POST':
                return redirect(url_for('index.login'))
        elif not pending_totp_version_current(pending_totp_user):
            clear_pending_totp()
            if request.method == 'POST':
                return render_template(
                    'login.html',
                    saml_enabled=SAML_ENABLED,
                    error='The sign-in code expired. Please sign in again.')
        elif reading:
            blocked = otp_failures_blocked(pending_totp_user)
            if blocked:
                clear_pending_totp()
                return render_template(
                    'login.html',
                    saml_enabled=SAML_ENABLED,
                    error=blocked)
            return render_template('login.html',
                                   saml_enabled=SAML_ENABLED,
                                   otp_required=True,
                                   username=pending_totp_user.username)
        else:
            otp_token = request.form.get('otptoken', '')
            auth_method = session.get('pending_totp_auth_method', 'LOCAL')
            blocked = _locked_login(
                pending_totp_user, auth_method, SAML_ENABLED)
            if blocked:
                clear_pending_totp()
                return blocked
            if not otp_token.isdigit() or not pending_totp_user.verify_totp(otp_token):
                locked = _record_rejected_login_code(
                    pending_totp_user, auth_method, SAML_ENABLED)
                if locked or pending_totp_failed():
                    clear_pending_totp()
                    return locked or render_template(
                        'login.html',
                        saml_enabled=SAML_ENABLED,
                        error=OTP_FAILURE_MESSAGE)
                return render_template('login.html',
                                       saml_enabled=SAML_ENABLED,
                                       otp_required=True,
                                       username=pending_totp_user.username,
                                       error='Invalid credentials')

            clear_otp_failures(pending_totp_user)
            clear_pending_totp()
            apply_autoprovisioning(pending_totp_user, auth_method)
            return authenticate_user(pending_totp_user, auth_method)

    if reading:
        return render_template('login.html', saml_enabled=SAML_ENABLED)
    elif request.method == 'POST':
        # process Local-DB authentication
        username = request.form.get('username', '')
        password = request.form.get('password', '')
        otp_token = request.form.get('otptoken')
        auth_method = request.form.get('auth_method', 'LOCAL')

        source = authentication_source()
        if not credentials_bounded(username, password):
            retry = record_malformed(source)
            if retry:
                return _throttle_login(SAML_ENABLED, retry)
            return render_template(
                'login.html',
                saml_enabled=SAML_ENABLED,
                error='Invalid credentials')
        retry = active_retry_after(source, username)
        if retry:
            return _throttle_login(SAML_ENABLED, retry)

        user = User(username=username,
                    password=password,
                    plain_text_password=password)
        blocked = password_login_blocked(
            user,
            auth_method,
            local_db_enabled=Setting().get('local_db_enabled'),
            verify_user_email=Setting().get('verify_user_email'),
        )
        if blocked:
            return render_template(
                'login.html',
                saml_enabled=SAML_ENABLED,
                error=blocked)

        try:
            auth = user.is_validate(method=auth_method,
                                    src_ip=request.remote_addr)
            if auth == False:
                signin_history(user.username, auth_method, False)
                return render_template('login.html',
                                       saml_enabled=SAML_ENABLED,
                                       error='Invalid credentials')
        except AuthenticationThrottled as throttled:
            signin_history(username, auth_method, False)
            return _throttle_login(SAML_ENABLED, throttled.retry_after)
        except ThrottleStoreUnavailable:
            raise
        except Exception as e:
            current_app.logger.error(
                f"Cannot authenticate user. Error: {e}")
            current_app.logger.debug("Authentication exception details", exc_info=True)
            return render_template('login.html',
                                   saml_enabled=SAML_ENABLED,
                                   error=e)

        # Only prompt for OTP after the supplied credentials identify a user
        # who has TOTP configured. This avoids showing an irrelevant OTP field
        # to every user on the initial sign-in form.
        if user.otp_secret:
            blocked = _locked_login(user, auth_method, SAML_ENABLED)
            if blocked:
                return blocked
            if otp_token and otp_token.isdigit():
                good_token = user.verify_totp(otp_token)
                if not good_token:
                    locked = _record_rejected_login_code(
                        user, auth_method, SAML_ENABLED)
                    if locked:
                        return locked
                    return render_template('login.html',
                                           saml_enabled=SAML_ENABLED,
                                           error='Invalid credentials')
                clear_otp_failures(user)
            else:
                session['pending_totp_user_id'] = user.id
                session['pending_totp_auth_method'] = auth_method
                session['pending_totp_deadline'] = time.time() + PENDING_TOTP_SECONDS
                session['pending_totp_attempts'] = 0
                session['pending_totp_session_version'] = int(
                    user.session_version or 0)
                return render_template('login.html',
                                       saml_enabled=SAML_ENABLED,
                                       otp_required=True,
                                       username=user.username)

        apply_autoprovisioning(user, auth_method)

        return authenticate_user(user, auth_method)


def _record_rejected_login_code(user, auth_method, saml_enabled):
    """Count one wrong login-form code and record that attempt.

    Returns the locked login page when this attempt reaches the limit.
    """
    outcome = register_otp_failure(user) or {}
    attempts = outcome.get('attempts') or 0
    limit = outcome.get('limit') or OTP_FAILURE_LIMIT
    locked_until = outcome.get('locked_until')
    if attempts:
        record_otp_login_failure(
            user.username,
            auth_method,
            attempts,
            limit,
            locked_until=locked_until,
            lock_minutes=outcome.get('lock_minutes'),
        )
    if not locked_until:
        return None
    return render_template(
        'login.html',
        saml_enabled=saml_enabled,
        error=otp_lock_message(locked_until))


def _locked_login(user, auth_method, saml_enabled):
    """Record a login-form submission that arrives while the account is locked."""
    state = otp_failure_state(user)
    if not state or not state['locked_until']:
        return None
    record_otp_login_failure(
        user.username,
        auth_method,
        state['attempts'] or OTP_FAILURE_LIMIT,
        state['limit'],
        locked_until=state['locked_until'],
    )
    return render_template(
        'login.html',
        saml_enabled=saml_enabled,
        error=otp_lock_message(state['locked_until']))


def clear_pending_totp():
    session.pop('pending_totp_user_id', None)
    session.pop('pending_totp_auth_method', None)
    session.pop('pending_totp_remember', None)
    session.pop('pending_totp_deadline', None)
    session.pop('pending_totp_attempts', None)
    session.pop('pending_totp_session_version', None)


def pending_totp_open():
    """The password was accepted recently and the guess limit is not exhausted."""
    deadline = session.get('pending_totp_deadline')
    attempts = session.get('pending_totp_attempts') or 0
    if deadline is None or time.time() > float(deadline):
        return False
    return attempts < PENDING_TOTP_ATTEMPTS


def pending_totp_version_current(user):
    """The password that opened this challenge has not been replaced."""
    issued = session.get('pending_totp_session_version')
    if issued is None:
        return False
    try:
        issued = int(issued)
    except (TypeError, ValueError):
        return False
    return (user.session_version or 0) == issued


def pending_totp_failed():
    """Record one wrong code. Return True when the challenge is now closed."""
    attempts = int(session.get('pending_totp_attempts') or 0) + 1
    session['pending_totp_attempts'] = attempts
    if attempts >= PENDING_TOTP_ATTEMPTS or not pending_totp_open():
        clear_pending_totp()
        return True
    return False


def apply_autoprovisioning(user, auth_method):
    if not Setting().get('autoprovisioning') or auth_method == 'LOCAL':
        return

    urn_value = Setting().get('urn_value')
    Entitlements = user.read_entitlements(
        Setting().get('autoprovisioning_attribute'))
    if len(Entitlements) == 0 and Setting().get('purge'):
        user.set_role("User")
        user.revoke_privilege(True)
    elif len(Entitlements) != 0:
        if checkForPDAEntries(Entitlements, urn_value):
            user.updateUser(Entitlements)
        else:
            current_app.logger.warning(
                'Not a single powerdns-admin record was found, possibly a typo in the prefix')
            if Setting().get('purge'):
                user.set_role("User")
                user.revoke_privilege(True)
                current_app.logger.warning(
                    'Procceding to revoke every privilige from ' +
                    user.username + '.')


def checkForPDAEntries(Entitlements, urn_value):
    """
    Run through every record located in the ldap attribute given and determine if there are any valid powerdns-admin records
    """
    urnArguments = [x.lower() for x in urn_value.split(':')]
    for Entitlement in Entitlements:
        entArguments = Entitlement.split(':powerdns-admin')
        entArguments = [x.lower() for x in entArguments[0].split(':')]
        if (entArguments == urnArguments):
            return True
    return False


@index_bp.route('/logout')
def logout():
    target = local_login_target(request.args.get('next'))
    if current_app.config.get(
            'SAML_ENABLED'
    ) and 'samlSessionIndex' in session and current_app.config.get('SAML_LOGOUT'):
        session.pop('next', None)
        if target:
            session['next'] = target
        return saml_routes.start_idp_logout()

    oidc_logout = None
    if 'oidc_token' in session:
        oidc_logout = oauth_routes.prepare_oidc_logout()

    # Clean cookies and flask session
    clear_session()
    if target:
        session['next'] = target

    # If remote user authentication is enabled and a logout URL is configured for it,
    # redirect users to that instead
    remote_user_logout_url = current_app.config.get('REMOTE_USER_LOGOUT_URL')
    if current_app.config.get('REMOTE_USER_ENABLED') and remote_user_logout_url:
        current_app.logger.debug(
            f'Redirecting remote user "{current_user.username}" to logout URL {remote_user_logout_url}'
            )
        # Warning: if REMOTE_USER environment variable is still set and not cleared by
        # some external module, not defining a custom logout URL will trigger a loop
        # that will just log the user back in right after logging out
        res = make_response(redirect(remote_user_logout_url.strip()))

        # Remove any custom cookies the remote authentication mechanism may use
        # (e.g.: MOD_AUTH_CAS and MOD_AUTH_CAS_S)
        remote_cookies = current_app.config.get('REMOTE_USER_COOKIES')
        for r_cookie_name in utils.ensure_list(remote_cookies):
            res.delete_cookie(r_cookie_name)

        return res

    if oidc_logout:
        oidc_response = oauth_routes.start_oidc_logout(*oidc_logout)
        if oidc_response is not None:
            return oidc_response

    return redirect(url_for('index.login'))


def password_policy_check(user, password):
    def check_policy(chars, user_password, setting):
        setting_as_int = int(Setting().get(setting))
        test_string = user_password
        for c in chars:
            test_string = test_string.replace(c, '')
        return (setting_as_int, len(user_password) - len(test_string))

    def matches_policy(item, policy_fails):
        return "*" if item in policy_fails else ""

    policy = []
    policy_fails = {}

    # If either policy is enabled check basics first ... this is obvious!
    if Setting().get('pwd_enforce_characters') or Setting().get('pwd_enforce_complexity'):
        # Cannot contain username
        if user.username in password:
            policy_fails["username"] = True
        policy.append(f"{matches_policy('username', policy_fails)}cannot contain username")

        # Cannot contain password
        if user.firstname in password:
            policy_fails["firstname"] = True
        policy.append(f"{matches_policy('firstname', policy_fails)}cannot contain firstname")

        # Cannot contain lastname
        if user.lastname in password:
            policy_fails["lastname"] = True
        policy.append(f"{matches_policy('lastname', policy_fails)}cannot contain lastname")

        # Cannot contain email
        if user.email in password:
            policy_fails["email"] = True
        policy.append(f"{matches_policy('email', policy_fails)}cannot contain email")

    # Check if we're enforcing character requirements
    if Setting().get('pwd_enforce_characters'):
        # Length
        pwd_min_len_setting = int(Setting().get('pwd_min_len'))
        pwd_len = len(password)
        if pwd_len < pwd_min_len_setting:
            policy_fails["length"] = True
        policy.append(f"{matches_policy('length', policy_fails)}length={pwd_len}/{pwd_min_len_setting}")
        # Digits
        (pwd_min_digits_setting, pwd_digits) = check_policy(string.digits, password, 'pwd_min_digits')
        if pwd_digits < pwd_min_digits_setting:
            policy_fails["digits"] = True
        policy.append(f"{matches_policy('digits', policy_fails)}digits={pwd_digits}/{pwd_min_digits_setting}")
        # Lowercase
        (pwd_min_lowercase_setting, pwd_lowercase) = check_policy(string.digits, password, 'pwd_min_lowercase')
        if pwd_lowercase < pwd_min_lowercase_setting:
            policy_fails["lowercase"] = True
        policy.append(
            f"{matches_policy('lowercase', policy_fails)}lowercase={pwd_lowercase}/{pwd_min_lowercase_setting}")
        # Uppercase
        (pwd_min_uppercase_setting, pwd_uppercase) = check_policy(string.digits, password, 'pwd_min_uppercase')
        if pwd_uppercase < pwd_min_uppercase_setting:
            policy_fails["uppercase"] = True
        policy.append(
            f"{matches_policy('uppercase', policy_fails)}uppercase={pwd_uppercase}/{pwd_min_uppercase_setting}")
        # Special
        (pwd_min_special_setting, pwd_special) = check_policy(string.digits, password, 'pwd_min_special')
        if pwd_special < pwd_min_special_setting:
            policy_fails["special"] = True
        policy.append(f"{matches_policy('special', policy_fails)}special={pwd_special}/{pwd_min_special_setting}")

    if Setting().get('pwd_enforce_complexity'):
        # Complexity checking
        zxcvbn_inputs = []
        for input in (user.firstname, user.lastname, user.username, user.email):
            if len(input):
                zxcvbn_inputs.append(input)

        result = zxcvbn(password, user_inputs=zxcvbn_inputs)
        pwd_min_complexity_setting = int(Setting().get('pwd_min_complexity'))
        pwd_complexity = result['guesses_log10']
        if pwd_complexity < pwd_min_complexity_setting:
            policy_fails["complexity"] = True
        policy.append(
            f"{matches_policy('complexity', policy_fails)}complexity={pwd_complexity:.0f}/{pwd_min_complexity_setting}")

    policy_str = {"password": f"Fails policy: {', '.join(policy)}. Items prefixed with '*' failed."}

    # NK: the first item in the tuple indicates a PASS, so, we check for any True's and negate that
    return (not any(policy_fails.values()), policy_str)


@index_bp.route('/register', methods=['GET', 'POST'])
def register():
    CAPTCHA_ENABLE = current_app.config.get('CAPTCHA_ENABLE')
    if Setting().get('signup_enabled'):
        if current_user.is_authenticated:
            return redirect(url_for('index.index'))
        if request.method == 'GET':
            return render_template('register.html', captcha_enable=CAPTCHA_ENABLE)
        elif request.method == 'POST':
            username = request.form.get('username', '').strip()
            password = request.form.get('password', '')
            firstname = request.form.get('firstname', '').strip()
            lastname = request.form.get('lastname', '').strip()
            email = request.form.get('email', '').strip()
            rpassword = request.form.get('rpassword', '')

            is_valid_email = re.compile(r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$')

            error_messages = {}
            if not firstname:
                error_messages['firstname'] = 'First Name is required'
            if not lastname:
                error_messages['lastname'] = 'Last Name is required'
            if not username:
                error_messages['username'] = 'Username is required'
            if not password:
                error_messages['password'] = 'Password is required'
            if not rpassword:
                error_messages['rpassword'] = 'Password confirmation is required'
            if not email:
                error_messages['email'] = 'Email is required'
            if not is_valid_email.match(email):
                error_messages['email'] = 'Invalid email address'
            if password != rpassword:
                error_messages['password'] = 'Password confirmation does not match'
                error_messages['rpassword'] = 'Password confirmation does not match'

            if not captcha.validate():
                return render_template(
                    'register.html', error='Invalid CAPTCHA answer', error_messages=error_messages,
                    captcha_enable=CAPTCHA_ENABLE)

            if error_messages:
                return render_template('register.html', error_messages=error_messages, captcha_enable=CAPTCHA_ENABLE)

            user = User(username=username,
                        plain_text_password=password,
                        firstname=firstname,
                        lastname=lastname,
                        email=email
                        )

            (password_policy_pass, password_policy) = password_policy_check(user, password)
            if not password_policy_pass:
                return render_template('register.html', error_messages=password_policy, captcha_enable=CAPTCHA_ENABLE)

            try:
                result = user.create_local_user()
                if result and result['status']:
                    record_user_event(
                        f'Created user {user.username}',
                        user.username,
                        user.username,
                    )
                    if Setting().get('verify_user_email'):
                        send_account_verification(email)
                    if Setting().get('otp_force') and Setting().get('otp_field_enabled'):
                        user.begin_otp_enrollment()
                        prepare_welcome_user(user.id)
                        return redirect(url_for('index.welcome'))
                    else:
                        return redirect(url_for('index.login'))
                else:
                    return render_template('register.html',
                                           error=result['msg'], captcha_enable=CAPTCHA_ENABLE)
            except Exception as e:
                db.session.rollback()
                current_app.logger.exception(
                    'Unable to register local user %r', username)
                return render_template('register.html', error=e, captcha_enable=CAPTCHA_ENABLE)
    abort(404)


# Show welcome page on first login if otp_force is enabled
@index_bp.route('/welcome', methods=['GET', 'POST'])
def welcome():
    if 'welcome_user_id' not in session:
        return redirect(url_for('index.index'))

    user = User(id=session['welcome_user_id'])
    if not user.username:
        session.pop('welcome_user_id', None)
        return redirect(url_for('index.index'))
    if not user.otp_pending_secret:
        if user.otp_secret:
            session.pop('welcome_user_id', None)
            return redirect(url_for('index.index'))
        user.begin_otp_enrollment()
    if not user.otp_pending_secret:
        session.pop('welcome_user_id', None)
        return redirect(url_for('index.index'))

    encoded_img_data = base64.b64encode(user.get_pending_qrcode_value())

    if request.method == 'GET':
        return render_template('register_otp.html', qrcode_image=encoded_img_data.decode(), user=user)
    elif request.method == 'POST':
        otp_token = request.form.get('otptoken', '')
        rejected = otp_enrollment_confirmation_blocked(user, otp_token)
        if rejected:
            return render_template('register_otp.html', qrcode_image=encoded_img_data.decode(), user=user,
                                   error=rejected)
        record_two_factor_change(
            user.username, True, created_by=user.username)
        session.pop('welcome_user_id', None)
        return redirect(url_for('index.index'))


@index_bp.route('/confirm/<token>', methods=['GET'])
def confirm_email(token):
    email = confirm_token(token)
    if not email:
        # Cannot confirm email
        return render_template('email_confirmation.html', status=0)

    user = User.query.filter_by(email=email).first_or_404()
    if user.confirmed:
        # Already confirmed
        current_app.logger.info(
            f"User email {email} already confirmed")
        return render_template('email_confirmation.html', status=2)
    else:
        # Confirm email is valid
        user.update_confirmed(confirmed=1)
        current_app.logger.info(
            f"User email {email} confirmed successfully")
        return render_template('email_confirmation.html', status=1)


@index_bp.route('/resend-confirmation-email', methods=['GET', 'POST'])
def resend_confirmation_email():
    if current_user.is_authenticated:
        return redirect(url_for('index.index'))
    if request.method == 'GET':
        return render_template('resend_confirmation_email.html')
    elif request.method == 'POST':
        email = request.form.get('email')
        user = User.query.filter(User.email == email).first()
        if not user:
            # Email not found
            status = 0
        elif user.confirmed:
            # Email already confirmed
            status = 1
        else:
            # Send new confirmed email
            send_account_verification(user.email)
            status = 2

        return render_template('resend_confirmation_email.html', status=status)
