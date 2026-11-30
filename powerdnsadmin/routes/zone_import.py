"""Preview a zone file and create a new zone with its validated RRsets."""

import json
from hashlib import sha256
from urllib.parse import urljoin

import dns.exception
import dns.name
from flask import Blueprint, current_app, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from itsdangerous import BadData, URLSafeTimedSerializer
from requests import RequestException
from sqlalchemy.exc import SQLAlchemyError

from powerdnsadmin.decorators import can_create_domain
from powerdnsadmin.lib.utils import fetch_json, to_idna
from powerdnsadmin.models.account import Account
from powerdnsadmin.models.base import db
from powerdnsadmin.models.domain import Domain
from powerdnsadmin.models.domain_template import DomainTemplate
from powerdnsadmin.models.domain_user import DomainUser
from powerdnsadmin.models.history import History
from powerdnsadmin.models.setting import Setting
from powerdnsadmin.services.zone_import import MAX_ZONE_FILE_BYTES, parse_zone_file

from .domain import before_request

zone_import_bp = Blueprint('zone_import', __name__, url_prefix='/zone-file-import')
zone_import_bp.before_request(before_request)


def _read_zone_file():
    upload = request.files.get('zone_file')
    pasted = request.form.get('zone_text', '')
    if upload and pasted.strip():
        raise ValueError('Upload a file or paste zone text.')
    if upload:
        data = upload.stream.read(MAX_ZONE_FILE_BYTES + 1)
        if len(data) > MAX_ZONE_FILE_BYTES:
            raise ValueError('Zone files must be 128 KiB or smaller.')
        text = data.decode('utf-8-sig')
    else:
        text = pasted.removeprefix('\ufeff')
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if len(text.encode('utf-8')) > MAX_ZONE_FILE_BYTES:
        raise ValueError('Zone files must be 128 KiB or smaller.')
    if not text.strip():
        raise ValueError('Upload or paste a BIND zone file.')
    return text


def _create_payload(form, accounts, elevated, catalogs, domain, settings, text):
    try:
        name = to_idna(form.get('domain_name', '').strip().removesuffix('.'), 'encode').lower()
        origin = dns.name.from_text(name)
    except (dns.exception.DNSException, UnicodeError, ValueError) as exc:
        raise ValueError('Enter a valid zone name.') from exc
    if origin == dns.name.root or any(char.isspace() or char == '\\' for char in name):
        raise ValueError('Enter a valid zone name.')
    kind = form.get('radio_type')
    if kind not in {'native', 'primary'}:
        raise ValueError('Zone files can be imported into new Native and Primary zones.')
    account_id = form.get('accountid')
    account = next((account for account in accounts if str(account.id) == account_id), None)
    if account is None and (not elevated or account_id != '0'):
        raise ValueError('Please use a valid account.')
    catalog = form.get('catalog_name')
    if catalog and catalog not in {zone.name for zone in catalogs}:
        raise ValueError('Please use a valid catalog zone.')
    if Domain.query.filter_by(name=name).first() is not None:
        raise ValueError('This zone already exists.')
    if (settings.get('deny_domain_override') and not (elevated and form.get('domain_override'))
            and domain.is_overriding(name)):
        raise ValueError('The zone already exists as a record in a parent zone.')

    is_reverse = name in {'ip6.arpa', 'in-addr.arpa'} or name.endswith(('.ip6.arpa', '.in-addr.arpa'))
    zone_type = Setting.ZONE_TYPE_REVERSE if is_reverse else Setting.ZONE_TYPE_FORWARD
    allowed = settings.get_supported_record_types(zone_type)
    parsed = parse_zone_file(text, name, allowed, import_apex_ns=bool(form.get('import_apex_ns')))
    soa_edit = form.get('radio_type_soa_edit_api')
    payload = {
        'name': origin.to_text(),
        'kind': kind,
        'account': account.name if account else '',
        'soa_edit_api': {'OFF': '', 'INCREASE': 'INCREASE', 'EPOCH': 'EPOCH'}.get(soa_edit, 'DEFAULT'),
        'rrsets': parsed.rrsets,
    }
    if catalog:
        payload['catalog'] = catalog
    return payload, parsed


def _create_zone(domain, settings, payload):
    result = fetch_json(
        urljoin(domain.PDNS_STATS_URL, domain.API_EXTENDED_URL + '/servers/localhost/zones'),
        method='POST',
        data=payload,
        headers={'X-API-Key': domain.PDNS_API_KEY, 'Content-Type': 'application/json'},
        timeout=int(settings.get('pdns_api_timeout')),
        verify=settings.get('verify_ssl_connections'),
    )
    if result.get('http_code') == 409:
        raise ValueError('This zone already exists.')
    if 'error' in result:
        raise ValueError(result['error'])
    return result


@zone_import_bp.post('/')
@login_required
@can_create_domain
def import_zone():
    form = request.form
    elevated = current_user.role.name in {'Administrator', 'Operator'}
    accounts = Account.query.order_by(Account.name).all() if elevated else current_user.get_accounts()
    catalogs = Domain.query.filter_by(type='Producer').order_by(Domain.name).all() if elevated else []
    text = form.get('zone_text', '')
    parsed = None
    token = None
    error = None
    status = 200
    try:
        if len(form.getlist('domain_name')) != 1:
            raise ValueError('A BIND zone file can be imported into one zone at a time.')
        text = _read_zone_file()
        settings = Setting()
        domain = Domain()
        payload, parsed = _create_payload(form, accounts, elevated, catalogs, domain, settings, text)
        if not parsed.rrsets:
            raise ValueError('The file contains no importable records.')

        fingerprint = sha256(json.dumps([current_user.get_id(), payload, parsed.omitted], sort_keys=True).encode()).hexdigest()
        signer = URLSafeTimedSerializer(current_app.secret_key, salt='zone-file-import')
        token = signer.dumps(fingerprint)
        if form.get('import_action') == 'create':
            try:
                matches = signer.loads(form.get('import_token', ''), max_age=900) == fingerprint
            except BadData:
                matches = False
            if not matches:
                raise ValueError('The preview expired or the input changed. Review the new preview before creating the zone.')

            created = _create_zone(domain, settings, payload)
            try:
                sync = domain.add_domain_to_powerdns_admin(domain=created, do_commit=False)
                if sync['status'] != 'ok':
                    raise RuntimeError('Zone synchronization failed')
                zone = Domain.query.filter_by(name=payload['name'].rstrip('.')).one()
                db.session.add(DomainUser(zone.id, current_user.id))
                History(
                    msg=f'Import BIND zone {zone.name}',
                    detail=json.dumps({'domain': zone.name, 'add_rrsets': [{**rrset, 'changetype': 'REPLACE'} for rrset in parsed.rrsets], 'del_rrsets': []}),
                    created_by=current_user.username,
                    domain_id=zone.id,
                ).add()
            except (RuntimeError, SQLAlchemyError, KeyError, TypeError):
                db.session.rollback()
                current_app.logger.exception('Imported zone could not be synchronized in PowerDNS-Admin')
                return render_template(
                    'errors/400.html',
                    msg='PowerDNS created the zone, but PowerDNS-Admin could not finish synchronization. Check the dashboard before retrying.',
                ), 400
            return redirect(url_for('domain.domain', domain_name=zone.name), code=303)
    except UnicodeError:
        error = 'The zone file must be UTF-8 text.'
        status = 400
    except (ValueError, dns.exception.DNSException) as exc:
        error = str(exc)
        status = 400
    except (RequestException, RuntimeError):
        current_app.logger.exception('Could not confirm the zone import in PowerDNS')
        error = 'Could not confirm the import in PowerDNS. Check whether the zone exists before retrying.'
        status = 502

    return render_template(
        'domain_add.html',
        accounts=accounts, catalog_zones=catalogs, domain_override_toggle=elevated,
        templates=DomainTemplate.query.all(),
        import_form=form, import_text=text, import_preview=parsed, import_token=token, import_error=error,
    ), status
