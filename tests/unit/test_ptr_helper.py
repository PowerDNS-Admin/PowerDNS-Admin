from ipaddress import ip_address
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from lxml import html

from powerdnsadmin.models.base import db
from powerdnsadmin.models.domain import Domain
from powerdnsadmin.models.record import Record
from powerdnsadmin.models.setting import Setting
from powerdnsadmin.models.user import User
from powerdnsadmin.routes.ptr import _can_write, _hostname
from powerdnsadmin.services.ptr import PtrLookup, lookup_ptr

PARENT = '2.0.192.in-addr.arpa'
CLASSLESS = f'128/26.{PARENT}'
UNCONFIRMED = f'192-255.{PARENT}'
IPV6_ZONE = '4.8.9.1.8.b.d.0.1.0.0.2.ip6.arpa'


def rrset(name, kind, target):
    return {'name': name + '.', 'type': kind, 'ttl': 300,
            'records': [{'content': target + '.', 'disabled': False}]}


@pytest.fixture
def reverse_zones(initial_data, app):
    with app.app_context():
        for name in (PARENT, CLASSLESS, UNCONFIRMED, IPV6_ZONE):
            if Domain.query.filter_by(name=name).first() is None:
                db.session.add(Domain(name=name, type='Native', serial=1))
        db.session.commit()
    return {
        PARENT: [
            rrset(PARENT, 'NS', 'ns.example.test'),
            rrset(f'129.{PARENT}', 'CNAME', f'129.{CLASSLESS}'),
            rrset(f'130.{PARENT}', 'CNAME', f'130.{CLASSLESS}'),
        ],
        CLASSLESS: [
            rrset(CLASSLESS, 'NS', 'ns.example.test'),
            rrset(f'129.{CLASSLESS}', 'PTR', 'existing.example.test'),
        ],
        UNCONFIRMED: [rrset(UNCONFIRMED, 'NS', 'ns.example.test')],
        IPV6_ZONE: [rrset(IPV6_ZONE, 'NS', 'ns.example.test')],
    }


@pytest.mark.parametrize(('address', 'zone', 'owner_prefix'), [
    ('192.0.2.129', CLASSLESS, '129.'),
    ('192.0.2.11', PARENT, '11.'),
    ('2001:db8:1984::42', IPV6_ZONE, '2.4.'),
])
def test_find_destination(app, reverse_zones, address, zone, owner_prefix):
    ip = ip_address(address)
    with app.app_context():
        result = lookup_ptr(ip, reverse_zones.__getitem__, lambda _zone: True)
        assert result.zone.name == zone
        assert result.record_name.startswith(owner_prefix)
        assert result.issue is None
        if address == '192.0.2.129':
            assert result.rrset['records'][0]['content'] == 'existing.example.test.'
        else:
            assert result.record_name == ip.reverse_pointer + '.'


def test_classless_name_without_cname_does_not_enable_creation(app, reverse_zones):
    with app.app_context():
        result = lookup_ptr(ip_address('192.0.2.200'), reverse_zones.__getitem__, lambda _zone: True)
        assert result.classless_candidates == [UNCONFIRMED]
        assert 'parent CNAME is missing' in result.issue


def test_inaccessible_destination_does_not_fall_back_to_parent(app, reverse_zones):
    with app.app_context():
        result = lookup_ptr(ip_address('192.0.2.129'), reverse_zones.__getitem__,
                            lambda zone: zone.name != CLASSLESS)
        assert result.candidates == [PARENT]
        assert result.zone is None
        assert result.rrset is None


def test_unmanaged_ns_cut_prevents_creation(app, reverse_zones):
    reverse_zones[PARENT].append(rrset(f'15.{PARENT}', 'NS', 'external.example.test'))
    with app.app_context():
        result = lookup_ptr(ip_address('192.0.2.15'), reverse_zones.__getitem__, lambda _zone: True)
        assert result.zone is None
        assert 'delegated' in result.issue


def test_create_ptr_rechecks_destination_and_never_replaces_existing_rrset(
    app, client, reverse_zones, test_admin_user,
):
    with app.app_context():
        admin = User.query.filter_by(username=test_admin_user).one()
        user_id, session_version = admin.id, admin.session_version
    with client.session_transaction() as session:
        session['_user_id'] = str(user_id)
        session['_fresh'] = True
        session['session_version'] = session_version

    with (
        patch.object(Record, 'get_rrsets', side_effect=reverse_zones.__getitem__),
        patch.object(Record, 'apply_rrsets', return_value={}) as apply,
        patch.object(Record, 'update_db_serial'),
    ):
        page = client.get('/ptr-helper/', query_string={'address': '192.0.2.130'})
        form = html.fromstring(page.data).xpath('//form[@method="post" and .//input[@name="record_name"]]')[0]
        post_data = dict(form.form_values())
        post_data.update(target='new.example.test', ttl='3600')

        forged = client.post('/ptr-helper/', data={**post_data, 'zone': PARENT})
        assert b'The PTR destination has changed' in forged.data
        apply.assert_not_called()

        response = client.post('/ptr-helper/', data=post_data)
        assert response.status_code == 303
        apply.assert_called_once_with(CLASSLESS, {'rrsets': [{
            'name': f'130.{CLASSLESS}.', 'type': 'PTR', 'ttl': 3600,
            'changetype': 'EXTEND', 'records': [{'content': 'new.example.test.', 'disabled': False}],
        }]})

        apply.reset_mock()
        reverse_zones[CLASSLESS].append(rrset(f'130.{CLASSLESS}', 'PTR', 'concurrent.example.test'))
        response = client.post('/ptr-helper/', data=post_data)
        assert b'concurrent.example.test.' in response.data
        apply.assert_not_called()


        other_record = {'content': 'disabled.example.test.', 'disabled': True}
        reverse_zones[CLASSLESS][-1]['records'].append(other_record)
        page = client.get('/ptr-helper/', query_string={'address': '192.0.2.130'})
        form = html.fromstring(page.data).xpath('//form[@method="post" and .//input[@name="record_name"]]')[0]
        assert [value for name, value in form.form_values() if name == 'target'] == [
            'concurrent.example.test.', 'disabled.example.test.',
        ]
        edit_data = dict(form.form_values())
        edit_data.update(target=['edited.example.test', 'disabled.example.test.'])

        stale = client.post('/ptr-helper/', data={**edit_data, 'revision': 'stale'})
        assert b'The PTR destination has changed' in stale.data
        apply.assert_not_called()

        response = client.post('/ptr-helper/', data=edit_data)
        assert response.status_code == 303
        apply.assert_called_once_with(CLASSLESS, {'rrsets': [{
            'name': f'130.{CLASSLESS}.', 'type': 'PTR', 'ttl': 300, 'changetype': 'REPLACE',
            'records': [{'content': 'edited.example.test.', 'disabled': False}, other_record],
        }]})


def test_ptr_target_at_dns_name_length_limit():
    hostname = '.'.join(('a' * 63, 'b' * 63, 'c' * 63, 'd' * 61))
    assert _hostname(hostname) == hostname + '.'
    assert _hostname(hostname + '.') == hostname + '.'
    with pytest.raises(ValueError, match='valid target hostname'):
        _hostname(hostname + 'd.')


@pytest.mark.parametrize(('zone_name', 'zone_type'), [
    (CLASSLESS, Setting.ZONE_TYPE_REVERSE),
    (IPV6_ZONE, Setting.ZONE_TYPE_REVERSE),
    ('ptr.example.test', Setting.ZONE_TYPE_FORWARD),
])
def test_ptr_write_uses_destination_zone_policy(zone_name, zone_type):
    destination = SimpleNamespace(name=zone_name, type='Native')
    result = PtrLookup('129.2.0.192.in-addr.arpa.', zone=destination)
    with patch.object(Setting, 'get_supported_record_types', return_value=[]) as policy:
        assert not _can_write(result)
        policy.assert_called_once_with(zone_type)
