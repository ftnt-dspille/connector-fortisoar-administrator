"""Build the pyfsr client from the connector configuration, and move bytes in and out.

The connector runs on a FortiSOAR appliance. It talks to the appliance it is
configured for (blank server = this appliance) through pyfsr. Authentication is
either an API key (pyfsr signs it with HMAC) or a username and password (JWT).
"""

import io
import json
import os
import re
import shutil
import tarfile
import tempfile

import requests
from pyfsr import FortiSOAR

from connectors.core.connector import ConnectorError

DEFAULT_SERVER = 'https://localhost'
FILE_IRI = re.compile(r'^/api/3/files/[0-9a-fA-F-]{36}$')
UUID = re.compile(r'^[0-9a-fA-F-]{36}$')


def as_bool(value, default=False):
    if value is None or value == '':
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def required(params, name):
    value = params.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ConnectorError('%s is required' % name)
    return value


def build_client(config):
    """Return an authenticated FortiSOAR client for the configured appliance."""
    server = str(config.get('server') or DEFAULT_SERVER).strip().rstrip('/')
    verify = as_bool(config.get('verify_ssl'), default=True)
    auth_type = config.get('auth_type') or 'api_key'
    try:
        if auth_type == 'username_password':
            return FortiSOAR(server, username=config.get('username'), password=config.get('password'),
                             verify_ssl=verify)
        if not config.get('api_key'):
            raise ConnectorError('api_key is required for API key authentication')
        return FortiSOAR(server, api_key=config.get('api_key'), verify_ssl=verify)
    except ConnectorError:
        raise
    except Exception as err:
        raise ConnectorError('could not connect to %s: %s' % (server, err))


def verify_flag(config):
    return as_bool(config.get('verify_ssl'), default=True)


def file_iri_for(client, source, verify=True):
    """Return a file IRI (/api/3/files/<uuid>) for a file IRI, a bare uuid or an http(s) URL.

    A URL is downloaded and uploaded to the appliance first, so every later
    step works from the same file record.
    """
    text = str(source or '').strip()
    if FILE_IRI.match(text):
        return text
    if UUID.match(text):
        return '/api/3/files/%s' % text
    if text.lower().startswith(('http://', 'https://')):
        raw = download_url(text, verify=verify)
        workdir = tempfile.mkdtemp(prefix='fsr-admin-ops-')
        try:
            path = os.path.join(workdir, 'upload.bin')
            with open(path, 'wb') as fh:
                fh.write(raw)
            record = client.files.upload(path)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        iri = record.get('@id') if hasattr(record, 'get') else getattr(record, 'iri', None)
        if not iri:
            raise ConnectorError('upload returned no file IRI')
        return iri
    raise ConnectorError('source must be a file IRI (/api/3/files/<uuid>) or an http(s) URL')


def download_url(url, verify=True):
    try:
        resp = requests.get(url, timeout=120, verify=verify)
        resp.raise_for_status()
    except requests.RequestException as err:
        raise ConnectorError('download failed: %s' % err)
    return resp.content


def fetch_bytes(client, source, verify=True):
    """The bytes of a file IRI, a bare uuid or an http(s) URL."""
    text = str(source or '').strip()
    if text.lower().startswith(('http://', 'https://')):
        return download_url(text, verify=verify)
    iri = file_iri_for(client, text, verify=verify)
    # raise_on_status=False hands back the raw response, so a tar or zip body is read as bytes
    # and not parsed as JSON by the pinned pyfsr (which only treats some types as binary).
    data = client.get(iri, headers={'Accept': 'application/octet-stream'}, raise_on_status=False)
    if hasattr(data, 'status_code') and hasattr(data, 'content'):
        if data.status_code != 200:
            raise ConnectorError('file %s could not be read (HTTP %s)' % (iri, data.status_code))
        return bytes(data.content)
    if isinstance(data, (bytes, bytearray)):
        return bytes(data)
    if isinstance(data, str):
        return data.encode('utf-8')
    if isinstance(data, (dict, list)):
        # pyfsr parses a JSON file body even when asked for octet-stream.
        return json.dumps(data).encode('utf-8')
    raise ConnectorError('file %s did not return bytes' % iri)


def bundle_stem(data):
    """<connector name>-<version> read from the bundle's info.json, dots as underscores.

    FortiSOAR takes the upload name up to its first dot, so the stem must have no
    dots: fortinet-fortiaigate-1_7_1. Reading the name from the bundle means a file
    IRI (whose name is a uuid) still uploads under the connector's own name.
    """
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode='r:*') as tar:
            member = next((m for m in tar.getmembers() if m.name.endswith('info.json')), None)
            if member is None:
                raise ConnectorError('the connector bundle has no info.json')
            info = json.loads(tar.extractfile(member).read().decode('utf-8'))
    except (tarfile.TarError, ValueError) as err:
        raise ConnectorError('source is not a connector .tgz bundle: %s' % err)
    name = re.sub(r'[^A-Za-z0-9_-]', '_', str(info.get('name') or 'connector'))
    version = re.sub(r'[^A-Za-z0-9_]', '_', str(info.get('version') or '0').replace('.', '_'))
    return '%s-%s' % (name, version)


def local_connector_bundle(client, source, verify=True):
    """Write a connector .tgz to a temp dir under a dot-free name.

    Returns (path, workdir); the caller removes workdir.
    """
    data = fetch_bytes(client, source, verify=verify)
    stem = bundle_stem(data)
    workdir = tempfile.mkdtemp(prefix='fsr-admin-ops-')
    path = os.path.join(workdir, stem + '.tgz')
    with open(path, 'wb') as fh:
        fh.write(data)
    return path, workdir


def json_value(value, name, want=None):
    """Parse a JSON parameter. Strings are parsed; objects and lists pass through."""
    if value is None or value == '':
        return None if want is None else want()
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as err:
            raise ConnectorError('%s is not valid JSON: %s' % (name, err))
    return value


def plain(obj):
    """A JSON-safe copy of a pyfsr model, dict or list."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, dict):
        return {str(k): plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [plain(v) for v in obj]
    if hasattr(obj, 'model_dump'):
        return plain(obj.model_dump(mode='json', by_alias=True))
    return str(obj)
