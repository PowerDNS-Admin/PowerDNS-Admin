from io import BytesIO
from unittest.mock import patch

import dns.exception
import pytest
from lxml import html

from powerdnsadmin.models.base import db
from powerdnsadmin.models.domain import Domain
from powerdnsadmin.models.domain_user import DomainUser
from powerdnsadmin.models.setting import Setting
from powerdnsadmin.models.user import User
from powerdnsadmin.services.zone_import import MAX_ZONE_FILE_BYTES, parse_zone_file

ZONE = 'pda-import-test.example'
ZONE_TEXT = f"""$ORIGIN {ZONE}.
$TTL 1h
@ IN SOA ns.example. hostmaster.example. (2026112801 3600 600 86400 300)
@ IN NS ns.example.
child 180 IN NS ns.child
ns.child IN A 192.0.2.53
www IN A 192.0.2.80
www IN A 192.0.2.81
v6 IN AAAA 2001:db8::1
alias IN CNAME www
txt IN TXT "Hello; world"
"""


def test_zone_file_normalizes_names_and_keeps_delegation():
    parsed = parse_zone_file(ZONE_TEXT, ZONE, {'NS', 'A', 'CNAME', 'TXT'})
    rrsets = {(rrset['name'], rrset['type']): rrset for rrset in parsed.rrsets}
    delegation = rrsets[(f'child.{ZONE}.', 'NS')]
    assert delegation['ttl'] == 180
    assert delegation['records'][0]['content'] == f'ns.child.{ZONE}.'
    assert len(rrsets[(f'www.{ZONE}.', 'A')]['records']) == 2
    assert rrsets[(f'alias.{ZONE}.', 'CNAME')]['records'][0]['content'] == f'www.{ZONE}.'
    assert rrsets[(f'txt.{ZONE}.', 'TXT')]['records'][0]['content'] == '"Hello; world"'
    assert {entry['type'] for entry in parsed.omitted} == {'SOA', 'NS', 'AAAA'}

    opted_in = parse_zone_file(ZONE_TEXT, ZONE, {'NS'}, import_apex_ns=True)
    assert any(rrset['name'] == f'{ZONE}.' for rrset in opted_in.rrsets)


@pytest.mark.parametrize(('text', 'message'), [
    ('$INCLUDE example.zone', 'not allowed'),
    ('$GENERATE 1-1000000 host$ A 192.0.2.1', 'not allowed'),
    ('$TTL 300\n$ORIGIN wrong.example.\nwww A 192.0.2.1', 'outside the new zone'),
])
def test_zone_file_rejects_unsafe_directives_and_foreign_owners(text, message):
    with pytest.raises(dns.exception.SyntaxError, match=message):
        parse_zone_file(text, ZONE, {'A'})


def test_zone_import_preview_then_create(initial_data, app, client, test_admin_user):
    with app.app_context():
        admin = User.query.filter_by(username=test_admin_user).one()
        admin_id, version = admin.id, admin.session_version
        db.session.add(Setting('deny_domain_override', True))
        db.session.commit()
    with client.session_transaction() as session:
        session['_user_id'] = str(admin_id)
        session['_fresh'] = True
        session['session_version'] = version

    page = client.get('/domain/add')
    form = html.fromstring(page.data).xpath('//form[.//input[@name="domain_name"]]')[0]
    data = dict(form.form_values())
    data.update(domain_name=ZONE, domain_template='import', import_action='preview')
    with (
        patch('powerdnsadmin.routes.zone_import.fetch_json') as create,
        patch.object(Domain, 'is_overriding', return_value='example'),
    ):
        blocked = client.post('/zone-file-import/', data={**data, 'zone_text': ZONE_TEXT})
        assert blocked.status_code == 400
        assert b'already exists as a record in a parent zone' in blocked.data

        oversized = client.post('/zone-file-import/', data={
            **data, 'domain_override': 'on', 'zone_text': ZONE_TEXT + ';' + 'x' * MAX_ZONE_FILE_BYTES,
        })
        assert oversized.status_code == 400
        assert b'128 KiB or smaller' in oversized.data

        zone_file = ZONE_TEXT + ('; padding ' + 'x' * 68 + '\n') * 1640
        assert len(zone_file.encode()) <= MAX_ZONE_FILE_BYTES
        assert len(zone_file.replace('\n', '\r\n').encode()) > MAX_ZONE_FILE_BYTES
        preview = client.post('/zone-file-import/', data={
            **data, 'domain_override': 'on', 'zone_file': (BytesIO(zone_file.encode()), 'zone.db'),
        })
        assert preview.status_code == 200
        assert b'Import preview' in preview.data
        assert b'192.0.2.80' in preview.data
        create.assert_not_called()

        form = html.fromstring(preview.data).xpath('//form[.//input[@name="import_token"]]')[0]
        confirmed = dict(form.form_values())
        assert confirmed['domain_override'] == 'on'
        confirmed['import_action'] = 'create'
        confirmed['zone_text'] = confirmed['zone_text'].replace('\n', '\r\n')
        changed = client.post('/zone-file-import/', data={
            **confirmed, 'zone_text': confirmed['zone_text'].replace('192.0.2.80', '192.0.2.90'),
        })
        assert changed.status_code == 400
        assert b'input changed' in changed.data
        create.assert_not_called()

        create.return_value = {
            'name': f'{ZONE}.', 'kind': 'Native', 'masters': [], 'dnssec': False,
            'serial': 1, 'notified_serial': 1, 'last_check': 0, 'account': '',
        }
        created = client.post('/zone-file-import/', data=confirmed)
        assert created.status_code == 303, html.fromstring(created.data).xpath('//*[@role="alert"]/text()')
        payload = create.call_args.kwargs['data']
        assert payload['name'] == f'{ZONE}.'
        assert any(rrset['name'] == f'www.{ZONE}.' and len(rrset['records']) == 2 for rrset in payload['rrsets'])
        create.assert_called_once()

        existing = client.post('/zone-file-import/', data=confirmed)
        assert existing.status_code == 400
        assert b'This zone already exists.' in existing.data
        create.assert_called_once()

    with app.app_context():
        zone = Domain.query.filter_by(name=ZONE).one()
        assert DomainUser.query.filter_by(domain_id=zone.id, user_id=admin_id).one()


    history = client.get('/admin/history_table', query_string={'domain_name_filter': ZONE})
    assert history.status_code == 200
    assert f'Import BIND zone {ZONE}'.encode() in history.data
