"""Search for and manage PTR records in managed zones."""

import json
import re
from hashlib import sha256
from ipaddress import ip_address

import dns.exception
import dns.name
from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required

from powerdnsadmin.models.history import History
from powerdnsadmin.models.record import Record
from powerdnsadmin.models.setting import Setting
from powerdnsadmin.services.ptr import lookup_ptr

from .domain import before_request

ptr_bp = Blueprint('ptr', __name__, url_prefix='/ptr-helper')
ptr_bp.before_request(before_request)

_HOST_LABEL = re.compile(rb'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', re.IGNORECASE)
_READ_ONLY_KINDS = {'slave', 'secondary', 'producer', 'consumer'}


def _hostname(value):
    if not value or len(value.removesuffix('.')) > 253 or '\\' in value:
        raise ValueError('Enter a valid target hostname.')
    try:
        name = dns.name.from_text(value)
    except (dns.exception.DNSException, UnicodeError) as exc:
        raise ValueError('Enter a valid target hostname.') from exc
    if len(name.labels) < 2 or not all(_HOST_LABEL.fullmatch(label) for label in name.labels[:-1]):
        raise ValueError('Enter a valid target hostname.')
    return name.to_text()


def _can_access(zone):
    return current_user.role.name in {'Administrator', 'Operator'} or zone.is_valid_access(current_user.id)


def _can_write(result):
    zone = result.zone
    if zone is None or result.issue is not None or zone.type.lower() in _READ_ONLY_KINDS:
        return False

    name = zone.name.lower().rstrip('.')
    is_reverse = name in {'in-addr.arpa', 'ip6.arpa'} or name.endswith(('.in-addr.arpa', '.ip6.arpa'))
    zone_type = Setting.ZONE_TYPE_REVERSE if is_reverse else Setting.ZONE_TYPE_FORWARD
    return 'PTR' in Setting().get_supported_record_types(zone_type)


def _revision(rrset):
    return sha256(json.dumps(rrset, sort_keys=True).encode()).hexdigest() if rrset else ''


def _save_ptr(result, record, hostnames, ttl):
    previous = result.rrset
    rrset = {
        'name': result.record_name,
        'type': 'PTR',
        'ttl': ttl,
        'changetype': 'REPLACE' if previous else 'EXTEND',
        'records': (
            [{**entry, 'content': name} for entry, name in zip(previous['records'], hostnames, strict=True)]
            if previous else [{'content': hostnames[0], 'disabled': False}]
        ),
    }
    zone = result.zone
    response = record.apply_rrsets(zone.name, {'rrsets': [rrset]})
    if 'error' in response:
        current_app.logger.warning('PowerDNS refused to save a PTR to %s: %s', zone.name, response['error'])
        return False

    History(
        msg=f'Apply record changes to zone {zone.name}',
        detail=json.dumps({
            'domain': zone.name,
            'add_rrsets': [{**rrset, 'changetype': 'REPLACE'}],
            'del_rrsets': [{**previous, 'changetype': 'DELETE'}] if previous else [],
        }),
        created_by=current_user.username,
        domain_id=zone.id,
    ).add()
    record.update_db_serial(zone.name)
    return True


@ptr_bp.route('/', methods=['GET', 'POST'])
@login_required
def helper():
    form = request.form if request.method == 'POST' else request.args
    value = form.get('address', '').strip()
    targets = form.getlist('target') if request.method == 'POST' else []
    ttl_value = form.get('ttl', '')
    result = None
    error = None
    can_write = False
    revision = ''
    ttl_options = [(ttl, label) for ttl, label in Setting().get_ttl_options() if ttl is not None]

    if value or request.method == 'POST':
        try:
            if len(value) > 45 or '%' in value:
                raise ValueError
            address = ip_address(value)
        except ValueError:
            error = 'Enter a valid IPv4 or IPv6 address.'
        else:
            record = Record()
            try:
                result = lookup_ptr(address, record.get_rrsets, _can_access)
            except Exception:
                current_app.logger.exception('Could not look up the PTR in PowerDNS')
                error = 'Could not read the reverse records from PowerDNS.'
            else:
                revision = _revision(result.rrset)
                if result.rrset and result.rrset['ttl'] not in {ttl for ttl, _ in ttl_options}:
                    ttl = result.rrset['ttl']
                    ttl_options.insert(0, (ttl, f'{ttl} s'))
                can_write = _can_write(result) and bool(ttl_options)
                if request.method == 'POST':
                    if (not can_write or result.zone.name != form.get('zone')
                            or result.record_name != form.get('record_name')
                            or revision != form.get('revision', '')):
                        targets = []
                        ttl_value = ''
                        error = 'The PTR destination has changed or is unavailable. Review the lookup result.'
                    elif len(targets) != (len(result.rrset['records']) if result.rrset else 1):
                        targets = []
                        error = 'Enter a target hostname for each PTR record.'
                    elif ttl_value not in {str(ttl) for ttl, _ in ttl_options}:
                        error = 'Choose a TTL from the list.'
                    else:
                        try:
                            hostnames = [_hostname(target.strip()) for target in targets]
                            if len({name.lower() for name in hostnames}) != len(hostnames):
                                raise ValueError('Each target hostname must be unique.')
                        except ValueError as exc:
                            error = str(exc)
                        else:
                            try:
                                saved = _save_ptr(result, record, hostnames, int(ttl_value))
                            except Exception:
                                current_app.logger.exception('Could not complete the PTR update')
                                flash('Could not confirm the update. Check the current PTR records before retrying.',
                                      'warning')
                                return redirect(url_for('.helper', address=str(address)), code=303)
                            if saved:
                                flash('PTR record saved.', 'success')
                                return redirect(url_for('.helper', address=str(address)), code=303)
                            error = 'PowerDNS rejected the update. You can also open the zone editor.'

    if not targets and result and result.rrset:
        targets = [entry['content'] for entry in result.rrset['records']]
    selected_ttl = ttl_value or str(result.rrset['ttl'] if result and result.rrset else 3600)
    return render_template('ptr_helper.html', address=value, targets=targets or [''],
                           result=result, error=error, can_write=can_write, revision=revision,
                           ttl_options=ttl_options, selected_ttl=selected_ttl)
