import json
from io import StringIO
from pathlib import Path

from powerdnsadmin.assets import (ConcatFilter, ModernBrowserCssFilter, assets,
                                  css_login, css_main, js_login, js_main)


class Hunk:
    def __init__(self, content):
        self.content = content

    def data(self):
        return self.content


def test_concat_filter_preserves_source_order_and_separates_scripts():
    output = StringIO()
    hunks = [
        (Hunk('window.first = true'), object()),
        (Hunk('window.second = true'), object()),
        (Hunk('window.third = true'), object()),
    ]

    ConcatFilter().concat(output, hunks)

    assert output.getvalue() == (
        'window.first = true;'
        'window.second = true;'
        'window.third = true'
    )


def test_css_filter_removes_only_unsupported_vendor_css():
    source = (
        '@charset "UTF-8";'
        'body{-webkit-text-size-adjust:100%;color:black}'
        '.column-gap-lg-4{-moz-column-gap:1.5rem!important;'
        'column-gap:1.5rem!important}'
        'button::-moz-focus-inner{padding:0}'
        '.form-range::-moz-focus-outer{border:0}'
        '.form-range::-webkit-slider-thumb:active{background:red}'
        '@media (prefers-contrast:high){.btn{outline:1px solid}}'
    )
    output = StringIO()

    ModernBrowserCssFilter().output(StringIO(source), output)

    assert output.getvalue() == (
        'body{color:black}'
        '.column-gap-lg-4{column-gap:1.5rem!important}'
        '@media (prefers-contrast:more){.btn{outline:1px solid}}'
    )


def test_asset_environment_registers_the_application_bundles():
    expected_bundles = {
        'css_login': (css_login, 'generated/login.css'),
        'css_main': (css_main, 'generated/main.css'),
        'js_login': (js_login, 'generated/login.js'),
        'js_main': (js_main, 'generated/main.js'),
    }

    for name, (bundle, output) in expected_bundles.items():
        assert assets[name] is bundle
        assert bundle.output == output

    assert isinstance(css_login.filters[0], ModernBrowserCssFilter)
    assert isinstance(css_main.filters[0], ModernBrowserCssFilter)
    assert isinstance(js_login.filters[0], ConcatFilter)
    assert isinstance(js_main.filters[0], ConcatFilter)


def test_frontend_dependencies_use_the_unified_yarn4_installation():
    canonical_install = 'yarn install --immutable --inline-builds'
    static_link = 'ln -s ../../node_modules powerdnsadmin/static/node_modules'
    package = json.loads(Path('package.json').read_text())
    dockerfile = Path('docker/common/Dockerfile.app').read_text()
    workflow = Path('.github/workflows/tests.yml').read_text()

    assert package['packageManager'].startswith('yarn@4.')
    assert 'nodeLinker: node-modules' in Path('.yarnrc.yml').read_text()
    assert not Path('.yarnrc').exists()
    assert 'YARN_NODE_LINKER' not in dockerfile + workflow

    assert 'node-corepack' in dockerfile
    assert 'yarnpkg' not in dockerfile
    assert dockerfile.count(canonical_install) == 1
    assert workflow.count(canonical_install) == 2
    assert workflow.count('corepack enable') == 2

    install_docs = []
    for path in Path('docs/wiki/install').glob('*.md'):
        text = path.read_text()
        if text.lstrip().startswith('**Legacy.**'):
            continue
        if 'yarn install' in text:
            install_docs.append((path, text))

    assert len(install_docs) == 3
    for path, text in install_docs:
        assert canonical_install in text, path
        assert static_link in text, path
        assert 'yarn install --pure-lockfile' not in text, path
        assert 'yarnpkg install' not in text, path
