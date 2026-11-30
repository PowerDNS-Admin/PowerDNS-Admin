from lxml import html

from powerdnsadmin.models.account import Account
from powerdnsadmin.models.base import db
from powerdnsadmin.models.domain import Domain
from powerdnsadmin.models.domain_template import DomainTemplate
from powerdnsadmin.models.domain_template_record import DomainTemplateRecord
from powerdnsadmin.models.domain_user import DomainUser
from powerdnsadmin.models.history import History


def test_domain_add_page_renders_for_administrator(logged_in_admin_client):
    response = logged_in_admin_client.get('/domain/add')
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'Traceback' not in body
    assert 'TemplateNotFound' not in body
    assert 'login-card-body' not in body
    assert 'id="domain_name"' in body
    assert 'name="radio_type"' in body


def test_user_profile_page_renders_for_administrator(logged_in_admin_client):
    response = logged_in_admin_client.get('/user/profile')
    body = response.get_data(as_text=True)

    assert response.status_code == 200
    assert 'Traceback' not in body
    assert 'TemplateNotFound' not in body
    assert 'login-card-body' not in body
    assert 'Profile Editor' in body
    assert 'name="firstname"' in body


def test_bulk_zone_creation_reuses_settings_and_reports_partial_failure(
        app, logged_in_admin_client):
    client = logged_in_admin_client
    with app.app_context():
        account = Account(name='bulk-zone-account')
        template = DomainTemplate(name='bulk-zone-template')
        template.records.append(DomainTemplateRecord(
            name='www', type='A', ttl=300, data='192.0.2.10', status=True,
        ))
        db.session.add_all([account, template])
        db.session.commit()
        account_id, template_id = account.id, template.id

    page = html.fromstring(client.get('/domain/add').data)
    form = {
        '_csrf_token': page.xpath('//input[@name="_csrf_token"]/@value')[0],
        'accountid': str(account_id),
        'radio_type': 'primary',
        'domain_template': str(template_id),
        'radio_type_soa_edit_api': 'INCREASE',
    }
    names = ['bulk-one.example', 'bulk-two.example']
    duplicate = client.post('/domain/add', data={
        **form, 'domain_name': [names[0], names[0].upper() + '.'],
    })
    assert duplicate.status_code == 400
    assert b'This name appears more than once.' in duplicate.data

    response = client.post('/domain/add', data={**form, 'domain_name': names})
    assert response.status_code == 302

    third = 'bulk-three.example'
    partial = client.post('/domain/add', data={**form, 'domain_name': [names[0], third]})
    assert partial.status_code == 400
    assert b'bulk-one.example: Zone already exists' in partial.data
    assert b'Zones created: bulk-three.example' in partial.data

    with app.app_context():
        for name in [*names, third]:
            zone = Domain.query.filter_by(name=name).one()
            assert zone.account_id == account_id
            assert DomainUser.query.filter_by(domain_id=zone.id).count() == 1
            assert History.query.filter_by(domain_id=zone.id, msg=f'Add zone {name}').count() == 1

            remote = Domain().get_domain_info(name)
            assert remote['kind'] in {'Master', 'Primary'}
            assert remote['soa_edit_api'] == 'INCREASE'
            assert any(
                rrset['name'] == f'www.{name}.'
                and rrset['type'] == 'A'
                and rrset['records'][0]['content'] == '192.0.2.10'
                for rrset in remote['rrsets']
            )
