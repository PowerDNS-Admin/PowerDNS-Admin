import json
import logging
from base64 import urlsafe_b64encode
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from authlib.integrations.flask_client import OAuth
from flask import Flask

from powerdnsadmin.lib.settings import AppSettings
from powerdnsadmin.services import oidc


@pytest.mark.parametrize('discovery', [False, True])
@pytest.mark.parametrize('enabled', [False, True])
def test_oidc_authorization_code_exchange_with_optional_pkce(
    caplog, monkeypatch, discovery, enabled,
):
    app = Flask(__name__)
    app.secret_key = 'test-secret'
    provider = 'https://provider.example'
    authorize_url = provider + '/authorize'
    token_url = provider + '/token'
    metadata_url = provider + '/.well-known/openid-configuration'
    callback_url = 'https://app.example/callback'

    assert AppSettings.defaults['oidc_oauth_pkce_enabled'] is False
    settings = {
        'oidc_oauth_enabled': True,
        'oidc_oauth_key': 'test-client',
        'oidc_oauth_secret': 'test-client-secret',
        'oidc_oauth_pkce_enabled': enabled,
        'oidc_oauth_auto_configure': discovery,
        'oidc_oauth_metadata_url': metadata_url,
        'oidc_oauth_authorize_url': authorize_url,
        'oidc_oauth_token_url': token_url,
    }
    oauth = OAuth(app)
    monkeypatch.setattr(oidc, 'authlib_oauth_client', oauth)
    monkeypatch.setattr(oidc, 'Setting', lambda: settings)
    challenge = {}
    received_verifiers = []

    def provider_response(_session, prepared, **_kwargs):
        response = requests.Response()
        response.status_code = 200
        if prepared.url == metadata_url:
            payload = {'authorization_endpoint': authorize_url, 'token_endpoint': token_url}
        else:
            assert prepared.url == token_url
            body = parse_qs(prepared.body)
            assert body['code'] == ['test-code']
            verifier = body.get('code_verifier')
            if enabled:
                assert verifier and len(verifier) == 1
                received_verifiers.extend(verifier)
                computed = urlsafe_b64encode(sha256(verifier[0].encode()).digest()).decode().rstrip('=')
                assert [computed] == challenge['code_challenge']
            else:
                assert verifier is None
            payload = {'access_token': 'test-token', 'token_type': 'Bearer'}
        response._content = json.dumps(payload).encode()
        response.headers['Content-Type'] = 'application/json'
        return response

    monkeypatch.setattr(requests.Session, 'send', provider_response)

    @app.get('/login')
    def login():
        return oidc.oidc_oauth().authorize_redirect(callback_url)

    @app.get('/callback')
    def callback():
        return oauth.oidc.authorize_access_token()

    client = app.test_client()
    with caplog.at_level(logging.DEBUG):
        response = client.get('/login')
        challenge.update(parse_qs(urlsplit(response.location).query))
        assert challenge.get('code_challenge_method') == (['S256'] if enabled else None)
        assert ('code_challenge' in challenge) == enabled
        result = client.get('/callback', query_string={'code': 'test-code', 'state': challenge['state'][0]})
    assert result.get_json()['access_token'] == 'test-token'
    assert len(received_verifiers) == int(enabled)
    assert all(verifier not in caplog.text for verifier in received_verifiers)
