import re
from base64 import b64encode

import pytest
from werkzeug.datastructures import MultiDict

from powerdnsadmin.models.api_key import ApiKey
from powerdnsadmin.models.base import db
from powerdnsadmin.models.domain import Domain
from powerdnsadmin.models.domain_user import DomainUser
from powerdnsadmin.models.history import History
from powerdnsadmin.models.user import User


OPERATOR_USERNAME = 'apikey-security-operator'
OPERATOR_PASSWORD = 'OperatorPassword123!'


def basic_auth_headers(username, password):
    credentials = b64encode(
        '{}:{}'.format(username, password).encode('utf-8')
    ).decode('utf-8')
    return {'Authorization': 'Basic {}'.format(credentials)}


@pytest.fixture(scope='module')
def operator_auth(app, initial_data):
    with app.app_context():
        operator = User(
            username=OPERATOR_USERNAME,
            plain_text_password=OPERATOR_PASSWORD,
            email='apikey-security-operator@example.com',
        )
        assert operator.create_local_user()['status']
        assert operator.set_role('Operator')['status']

    return {
        'username': OPERATOR_USERNAME,
        'password': OPERATOR_PASSWORD,
        'headers': basic_auth_headers(OPERATOR_USERNAME, OPERATOR_PASSWORD),
    }


def apikey_snapshot(app):
    with app.app_context():
        return {
            key.id: (
                key.description,
                key.role.name if key.role is not None else None,
                key.key,
                tuple(sorted(domain.name for domain in key.domains)),
                tuple(sorted(account.name for account in key.accounts)),
            )
            for key in ApiKey.query.all()
        }


def history_snapshot(app):
    with app.app_context():
        return [
            (entry.id, entry.msg)
            for entry in History.query.order_by(History.id).all()
        ]


def store_apikey(app, role_name, description):
    with app.app_context():
        apikey = ApiKey(desc=description, role_name=role_name)
        apikey.create()
        return apikey.id


def associate_apikey_with_user_domain(app, key_id, username, domain_name):
    with app.app_context():
        user = User.query.filter_by(username=username).one()
        domain = Domain(name=domain_name, type='NATIVE')
        db.session.add(domain)
        db.session.flush()
        db.session.add(DomainUser(domain_id=domain.id, user_id=user.id))
        apikey = db.session.get(ApiKey, key_id)
        apikey.domains.append(domain)
        db.session.commit()


def edit_form_page(client, headers, key_id=None):
    path = '/admin/key/edit'
    if key_id is not None:
        path = '{}/{}'.format(path, key_id)
    response = client.get(path, headers=headers)
    assert response.status_code == 200
    token_match = re.search(
        rb'name="_csrf_token" value="([^"]+)"',
        response.data,
    )
    assert token_match is not None
    return path, token_match.group(1).decode('utf-8')


def post_key_form(client, headers, path, csrf_token, roles, description):
    fields = [
        ('_csrf_token', csrf_token),
        ('description', description),
        ('create', 'True' if path == '/admin/key/edit' else 'False'),
    ]
    fields.extend(('key_role', role) for role in roles)
    return client.post(path, headers=headers, data=MultiDict(fields))


def post_delete_key(client, headers, key_id):
    page = client.get('/admin/manage-keys', headers=headers)
    assert page.status_code == 200
    token_match = re.search(
        rb"'_csrf_token': '([^']+)'",
        page.data,
    )
    assert token_match is not None
    return client.post(
        '/admin/manage-keys',
        headers=headers,
        json={
            'action': 'delete_key',
            'data': key_id,
            '_csrf_token': token_match.group(1).decode('utf-8'),
        },
    )


def assert_no_key_or_history_change(app, before_keys, before_history):
    assert apikey_snapshot(app) == before_keys
    assert history_snapshot(app) == before_history


def test_operator_key_form_does_not_offer_administrator_role(
        client, operator_auth, basic_auth_admin_headers):
    operator_page = client.get('/admin/key/edit', headers=operator_auth['headers'])
    administrator_page = client.get(
        '/admin/key/edit', headers=basic_auth_admin_headers)

    assert operator_page.status_code == 200
    assert 'value="Administrator"' not in operator_page.get_data(as_text=True)
    assert administrator_page.status_code == 200
    assert 'value="Administrator"' in administrator_page.get_data(as_text=True)


def test_operator_cannot_create_administrator_key_through_web_form(
        app, client, operator_auth):
    before_keys = apikey_snapshot(app)
    before_history = history_snapshot(app)
    path, csrf_token = edit_form_page(client, operator_auth['headers'])

    response = post_key_form(
        client,
        operator_auth['headers'],
        path,
        csrf_token,
        ['Administrator'],
        'operator-created-administrator',
    )

    assert response.status_code == 403
    assert b'once you close this window' not in response.data
    assert_no_key_or_history_change(app, before_keys, before_history)


@pytest.mark.parametrize('role_name', ['administrator', 'ADMINISTRATOR'])
def test_web_key_form_rejects_database_collation_role_variants(
        app, client, operator_auth, role_name):
    before_keys = apikey_snapshot(app)
    before_history = history_snapshot(app)
    path, csrf_token = edit_form_page(client, operator_auth['headers'])

    response = post_key_form(
        client,
        operator_auth['headers'],
        path,
        csrf_token,
        [role_name],
        'operator-created-collated-administrator',
    )

    assert response.status_code == 400
    assert_no_key_or_history_change(app, before_keys, before_history)


def test_web_key_form_rejects_ambiguous_repeated_role_values(
        app, client, operator_auth):
    before_keys = apikey_snapshot(app)
    before_history = history_snapshot(app)
    path, csrf_token = edit_form_page(client, operator_auth['headers'])

    response = post_key_form(
        client,
        operator_auth['headers'],
        path,
        csrf_token,
        ['User', 'Administrator'],
        'operator-created-ambiguous-role',
    )

    assert response.status_code == 400
    assert_no_key_or_history_change(app, before_keys, before_history)


def test_operator_cannot_promote_existing_key_through_web_form(
        app, client, operator_auth):
    key_id = store_apikey(app, 'User', 'promotion-target')
    before_keys = apikey_snapshot(app)
    before_history = history_snapshot(app)
    path, csrf_token = edit_form_page(client, operator_auth['headers'], key_id)

    response = post_key_form(
        client,
        operator_auth['headers'],
        path,
        csrf_token,
        ['Administrator'],
        'promoted-by-operator',
    )

    assert response.status_code == 403
    assert_no_key_or_history_change(app, before_keys, before_history)


@pytest.mark.parametrize('requested_role', ['User', 'Operator', 'Administrator'])
def test_operator_cannot_modify_administrator_key_through_web_form(
        app, client, operator_auth, requested_role):
    key_id = store_apikey(app, 'Administrator', 'existing-administrator-key')
    before_keys = apikey_snapshot(app)
    before_history = history_snapshot(app)
    path, csrf_token = edit_form_page(client, operator_auth['headers'], key_id)

    response = post_key_form(
        client,
        operator_auth['headers'],
        path,
        csrf_token,
        [requested_role],
        'changed-by-operator',
    )

    assert response.status_code == 403
    assert_no_key_or_history_change(app, before_keys, before_history)


def test_operator_can_still_create_and_update_operator_key_through_web_form(
        app, client, operator_auth):
    before_keys = apikey_snapshot(app)
    path, csrf_token = edit_form_page(client, operator_auth['headers'])

    created = post_key_form(
        client,
        operator_auth['headers'],
        path,
        csrf_token,
        ['Operator'],
        'operator-created-operator-key',
    )

    assert created.status_code == 200
    after_create = apikey_snapshot(app)
    new_ids = set(after_create) - set(before_keys)
    assert len(new_ids) == 1
    key_id = new_ids.pop()
    assert after_create[key_id][1] == 'Operator'

    path, csrf_token = edit_form_page(client, operator_auth['headers'], key_id)
    updated = post_key_form(
        client,
        operator_auth['headers'],
        path,
        csrf_token,
        ['Operator'],
        'operator-updated-operator-key',
    )

    assert updated.status_code == 200
    assert apikey_snapshot(app)[key_id][0] == 'operator-updated-operator-key'
    assert apikey_snapshot(app)[key_id][1] == 'Operator'


def test_administrator_can_still_create_administrator_key_through_web_form(
        app, client, basic_auth_admin_headers):
    before_keys = apikey_snapshot(app)
    path, csrf_token = edit_form_page(client, basic_auth_admin_headers)

    response = post_key_form(
        client,
        basic_auth_admin_headers,
        path,
        csrf_token,
        ['Administrator'],
        'administrator-created-administrator-key',
    )

    assert response.status_code == 200
    after_create = apikey_snapshot(app)
    new_ids = set(after_create) - set(before_keys)
    assert len(new_ids) == 1
    assert after_create[new_ids.pop()][1] == 'Administrator'


def test_operator_cannot_delete_administrator_key_through_web_ui(
        app, client, operator_auth):
    key_id = store_apikey(app, 'Administrator', 'administrator-delete-target')
    before_keys = apikey_snapshot(app)
    before_history = history_snapshot(app)

    response = post_delete_key(client, operator_auth['headers'], key_id)

    assert response.status_code == 403
    assert_no_key_or_history_change(app, before_keys, before_history)


def test_operator_can_still_delete_operator_key_through_web_ui(
        app, client, operator_auth):
    key_id = store_apikey(app, 'Operator', 'operator-delete-target')

    response = post_delete_key(client, operator_auth['headers'], key_id)

    assert response.status_code == 200
    assert key_id not in apikey_snapshot(app)


def test_administrator_can_still_delete_administrator_key_through_web_ui(
        app, client, basic_auth_admin_headers):
    key_id = store_apikey(app, 'Administrator', 'administrator-delete-permitted')

    response = post_delete_key(client, basic_auth_admin_headers, key_id)

    assert response.status_code == 200
    assert key_id not in apikey_snapshot(app)


@pytest.mark.parametrize('role_name', ['administrator', 'ADMINISTRATOR'])
def test_api_operator_cannot_create_administrator_key_with_role_case_variant(
        app, client, operator_auth, role_name):
    before_keys = apikey_snapshot(app)

    response = client.post(
        '/api/v1/pdnsadmin/apikeys',
        headers=operator_auth['headers'],
        json={
            'description': 'api-case-variant-administrator',
            'role': role_name,
            'domains': [],
            'accounts': [],
        },
    )

    assert response.status_code == 400
    assert apikey_snapshot(app) == before_keys


def test_api_operator_cannot_modify_administrator_key(
        app, client, operator_auth):
    key_id = store_apikey(app, 'Administrator', 'api-administrator-update-target')
    before_keys = apikey_snapshot(app)

    response = client.put(
        '/api/v1/pdnsadmin/apikeys/{}'.format(key_id),
        headers=operator_auth['headers'],
        json={
            'description': 'changed-through-api',
            'role': 'Operator',
        },
    )

    assert response.status_code == 401
    assert apikey_snapshot(app) == before_keys


def test_api_operator_cannot_delete_administrator_key(
        app, client, operator_auth):
    key_id = store_apikey(app, 'Administrator', 'api-administrator-delete-target')
    before_keys = apikey_snapshot(app)

    response = client.delete(
        '/api/v1/pdnsadmin/apikeys/{}'.format(key_id),
        headers=operator_auth['headers'],
    )

    assert response.status_code == 401
    assert apikey_snapshot(app) == before_keys


def test_api_user_cannot_modify_administrator_key_in_an_accessible_zone(
        app, client, basic_auth_user_headers, test_user):
    key_id = store_apikey(app, 'Administrator', 'api-user-admin-update-target')
    associate_apikey_with_user_domain(
        app, key_id, test_user, 'user-admin-key-update.example')
    before_keys = apikey_snapshot(app)

    response = client.put(
        '/api/v1/pdnsadmin/apikeys/{}'.format(key_id),
        headers=basic_auth_user_headers,
        json={
            'description': 'changed-by-ordinary-user',
            'role': 'User',
        },
    )

    assert response.status_code == 401
    assert apikey_snapshot(app) == before_keys


def test_api_user_cannot_delete_administrator_key_in_an_accessible_zone(
        app, client, basic_auth_user_headers, test_user):
    key_id = store_apikey(app, 'Administrator', 'api-user-admin-delete-target')
    associate_apikey_with_user_domain(
        app, key_id, test_user, 'user-admin-key-delete.example')
    before_keys = apikey_snapshot(app)

    response = client.delete(
        '/api/v1/pdnsadmin/apikeys/{}'.format(key_id),
        headers=basic_auth_user_headers,
    )

    assert response.status_code == 401
    assert apikey_snapshot(app) == before_keys
