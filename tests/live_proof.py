"""Live proof of fsr-admin-ops on one pyfsr-registered FortiSOAR instance.

Usage (the instance alias is required; there is no default box):

    .venv/bin/python tests/live_proof.py --instance <alias> install
    .venv/bin/python tests/live_proof.py --instance <alias> configure
    .venv/bin/python tests/live_proof.py --instance <alias> op <operation> '<json params>'

Credentials and the base URL come from pyfsr's own instance loader. Nothing
secret or host-specific is printed or written into the repo.
"""

import argparse
import json
import os
import shutil
import sys
import tempfile

from pyfsr.instances import InstanceRegistry

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONNECTOR = 'fsr-admin-ops'
CONFIG_NAME = 'live-proof'


def _registry_entry(alias):
    reg = InstanceRegistry.load()
    name = reg.resolve(alias)
    return reg, reg.configs[name], reg.client(alias)


def _bundle_path(workdir):
    """Pack the connector with pyfsr's pack_connector (drops venvs, tests, dist) to a dot-free name."""
    from pyfsr.api.connectors import pack_connector
    stem = '%s-%s' % (CONNECTOR, _version().replace('.', '_'))
    return pack_connector(ROOT, output=os.path.join(workdir, stem + '.tgz'))


def _version():
    with open(os.path.join(ROOT, 'info.json'), encoding='utf-8') as fh:
        return json.load(fh)['version']


def stage_install(alias):
    _, _, client = _registry_entry(alias)
    workdir = tempfile.mkdtemp(prefix='fsr-admin-ops-live-')
    try:
        result = client.connectors.install_from_file(_bundle_path(workdir), replace=True)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    row = result if isinstance(result, dict) else getattr(result, 'model_dump', lambda **k: {})(mode='json')
    return {'installed': CONNECTOR, 'version': _version(), 'status': row.get('status') if row else None}


def _config(entry):
    user, password = entry.auth
    return {
        'server': entry.base_url,
        'auth_type': 'username_password',
        'username': user,
        'password': password,
        'verify_ssl': bool(entry.verify_ssl),
    }


def stage_configure(alias):
    _, entry, client = _registry_entry(alias)
    made = client.connectors.upsert_configuration(CONNECTOR, _config(entry), name=CONFIG_NAME, default=False)
    client.connectors.set_default_configuration(CONNECTOR, name=CONFIG_NAME)
    health = client.connectors.healthcheck(CONNECTOR, config=CONFIG_NAME)
    return {'config': CONFIG_NAME, 'health': getattr(health, 'status', None) or str(health)}


def stage_upload(alias, path):
    _, _, client = _registry_entry(alias)
    record = client.files.upload(path)
    return {'file_iri': record.get('@id') if hasattr(record, 'get') else getattr(record, 'iri', None)}


def stage_op(alias, operation, params):
    _, _, client = _registry_entry(alias)
    result = client.connectors.execute(CONNECTOR, operation, config=CONFIG_NAME, params=params)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--instance', required=True)
    sub = ap.add_subparsers(dest='stage', required=True)
    sub.add_parser('install')
    sub.add_parser('configure')
    up = sub.add_parser('upload')
    up.add_argument('path')
    op = sub.add_parser('op')
    op.add_argument('operation')
    op.add_argument('params', nargs='?', default='{}')
    args = ap.parse_args(argv)
    if args.stage == 'install':
        out = stage_install(args.instance)
    elif args.stage == 'configure':
        out = stage_configure(args.instance)
    elif args.stage == 'upload':
        out = stage_upload(args.instance, args.path)
    else:
        out = stage_op(args.instance, args.operation, json.loads(args.params))
    print(json.dumps(out, indent=2, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main())
