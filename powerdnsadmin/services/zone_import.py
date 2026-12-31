"""Validate BIND zone data and prepare PowerDNS RRsets for a new zone."""

from dataclasses import dataclass, field

import dns.exception
import dns.name
import dns.rdataclass
import dns.rdatatype
import dns.tokenizer
import dns.zone
import dns.zonefile

MAX_ZONE_FILE_BYTES = 128 * 1024
_MANAGED_TYPES = {'SOA', 'DNSKEY', 'RRSIG', 'NSEC', 'NSEC3', 'NSEC3PARAM', 'ZONEMD'}


class _StrictZoneReader(dns.zonefile.Reader):
    def _eat_line(self):
        # dnspython normally skips owners outside the zone in this hook.
        raise dns.exception.SyntaxError(f'Record owner {self.last_name} is outside the new zone')


@dataclass
class ZoneImport:
    rrsets: list[dict] = field(default_factory=list)
    omitted: list[dict] = field(default_factory=list)


def parse_zone_file(text, zone_name, allowed_types, import_apex_ns=False):
    origin = dns.name.from_text(zone_name)
    zone = dns.zone.Zone(origin, relativize=False)
    with zone.writer(replacement=True) as transaction:
        reader = _StrictZoneReader(
            dns.tokenizer.Tokenizer(text, 'Zone file'), dns.rdataclass.IN, transaction,
            allow_directives={'$ORIGIN', '$TTL'},
        )
        reader.read()

    result = ZoneImport()
    for owner, rdataset in zone.iterate_rdatasets():
        record_type = dns.rdatatype.to_text(rdataset.rdtype)
        name = owner.to_text()
        if record_type in _MANAGED_TYPES:
            reason = 'Managed by PowerDNS'
        elif owner == origin and record_type == 'NS' and not import_apex_ns:
            reason = 'Use the normal zone defaults for apex NS'
        elif record_type not in allowed_types:
            reason = 'Record type disabled for this zone'
        else:
            result.rrsets.append({
                'name': name,
                'type': record_type,
                'ttl': rdataset.ttl,
                'records': [
                    {'content': rdata.to_text(origin=origin, relativize=False), 'disabled': False}
                    for rdata in rdataset
                ],
            })
            continue
        result.omitted.append({'name': name, 'type': record_type, 'reason': reason})
    return result
