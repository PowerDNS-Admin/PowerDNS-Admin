from powerdnsadmin.models.user import User


def test_user_api_normalizes_confirmation_status(
    app, client, initial_data, basic_auth_admin_headers,
):
    users_url = '/api/v1/pdnsadmin/users'
    username = 'confirmation-api-test'
    payload = {'username': username, 'email': f'{username}@example.test'}
    headers = basic_auth_admin_headers

    invalid = client.post(users_url, headers=headers, json={**payload, 'confirmed': 'false'})
    assert invalid.status_code == 400

    created = client.post(users_url, headers=headers, json={**payload, 'confirmed': '1'})
    assert created.status_code == 201
    user_url = f"{users_url}/{created.get_json()['id']}"
    with app.app_context():
        assert User.query.filter_by(username=username).one().confirmed is True

    for value, expected in [('0', False), (1, True), (False, False)]:
        response = client.put(user_url, headers=headers, json={'confirmed': value})
        assert response.status_code == 204
        with app.app_context():
            assert User.query.filter_by(username=username).one().confirmed is expected

    invalid = client.put(user_url, headers=headers, json={'confirmed': 'false'})
    assert invalid.status_code == 400
    with app.app_context():
        assert User.query.filter_by(username=username).one().confirmed is False
