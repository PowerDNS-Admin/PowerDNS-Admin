import pytest

from powerdnsadmin.lib.zone_template import expand_record_data, expand_record_name


@pytest.mark.parametrize(('name', 'expected'), [
    ('${zone}', '@'),
    ('${zone}.', '@'),
    ('mail.${zone}', 'mail'),
    ('${zone}.sub', 'sub'),
    ('${zone}.sub.', 'sub'),
    ('mail.${zone}.sub', 'mail.sub'),
    ('node-${zone}', 'node-example.org'),
    ('_sip._tcp.${zone}.', '_sip._tcp'),
    ('www', 'www'),
    ('@', '@'),
])
def test_template_owner_is_relative_after_expansion(name, expected):
    assert expand_record_name(name, 'example.org') == expected


@pytest.mark.parametrize(('data', 'record_type', 'expected'), [
    ('${zone}', 'TXT', '"example.org"'),
    ('"${zone}"', 'TXT', '"example.org"'),
    ('"zone=${zone}"', 'TXT', '"zone=example.org"'),
    ('10 mail.${zone}.', 'MX', '10 mail.example.org.'),
    ('192.0.2.25', 'A', '192.0.2.25'),
])
def test_template_record_value_expansion(data, record_type, expected):
    assert expand_record_data(data, record_type, 'example.org') == expected
