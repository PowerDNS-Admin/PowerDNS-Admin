"""Find the managed destination of an IPv4 or IPv6 PTR record."""

import re
from dataclasses import dataclass, field
from ipaddress import IPv4Address

from powerdnsadmin.models.domain import Domain

_CLASSLESS_LABEL = re.compile(r'(\d{1,3})(?:-(\d{1,3})|[/_](2[5-9]|3[0-2]))')


@dataclass
class PtrLookup:
    owner: str
    candidates: list[str] = field(default_factory=list)
    classless_candidates: list[str] = field(default_factory=list)
    zone: Domain | None = None
    record_name: str | None = None
    rrset: dict | None = None
    issue: str | None = None


def _ancestors(name):
    labels = name.rstrip('.').lower().split('.')
    return ['.'.join(labels[index:]) for index in range(len(labels) - 1)]


def _classless_match(label, octet):
    match = _CLASSLESS_LABEL.fullmatch(label)
    if match is None:
        return False
    start, end, prefix = (int(value) if value else None for value in match.groups())
    if prefix is not None:
        size = 1 << (32 - prefix)
        if start % size:
            return False
        end = start + size - 1
    return start <= octet <= end <= 255


def _classless_candidates(address, owner, can_access):
    if not isinstance(address, IPv4Address):
        return []
    octet, parent = owner.rstrip('.').split('.', 1)
    return [
        zone.name for zone in Domain.query.filter(Domain.name.endswith('.' + parent)).order_by(Domain.name)
        if _classless_match(zone.name.split('.', 1)[0], int(octet))
        and zone.name.count('.') == parent.count('.') + 1
        and can_access(zone)
    ]


def lookup_ptr(address, get_rrsets, can_access):
    owner = address.reverse_pointer + '.'
    classless_candidates = _classless_candidates(address, owner, can_access)
    result = PtrLookup(owner, classless_candidates.copy(), classless_candidates)
    visited = set()
    zone_rrsets = {}

    while owner not in visited and len(visited) < 8:
        visited.add(owner)
        ancestors = _ancestors(owner)
        zones = {zone.name.lower(): zone for zone in Domain.query.filter(Domain.name.in_(ancestors))}
        zone = next((zones[name] for name in ancestors if name in zones), None)

        for name in ancestors:
            if name in zones and can_access(zones[name]) and zones[name].name not in result.candidates:
                result.candidates.append(zones[name].name)

        if zone is None:
            if len(visited) > 1:
                result.issue = 'The CNAME points outside the managed zones.'
            elif classless_candidates:
                result.issue = 'A classless zone matches this address, but the parent CNAME could not be confirmed.'
            return result

        if zone.name not in zone_rrsets:
            zone_rrsets[zone.name] = get_rrsets(zone.name)
        rrsets = zone_rrsets[zone.name]
        if not rrsets:
            result.issue = 'Could not read the authoritative zone from PowerDNS.'
            return result

        cut_names = {name + '.' for name in ancestors[:ancestors.index(zone.name.lower())]}
        if any(rrset['type'] == 'NS' and rrset['name'].lower() in cut_names
               and any(not record['disabled'] for record in rrset['records']) for rrset in rrsets):
            result.issue = 'This address is delegated to a zone outside PowerDNS-Admin.'
            return result

        at_owner = {rrset['type']: rrset for rrset in rrsets if rrset['name'].lower() == owner}
        cname = at_owner.get('CNAME')
        if cname:
            targets = [record['content'].rstrip('.').lower() + '.'
                       for record in cname['records'] if not record['disabled']]
            if len(targets) != 1:
                result.issue = 'A CNAME at the reverse name prevents creating a PTR there.'
                return result
            owner = targets[0]
            continue

        if can_access(zone):
            result.zone = zone
            result.record_name = owner
            result.rrset = at_owner.get('PTR')
            if (result.rrset is None and len(visited) == 1
                    and classless_candidates):
                result.issue = 'A classless zone matches this address, but the parent CNAME is missing.'
        return result

    result.issue = 'The reverse name has a CNAME loop or too many aliases.'
    return result
