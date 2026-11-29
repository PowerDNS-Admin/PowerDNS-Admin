import datetime
import hashlib

from flask import Blueprint, request, render_template, make_response, jsonify, redirect, g, session, \
    current_app, after_this_request, abort
from flask_login import current_user, login_required, login_manager

from ..models.user import User, Anonymous
from ..models.setting import Setting
from ..lib.avatar import avatar_initials, initials_avatar_svg
from ..lib.password_login import (
    otp_confirmation_blocked, otp_enrollment_confirmation_blocked)
from .auth_session import browser_session_authenticated
from .index import password_policy_check


user_bp = Blueprint('user',
                    __name__,
                    template_folder='templates',
                    url_prefix='/user')


@user_bp.before_request
def before_request():
    # Check if user is anonymous
    g.user = current_user
    login_manager.anonymous_user = Anonymous

    # Check site is in maintenance mode
    maintenance = Setting().get('maintenance')
    if maintenance and current_user.is_authenticated and current_user.role.name not in [
            'Administrator', 'Operator'
    ]:
        return render_template('maintenance.html')

    # Manage session timeout
    session.permanent = True
    current_app.permanent_session_lifetime = datetime.timedelta(
        minutes=int(Setting().get('session_timeout')))
    session.modified = True

@user_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    if request.method == 'GET':
        return render_template('user_profile.html')
    if request.method == 'POST':
        if not browser_session_authenticated():
            current_app.logger.warning(
                'Rejected profile update for user {0} outside an authenticated browser session'
                .format(current_user.username))
            abort(403)

        if session.get('authentication_type') == 'LOCAL':
            firstname = request.form.get('firstname', '').strip()
            lastname = request.form.get('lastname', '').strip()
            email = request.form.get('email', '').strip()
            new_password = request.form.get('password', '')
        else:
            firstname = lastname = email = new_password = ''
            current_app.logger.warning(
                'Authenticated externally. User {0} information will not allowed to update the profile'
                .format(current_user.username))

        if request.data:
            jdata = request.json
            data = jdata['data']
            if jdata['action'] == 'enable_otp':
                if session.get('authentication_type') in ['LOCAL', 'LDAP']:
                    enable_otp = data.get('enable_otp') is True
                    otp_token = data.get('otp_token')
                    user = User(username=current_user.username)

                    if enable_otp:
                        if user.otp_secret:
                            return make_response(
                                jsonify({
                                    'status': 'error',
                                    'msg': 'Two-factor authentication is already enabled.',
                                }), 400)
                        if 'otp_token' in data:
                            if not user.otp_pending_secret:
                                return make_response(
                                    jsonify({
                                        'status': 'error',
                                        'msg': 'No two-factor authentication enrollment is pending.',
                                    }), 400)
                            rejected = otp_enrollment_confirmation_blocked(
                                user, otp_token)
                            if rejected:
                                return make_response(
                                    jsonify({
                                        'status': 'error',
                                        'msg': rejected,
                                    }), 400)
                            from .auth_session import record_two_factor_change
                            record_two_factor_change(
                                current_user.username, True)
                            return make_response(
                                jsonify({
                                    'status': 'ok',
                                    'enabled': True,
                                    'msg': 'Two-factor authentication has been enabled.',
                                }), 200)

                        pending_secret = user.begin_otp_enrollment()
                        if not pending_secret:
                            return make_response(
                                jsonify({
                                    'status': 'error',
                                    'msg': 'Could not start two-factor authentication enrollment.',
                                }), 500)
                        return make_response(
                            jsonify({
                                'status': 'pending',
                                'enabled': False,
                                'otp_secret': pending_secret,
                                'msg': 'Scan the secret, then enter the generated authentication code.',
                            }), 200)

                    # A password or a stolen session cannot turn off or
                    # replace a secret that is already enrolled.
                    if user.otp_secret:
                        rejected = otp_confirmation_blocked(user, otp_token)
                        if rejected:
                            return make_response(
                                jsonify({
                                    'status': 'error',
                                    'msg': rejected,
                                }), 400)
                        if not user.disable_otp():
                            return make_response(
                                jsonify({
                                    'status': 'error',
                                    'msg': 'Could not disable two-factor authentication.',
                                }), 500)
                        from .auth_session import record_two_factor_change
                        record_two_factor_change(
                            current_user.username, False)
                        message = 'Two-factor authentication has been disabled.'
                    else:
                        if not user.cancel_otp_enrollment():
                            return make_response(
                                jsonify({
                                    'status': 'error',
                                    'msg': 'Could not cancel two-factor authentication enrollment.',
                                }), 500)
                        message = 'Two-factor authentication enrollment has been cancelled.'
                    return make_response(
                        jsonify({
                            'status': 'ok',
                            'enabled': False,
                            'msg': message,
                        }), 200)
                else:
                    return make_response(
                        jsonify({
                            'status':
                            'error',
                            'msg':
                            'User {0} is externally. You are not allowed to update the OTP'
                            .format(current_user.username)
                        }), 400)

        (password_policy_pass, password_policy) = password_policy_check(current_user.get_user_info_by_username(), new_password)
        if not password_policy_pass:
            if request.data:
                return make_response(
                    jsonify({
                        'status': 'error',
                        'msg': password_policy['password'],
                    }), 400)
            return render_template('user_profile.html', error_messages=password_policy)

        user = User(username=current_user.username,
                    plain_text_password=new_password or None,
                    firstname=firstname,
                    lastname=lastname,
                    email=email,
                    reload_info=False)

        user.update_profile()

        return render_template('user_profile.html')


@user_bp.route('/qrcode')
@login_required
def qrcode():
    # An enrolled secret stays on the server. Scanning it again, or reading
    # it back from a signed-in browser, requires a fresh enrollment.
    if not current_user.otp_secret_pending_confirmation():
        abort(404)

    return current_user.get_pending_qrcode_value(), 200, {
        'Content-Type': 'image/svg+xml',
        'Cache-Control': 'no-cache, no-store, must-revalidate',
        'Pragma': 'no-cache',
        'Expires': '0'
    }


@user_bp.route('/image', methods=['GET'])
@login_required
def image():
    """Returns the user profile image or avatar."""

    @after_this_request
    def add_cache_headers(response_):
        """When the response is ok, add cache headers."""
        if 200 <= response_.status_code <= 399:
            response_.cache_control.private = True
            response_.cache_control.max_age = int(datetime.timedelta(days=1).total_seconds())
        return response_

    def return_image(content, content_type=None):
        """Return the given binary image content. Guess the type if not given."""
        if not content_type:
            signatures = (
                (b'\xff\xd8\xff', 'image/jpeg'),
                (b'\x89PNG\r\n\x1a\n', 'image/png'),
                (b'GIF87a', 'image/gif'),
                (b'GIF89a', 'image/gif'),
                (b'BM', 'image/bmp'),
            )
            content_type = next(
                (mime_type for signature, mime_type in signatures
                 if content.startswith(signature)),
                'application/octet-stream')
            if (content.startswith(b'RIFF') and len(content) >= 12
                    and content[8:12] == b'WEBP'):
                content_type = 'image/webp'

        return content, 200, {'Content-Type': content_type}

    # To prevent "cache poisoning", the username query parameter is required
    if request.args.get('username', None) != current_user.username:
        abort(400)

    setting = Setting()

    if session.get('authentication_type') == 'LDAP':
        search_filter = '(&({0}={1}){2})'.format(setting.get('ldap_filter_username'),
                                                 current_user.username,
                                                 setting.get('ldap_filter_basic'))
        result = User().ldap_search(search_filter, setting.get('ldap_base_dn'))
        if result and result[0] and result[0][0] and result[0][0][1]:
            user_obj = result[0][0][1]
            for key in ['jpegPhoto', 'thumbnailPhoto']:
                if key in user_obj and user_obj[key] and user_obj[key][0]:
                    current_app.logger.debug(f'Return {key} from ldap as user image')
                    return return_image(user_obj[key][0])

    email = current_user.email
    if email and setting.get('gravatar_enabled'):
        hash_ = hashlib.md5(email.encode('utf-8')).hexdigest()
        url = f'https://s.gravatar.com/avatar/{hash_}?s=100'
        current_app.logger.debug('Redirect user image request to gravatar')
        return redirect(url, 307)

    initials = avatar_initials(
        firstname=current_user.firstname,
        lastname=current_user.lastname,
        username=current_user.username)
    if initials:
        current_app.logger.debug('Return generated initials avatar')
        return return_image(
            initials_avatar_svg(initials, seed=current_user.username).encode('utf-8'),
            content_type='image/svg+xml')

    # Fallback to the local default silhouette
    return current_app.send_static_file('img/user_avatar.svg')
