import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from lxml import html

from powerdnsadmin.models.account import Account
from powerdnsadmin.models.base import db
from powerdnsadmin.models.domain import Domain
from powerdnsadmin.models.user import User


def test_zone_sync_updates_catalog_for_existing_zone(app):
    domain = SimpleNamespace(
        name='member.example',
        master='[]',
        type='NATIVE',
        serial=1,
        notified_serial=1,
        last_check=0,
        dnssec=0,
        catalog='old-catalog.example',
        account_id=None,
    )
    data = {
        'masters': [],
        'kind': 'NATIVE',
        'serial': 1,
        'notified_serial': 1,
        'last_check': False,
        'dnssec': False,
        'catalog': 'new-catalog.example.',
    }

    with app.app_context():
        Domain.update_pdns_admin_domain(
            None, domain, account_id=None, data=data, do_commit=False)

    assert domain.catalog == 'new-catalog.example'


def test_zone_creation_without_catalog_is_backward_compatible(initial_data,
                                                               app, client):
    with app.app_context():
        admin_id = User.query.filter_by(
            username=app.config['TEST_ADMIN_USER']).one().id
        account = Account(name='zone-form-account')
        db.session.add(account)
        db.session.add(Domain(name='zone-form-existing.example', type='Native', serial=1))
        db.session.commit()
        account_id, account_name = account.id, account.name

    with client.session_transaction() as session:
        session['_user_id'] = str(admin_id)
        session['_fresh'] = True
        session['session_version'] = 0

    form_response = client.get('/domain/add')
    csrf_token = re.search(
        rb'name="_csrf_token" value="([^"]+)"',
        form_response.data,
    ).group(1).decode()

    form_data = {
        '_csrf_token': csrf_token,
        'domain_name': 'catalog-compatibility.example',
        'radio_type': 'native',
        'domain_template': '0',
        'radio_type_soa_edit_api': 'DEFAULT',
        'accountid': '0',
    }

    with (
        patch.object(Domain, 'add', return_value={'status': 'error', 'msg': 'expected test response'}) as add_zone,
        patch.object(Domain, 'assoc_account', return_value={'status': 'ok'}) as change_account,
    ):
        change_url = '/domain/setting/zone-form-existing.example/change_account'
        change_form = {'_csrf_token': csrf_token}
        for value in ('1.0', '-1', '2147483648', str(account_id + 1)):
            response = client.post('/domain/add', data={**form_data, 'accountid': value})
            assert response.status_code == 400
            response = client.post(change_url, data={**change_form, 'accountid': value})
            assert response.status_code == 400
        add_zone.assert_not_called()
        change_account.assert_not_called()

        for value, expected_id, expected_name in [('0', 0, ''), (str(account_id), account_id, account_name)]:
            response = client.post('/domain/add', data={**form_data, 'accountid': value})
            assert response.status_code == 400
            assert add_zone.call_args.kwargs['catalog_name'] is None
            assert add_zone.call_args.kwargs['account_name'] == expected_name
            response = client.post(change_url, data={**change_form, 'accountid': value})
            assert response.status_code == 302
            assert change_account.call_args.args == (expected_id,)


def test_powerdns_payload_omits_unselected_catalog(app):
    with app.app_context(), \
            patch('powerdnsadmin.models.domain.Setting') as setting, \
            patch('powerdnsadmin.models.domain.utils.fetch_json',
                  return_value={}) as fetch_json, \
            patch.object(Domain, 'add_domain_to_powerdns_admin'):
        setting.return_value.get.side_effect = {
            'pdns_api_url': 'http://powerdns.test',
            'pdns_api_key': 'test-key',
            'pdns_api_timeout': 5,
            'verify_ssl_connections': False,
        }.get

        result = Domain().add(
            domain_name='catalog-compatibility.example',
            domain_type='native',
            soa_edit_api='DEFAULT',
        )

    assert result['status'] == 'ok'
    assert 'catalog' not in fetch_json.call_args.kwargs['data']


def test_catalog_templates_use_adminlte_4_and_bootstrap_5_markup():
    domain = Path('powerdnsadmin/templates/domain.html').read_text()
    domain_add = Path('powerdnsadmin/templates/domain_add.html').read_text()
    domain_setting = Path(
        'powerdnsadmin/templates/domain_setting.html').read_text()

    assert 'id="catalog-members-card"' in domain
    assert 'id="tbl_catalog_members"' in domain
    assert 'data-bs-toggle="dropdown"' in domain
    assert 'dropdown-menu dropdown-menu-end' in domain
    assert 'class="visually-hidden"' in domain
    assert 'data-toggle="dropdown"' not in domain

    assert 'id="radio_type_producer" value="producer"' in domain_add
    assert 'name="catalog_name" id="selCatalog" class="form-select"' in domain_add
    assert '<strong>Producer</strong>' in domain_add

    assert 'class="card card-outline card-secondary shadow"' in domain_setting
    assert 'class="form-label" for="domain_catalog"' in domain_setting
    assert (
        'name="domain_catalog" id="domain_catalog" class="form-select"'
        in domain_setting
    )
    assert 'name="domain_catalog" class="form-control"' not in domain_setting


@pytest.mark.parametrize(('zone_type', 'has_member'), [
    ('Producer', True),
    ('Producer', False),
    ('Native', False),
])
def test_catalog_members_are_visible_outside_unsaved_changes_banner(
        initial_data, app, client, zone_type, has_member):
    zone_name = f'catalog-{zone_type.lower()}-{int(has_member)}.invalid'
    with app.app_context():
        zone = Domain(name=zone_name, type=zone_type)
        db.session.add(zone)
        if has_member:
            member = Domain(name='example.org', type='Master')
            member.catalog = zone.name
            db.session.add(member)
        db.session.commit()
        admin = User.query.filter_by(
            username=app.config['TEST_ADMIN_USER']).one()
        admin_id = admin.id
        session_version = admin.session_version or 0

    with client.session_transaction() as session:
        session['_user_id'] = str(admin_id)
        session['_fresh'] = True
        session['session_version'] = session_version

    with patch('powerdnsadmin.routes.domain.Record.get_rrsets', return_value=[{
        'name': zone_name + '.', 'type': 'SOA', 'ttl': 3600,
        'comments': [], 'records': [{
            'content': 'ns.invalid. hostmaster.invalid. 1 3600 600 86400 60',
            'disabled': False,
        }],
    }]):
        response = client.get('/domain/' + zone_name)

    assert response.status_code == 200
    document = html.fromstring(response.data)
    banner = document.get_element_by_id('unsaved-changes-banner')
    assert banner.get('aria-hidden') == 'true'
    cards = document.xpath('//*[@id="catalog-members-card"]')
    if zone_type != 'Producer':
        assert not cards
        return

    assert len(cards) == 1
    card = cards[0]
    assert not card.xpath('ancestor::*[@aria-hidden="true" or @hidden]')
    assert card.xpath(
        'ancestor::*[contains(concat(" ", normalize-space(@class), " "), '
        '" app-content ")]')
    rows = card.xpath('.//tbody/tr')
    assert len(rows) == int(has_member)
    if has_member:
        assert rows[0].xpath('.//a[normalize-space(.)="example.org"]/@href') == [
            '/domain/example.org']
        assert rows[0].xpath('.//a[normalize-space(.)="Zone Settings"]')
        assert rows[0].xpath('.//a[normalize-space(.)="Zone Changelog"]')
