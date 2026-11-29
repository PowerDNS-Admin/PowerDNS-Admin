"""Expand the new zone name when applying a zone template."""

ZONE_VARIABLE = '${zone}'


def expand_record_name(name, zone):
    """Expand a template owner and keep it relative for the record writer."""
    if ZONE_VARIABLE not in name:
        return name

    labels = name.rstrip('.').split('.')
    relative = '.'.join(label for label in labels if label != ZONE_VARIABLE)
    return relative.replace(ZONE_VARIABLE, zone) or '@'


def expand_record_data(data, record_type, zone):
    """Expand the zone token and serialize a bare TXT token as a string."""
    if record_type == 'TXT' and data.strip() == ZONE_VARIABLE:
        return f'"{zone}"'
    return data.replace(ZONE_VARIABLE, zone)
