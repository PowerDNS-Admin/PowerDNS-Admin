from functools import partial
from urllib.parse import urljoin
from uuid import uuid4

import pytest
import requests
from lxml import html

from powerdnsadmin.models.account import Account
from powerdnsadmin.models.base import db
from powerdnsadmin.models.domain import Domain
from powerdnsadmin.models.domain_template import DomainTemplate
from powerdnsadmin.models.domain_template_record import DomainTemplateRecord
from powerdnsadmin.models.domain_user import DomainUser
from powerdnsadmin.models.history import History
from powerdnsadmin.models.record import Record


def csrf_token(response):
    return html.fromstring(response.data).xpath('//input[@name="_csrf_token"]/@value')[0]


@pytest.fixture
def bulk_zone_names(app, initial_data, request):
    suffix = uuid4().hex
    names = [f'bulk-{index}-{suffix}.example' for index in range(4)]
    with app.app_context():
        domain = Domain()
        zones_url = urljoin(domain.PDNS_STATS_URL, domain.API_EXTENDED_URL + '/servers/localhost/zones/')
        headers = {'X-API-Key': domain.PDNS_API_KEY}

    def delete_zone(name):
        response = requests.delete(zones_url + name + '.', headers=headers, timeout=5)
        assert response.status_code in {204, 404}

    for name in names:
        request.addfinalizer(partial(delete_zone, name))
    return names


def test_bulk_zone_creation_reuses_settings_and_reports_partial_failure(
        app, client, bulk_zone_names, monkeypatch):
    with app.app_context():
        account = Account(name='bulk-zone-account')
        template = DomainTemplate(name='bulk-zone-template')
        template.records.append(DomainTemplateRecord(
            name='www', type='A', ttl=300, data='192.0.2.10', status=True, comment='Shared template comment',
        ))
        db.session.add_all([account, template])
        db.session.commit()
        account_id, template_id = account.id, template.id

    login_page = client.get('/login')
    login = client.post('/login', data={
        '_csrf_token': csrf_token(login_page),
        'username': app.config['TEST_ADMIN_USER'],
        'password': app.config['TEST_ADMIN_PASSWORD'],
        'auth_method': 'LOCAL',
    })
    assert login.status_code == 302
    form = {
        '_csrf_token': csrf_token(client.get('/domain/add')),
        'accountid': str(account_id),
        'radio_type': 'primary',
        'domain_template': str(template_id),
        'radio_type_soa_edit_api': 'INCREASE',
    }
    first, second, third, uncertain = bulk_zone_names
    names = [first, second]
    duplicate = client.post('/domain/add', data={
        **form, 'domain_name': [names[0], names[0].upper() + '.'],
    })
    assert duplicate.status_code == 400
    assert b'This name appears more than once.' in duplicate.data

    bad_name = client.post('/domain/add', data={
        **form, 'domain_name': [first, second + '..'],
    })
    assert bad_name.status_code == 400
    assert b'Enter a valid zone name' in bad_name.data

    apply_records = Record.apply

    def apply_with_edit(record, domain_name, submitted_records):
        result = apply_records(record, domain_name, submitted_records)
        if domain_name == first:
            template_record = DomainTemplateRecord.query.filter_by(template_id=template_id).one()
            template_record.comment = 'Updated template comment'
            db.session.commit()
        return result

    with monkeypatch.context() as patches:
        patches.setattr(Record, 'apply', apply_with_edit)
        response = client.post('/domain/add', data={**form, 'domain_name': [first + '.', second]})
    assert response.status_code == 302

    sync_zone = Domain.add_domain_to_powerdns_admin

    def sync_with_failure(domain, domain_dict):
        if domain_dict['name'] == uncertain + '.':
            raise TimeoutError('simulated synchronization timeout')
        return sync_zone(domain, domain_dict=domain_dict)

    with monkeypatch.context() as patches:
        patches.setattr(Domain, 'add_domain_to_powerdns_admin', sync_with_failure)
        partial = client.post('/domain/add', data={
            **form, 'domain_name': [first, uncertain, third],
        })
    assert partial.status_code == 400
    assert f'{first}: Zone already exists'.encode() in partial.data
    assert f'Zones created: {third}'.encode() in partial.data
    assert f'Creation could not be confirmed for: {uncertain}'.encode() in partial.data
    assert html.fromstring(partial.data).xpath('//input[@name="domain_name"]/@value') == [first]

    with app.app_context():
        assert Domain.query.filter_by(name=uncertain).first() is None
        assert Domain().get_domain_info(uncertain)['name'] == uncertain + '.'
        for name in [*names, third]:
            zone = Domain.query.filter_by(name=name).one()
            assert zone.account_id == account_id
            assert DomainUser.query.filter_by(domain_id=zone.id).count() == 1
            assert History.query.filter_by(domain_id=zone.id, msg=f'Add zone {name}').count() == 1

            remote = Domain().get_domain_info(name)
            assert remote['kind'] in {'Master', 'Primary'}
            assert remote['soa_edit_api'] == 'INCREASE'
            comment = 'Updated template comment' if name == third else 'Shared template comment'
            assert any(
                rrset['name'] == f'www.{name}.'
                and rrset['type'] == 'A'
                and rrset['records'][0]['content'] == '192.0.2.10'
                and rrset['comments'][0]['content'] == comment
                for rrset in remote['rrsets']
            )
