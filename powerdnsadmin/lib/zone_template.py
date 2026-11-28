"""Expand the new zone name when applying a zone template."""

ZONE_VARIABLE = '${zone}'


def expand_record_name(name, zone):
    """Expand a template owner and keep it relative for the record writer."""
    if ZONE_VARIABLE not in name:
        return name

    expanded = name.replace(ZONE_VARIABLE, zone)
    if name.rstrip('.').endswith(ZONE_VARIABLE):
        owner = expanded.rstrip('.')
        if owner == zone:
            return '@'
        return owner.removesuffix('.' + zone)
    return expanded


def expand_record_data(data, record_type, zone):
    """Expand the zone token and serialize a bare TXT token as a string."""
    if record_type == 'TXT' and data.strip() == ZONE_VARIABLE:
        return f'"{zone}"'
    return data.replace(ZONE_VARIABLE, zone)
