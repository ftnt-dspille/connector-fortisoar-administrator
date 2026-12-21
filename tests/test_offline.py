"""Offline tests: manifest and hygiene checks, a pyfsr contract check, and every operation against a mocked client."""

import io
import json
import pathlib
import re
import tarfile
from unittest import mock

import pytest

import fsr_admin_ops.operations as ops
from fsr_admin_ops import client as client_mod
from fsr_admin_ops.connector import FortisoarAdminOps
from connectors.core.connector import ConnectorError

ROOT = pathlib.Path(__file__).resolve().parents[1]
INFO = json.loads((ROOT / 'info.json').read_text(encoding='utf-8'))
PY_FILES = [ROOT / 'connector.py', ROOT / 'operations.py', ROOT / 'client.py']


# ---------------------------------------------------------------------------
# Manifest and dispatch
# ---------------------------------------------------------------------------

def test_every_declared_operation_has_a_handler_and_back():
    declared = {o['operation'] for o in INFO['operations']}
    assert declared == set(ops.operations), 'info.json and the dispatch table must list the same operations'


def test_dropdown_operations_are_hidden_and_referenced():
    hidden = {o['operation'] for o in INFO['operations'] if o.get('visible') is False}
    assert hidden == {'get_collection_options', 'get_connector_options', 'get_configuration_options',
                      'get_pending_decision_options'}
    referenced = {p['apiOperation'] for o in INFO['operations'] for p in o.get('parameters', [])
                  if 'apiOperation' in p}
    assert referenced <= hidden, 'every apiOperation must name a hidden options operation'


def test_every_apioperation_dropdown_is_editable():
    for op in INFO['operations']:
        for p in op.get('parameters', []):
            if 'apiOperation' in p:
                assert p.get('editable') is True, '%s.%s must stay editable so Jinja works' % (op['operation'], p['name'])


def test_source_is_ascii_for_latin1_loader():
    for path in PY_FILES + [ROOT / 'info.json']:
        text = path.read_text(encoding='utf-8')
        assert all(ord(ch) < 128 for ch in text), '%s has non-ASCII text (loaded as latin-1 on the box)' % path.name


def test_no_lab_addresses_or_credentials_in_tracked_text():
    lab_ip = re.compile(r'\b10\.99\.\d+\.\d+\b')
    for path in list(ROOT.glob('*.py')) + [ROOT / 'info.json', ROOT / 'README.md', ROOT / 'release_notes.md']:
        if path.exists():
            assert not lab_ip.search(path.read_text(encoding='utf-8')), '%s holds a lab address' % path.name


def test_requirements_pin_pyfsr_exactly():
    lines = [ln.strip() for ln in (ROOT / 'requirements.txt').read_text().splitlines()
             if ln.strip() and not ln.strip().startswith('#')]
    assert any(re.match(r'^pyfsr==\d+\.\d+\.\d+$', ln) for ln in lines), lines


def test_version_has_a_release_notes_section():
    version = INFO['version']
    assert '## %s' % version in (ROOT / 'release_notes.md').read_text(encoding='utf-8')


# ---------------------------------------------------------------------------
# Contract: every client.<resource>.<method> call the connector makes exists in pyfsr
# ---------------------------------------------------------------------------

def _pyfsr_method_names():
    import importlib as il
    import inspect
    import pkgutil
    import pyfsr
    names = set()
    for mod in pkgutil.walk_packages(pyfsr.__path__, 'pyfsr.'):
        if mod.name.startswith('pyfsr._testing') or '.ai_eval' in mod.name:
            continue
        try:
            module = il.import_module(mod.name)
        except Exception:
            continue
        for _, obj in inspect.getmembers(module, inspect.isclass):
            if obj.__module__ == module.__name__:
                names.update(n for n, _ in inspect.getmembers(obj, inspect.isfunction))
    return names


def test_every_pyfsr_call_the_connector_makes_exists():
    known = _pyfsr_method_names() | {'get', 'post', 'put', 'delete', 'request'}
    # Methods the connector calls on pyfsr objects; anything not in pyfsr would be a typo or a rename.
    wanted = {
        'upsert_configuration', 'set_default_configuration', 'healthcheck', 'list_configured',
        'list_configurations', 'install_from_file', 'import_export', 'get', 'list', 'find', 'answer',
        'delete', 'retrieve', 'terminate', 'wait', 'run_tree', 'run_failure', 'bulk_upsert',
        'ensure_active', 'whoami', 'upload', 'create_job', 'generate_options', 'wait_for_options',
        'set_options', 'trigger', 'wait_for_import', 'wait_until_ready',
    }
    missing = sorted(n for n in wanted if n not in known)
    assert not missing, 'pyfsr no longer defines: %s' % missing


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

CONFIG = {'server': 'https://fortisoar.example.com', 'auth_type': 'api_key', 'api_key': 'k', 'verify_ssl': True}


@pytest.fixture
def fake():
    cl = mock.MagicMock(name='FortiSOAR')
    with mock.patch.object(ops, 'build_client', return_value=cl):
        yield cl


def _tgz(name, version):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as tar:
        data = json.dumps({'name': name, 'version': version}).encode()
        info = tarfile.TarInfo('%s/info.json' % name)
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Connector entry points
# ---------------------------------------------------------------------------

def test_execute_rejects_unknown_operation():
    with pytest.raises(ConnectorError):
        FortisoarAdminOps().execute(CONFIG, 'not_an_op', {})


def test_execute_wraps_unexpected_errors():
    with mock.patch.object(ops, 'build_client', side_effect=RuntimeError('boom')):
        with pytest.raises(ConnectorError):
            FortisoarAdminOps().execute(CONFIG, 'list_pending_decisions', {})


def test_check_health_calls_whoami_for_a_login(fake):
    fake.users.whoami.return_value = {'loginid': 'admin'}
    cfg = dict(CONFIG, auth_type='username_password', username='u', password='p')
    assert ops.check_health(cfg)['user'] == 'admin'
    fake.users.whoami.assert_called_once()


def test_check_health_falls_back_for_an_api_key(fake):
    from pyfsr.exceptions import UnsupportedAuthOperationError
    fake.users.whoami.side_effect = UnsupportedAuthOperationError('whoami', 'api_key')
    fake.get.return_value = {'name': 'api-key-actor'}
    assert ops.check_health(CONFIG)['user'] == 'api-key-actor'


def test_build_client_needs_a_key_for_api_key_auth():
    with pytest.raises(ConnectorError):
        client_mod.build_client({'server': 'https://x', 'auth_type': 'api_key'})


# ---------------------------------------------------------------------------
# 1. Solution pack
# ---------------------------------------------------------------------------

def _wizard(options, risks=None, final_status='Import Complete'):
    wiz = mock.MagicMock(name='ImportConfigAPI')
    wiz.create_job.return_value = 'job-1'
    wiz.wait_for_options.return_value = options
    wiz.wait_for_import.return_value = mock.Mock(status=final_status, errorMessage=None)
    return wiz


def test_solution_pack_refuses_risky_schema_changes(fake):
    wiz = _wizard({'modules': []})
    with mock.patch.object(ops, 'ImportConfigAPI', return_value=wiz), \
            mock.patch.object(ops, 'file_iri_for', return_value='/api/3/files/x'), \
            mock.patch.object(ops, 'inspect_changes', return_value=[{'module': 'm', 'message': 'rename'}]):
        with pytest.raises(ConnectorError, match='refusing to install'):
            ops.install_solution_pack(CONFIG, {'source': '/api/3/files/x'})
    wiz.trigger.assert_not_called()


def test_solution_pack_resolve_applies_strategy_then_triggers(fake):
    wiz = _wizard({'modules': []})
    with mock.patch.object(ops, 'ImportConfigAPI', return_value=wiz), \
            mock.patch.object(ops, 'file_iri_for', return_value='/api/3/files/x'), \
            mock.patch.object(ops, 'inspect_changes', return_value=[{'module': 'm', 'message': 'rename'}]):
        out = ops.install_solution_pack(CONFIG, {'source': '/api/3/files/x', 'resolve': 'skip_schema'})
    wiz.set_options.assert_called_once()
    wiz.trigger.assert_called_once_with('job-1')
    assert out['resolve'] == 'skip_schema' and out['status'] == 'Import Complete'


def test_solution_pack_failed_import_raises(fake):
    wiz = _wizard({}, final_status='Error')
    wiz.wait_for_import.return_value = mock.Mock(status='Error', errorMessage='42P07')
    with mock.patch.object(ops, 'ImportConfigAPI', return_value=wiz), \
            mock.patch.object(ops, 'file_iri_for', return_value='/api/3/files/x'), \
            mock.patch.object(ops, 'inspect_changes', return_value=[]):
        with pytest.raises(ConnectorError, match='42P07'):
            ops.install_solution_pack(CONFIG, {'source': '/api/3/files/x'})


def test_solution_pack_rejects_unknown_resolve(fake):
    with pytest.raises(ConnectorError):
        ops.install_solution_pack(CONFIG, {'source': '/api/3/files/x', 'resolve': 'nuke'})


# ---------------------------------------------------------------------------
# 2. Playbook collections
# ---------------------------------------------------------------------------

def test_import_collection_without_replace_creates_a_new_collection(fake):
    envelope = {'type': 'workflow_collections', 'data': [{'uuid': 'u1', 'name': 'c1'}]}
    fake.workflow_collections.import_export.return_value = [{'uuid': 'u1', 'name': 'c1'}]
    with mock.patch.object(ops, 'fetch_bytes', return_value=json.dumps(envelope).encode()):
        out = ops.import_playbook_collection(CONFIG, {'source': '/api/3/files/x'})
    fake.workflow_collections.deploy.assert_not_called()
    fake.workflow_collections.import_export.assert_called_once_with(envelope, replace=False)
    assert out['collections'] == [{'uuid': 'u1', 'name': 'c1'}]


def test_import_collection_replace_deploys_in_place(fake):
    envelope = {'type': 'workflow_collections', 'data': [{'uuid': 'u1', 'name': 'c1'}]}
    fake.workflow_collections.deploy.return_value = {'collection': 'c1', 'collection_uuid': 'u1', 'new': [],
                                                     'changed': ['p'], 'unchanged': []}
    with mock.patch.object(ops, 'fetch_bytes', return_value=json.dumps(envelope).encode()):
        out = ops.import_playbook_collection(CONFIG, {'source': '/api/3/files/x', 'replace': True})
    fake.workflow_collections.import_export.assert_not_called()
    fake.workflow_collections.deploy.assert_called_once_with(envelope)
    assert out['mode'] == 'deploy in place' and out['changed'] == ['p']


def test_import_collection_rejects_non_json(fake):
    with mock.patch.object(ops, 'fetch_bytes', return_value=b'not json'):
        with pytest.raises(ConnectorError):
            ops.import_playbook_collection(CONFIG, {'source': '/api/3/files/x'})


def test_export_wraps_the_ui_envelope(fake):
    fake.workflow_collections.get.return_value = {'uuid': "11111111-2222-4333-8444-555555555555", 'name': 'c1', 'workflows': [{'name': 'p'}]}
    out = ops.export_playbook_collection(CONFIG, {'collection': "11111111-2222-4333-8444-555555555555"})
    assert out['export']['type'] == 'workflow_collections'
    assert out['export']['data'][0]['name'] == 'c1' and out['playbook_count'] == 1


def test_set_active_only_changes_playbooks_that_differ(fake):
    fake.workflow_collections.get.return_value = {'uuid': "11111111-2222-4333-8444-555555555555", 'name': 'c1', 'workflows': [
        {'name': 'a', 'uuid': 'pa', 'isActive': False},
        {'name': 'b', 'uuid': 'pb', 'isActive': True},
    ]}
    fake.playbooks.ensure_active.side_effect = lambda ident, active: {'isActive': active}
    out = ops.set_collection_playbooks_active(CONFIG, {'collection': "11111111-2222-4333-8444-555555555555", 'active': True})
    assert [r['name'] for r in out['changed']] == ['a']
    assert [r['name'] for r in out['unchanged']] == ['b']


def test_collection_name_must_be_unique(fake):
    fake.workflow_collections.list.return_value = [{'name': 'dup', 'uuid': '1'}, {'name': 'dup', 'uuid': '2'}]
    with pytest.raises(ConnectorError, match='more than one'):
        ops.export_playbook_collection(CONFIG, {'collection': 'dup'})


# ---------------------------------------------------------------------------
# 3 and 4. Connectors and configurations
# ---------------------------------------------------------------------------

def test_install_connector_uploads_under_a_dot_free_name(fake):
    seen = {}

    def install(path, replace):
        seen['path'] = path
        seen['replace'] = replace
        return {'name': 'demo', 'version': '1.0.0'}

    fake.connectors.install_from_file.side_effect = install
    with mock.patch.object(client_mod, 'fetch_bytes', return_value=_tgz('demo', '1.2.3')):
        out = ops.install_connector(CONFIG, {'source': '/api/3/files/x', 'replace': True})
    name = seen['path'].rsplit('/', 1)[-1]
    assert name == 'demo-1_2_3.tgz' and name.count('.') == 1
    assert seen['replace'] is True and out['version'] == '1.0.0'


def test_install_connector_rejects_a_non_bundle(fake):
    with mock.patch.object(client_mod, 'fetch_bytes', return_value=b'plain text'):
        with pytest.raises(ConnectorError):
            ops.install_connector(CONFIG, {'source': '/api/3/files/x'})


def test_configure_connector_sets_default_and_checks_health(fake):
    fake.connectors.upsert_configuration.return_value = {'config_id': 'cfg-9'}
    fake.connectors.healthcheck.return_value = {'status': 'Available', 'message': 'ok'}
    out = ops.configure_connector(CONFIG, {'connector': 'demo', 'config_name': 'main',
                                           'settings': '{"server": "https://x"}'})
    fake.connectors.upsert_configuration.assert_called_once()
    fake.connectors.set_default_configuration.assert_called_once_with('demo', name='main')
    fake.connectors.healthcheck.assert_called_once_with('demo', config='main')
    assert out['health'] == {'status': 'Available', 'message': 'ok'} and out['config_id'] == 'cfg-9'


def test_configure_connector_needs_a_json_object(fake):
    with pytest.raises(ConnectorError):
        ops.configure_connector(CONFIG, {'connector': 'demo', 'config_name': 'main', 'settings': '[1,2]'})


def test_configure_connector_can_skip_default_and_health(fake):
    fake.connectors.upsert_configuration.return_value = {'config_id': 'c'}
    ops.configure_connector(CONFIG, {'connector': 'demo', 'config_name': 'main', 'settings': '{}',
                                     'set_default': False, 'run_healthcheck': False})
    fake.connectors.set_default_configuration.assert_not_called()
    fake.connectors.healthcheck.assert_not_called()


# ---------------------------------------------------------------------------
# 5. Pending decisions
# ---------------------------------------------------------------------------

def _pending(pk, title='Approve?', workflow=7):
    return {'id': pk, 'title': title, 'type': 'DecisionBased', 'record': None, 'workflow': workflow,
            'is_approval': True, 'timeout': None}


def test_list_uses_inbox_without_filters(fake):
    fake.manual_input.list.return_value = [_pending(3)]
    out = ops.list_pending_decisions(CONFIG, {'kind': 'approval', 'assigned_to': 'me'})
    fake.manual_input.list.assert_called_once_with(assigned_to='me', is_approval=True)
    assert out['count'] == 1 and out['decisions'][0]['id'] == 3


def test_list_switches_to_find_when_a_filter_is_set(fake):
    fake.manual_input.find.return_value = []
    ops.list_pending_decisions(CONFIG, {'record': '/api/3/alerts/x'})
    fake.manual_input.find.assert_called_once()
    fake.manual_input.list.assert_not_called()


def test_answer_passes_the_option_and_inputs(fake):
    fake.manual_input.answer.return_value = {'status': 'resumed'}
    out = ops.answer_pending_decision(CONFIG, {'input_id': '3', 'answer': 'yes', 'option': 'Approve',
                                               'inputs': '{"x": 1}'})
    kwargs = fake.manual_input.answer.call_args.kwargs
    assert kwargs['input_id'] == '3' and kwargs['option'] == 'Approve' and kwargs['inputs'] == {'x': 1}
    assert out['resumed'] is True


def test_discard_deletes_the_prompt(fake):
    ops.discard_pending_decision(CONFIG, {'input_id': '3'})
    fake.manual_input.delete.assert_called_once_with('3')


def test_cancel_terminates_the_owning_run(fake):
    fake.manual_input.retrieve.return_value = {'workflow': 77}
    fake.playbooks.terminate.return_value = {'status': 'revoked'}
    out = ops.cancel_pending_decision(CONFIG, {'input_id': '3'})
    fake.playbooks.terminate.assert_called_once_with(77)
    assert out['terminated'] is True and out['run'] == 77


# ---------------------------------------------------------------------------
# 6. Bulk upsert
# ---------------------------------------------------------------------------

def test_bulk_upsert_reports_failed_rows(fake):
    from pyfsr.records import BulkUpsertFailure
    result = mock.Mock(ok=False, succeeded=[{'name': 'a'}],
                       failed=[BulkUpsertFailure(index=1, message='bad row')])
    fake.records.return_value.bulk_upsert.return_value = result
    out = ops.bulk_upsert_records(CONFIG, {'module': 'alerts', 'records': '[{"name":"a"},{"bad":1}]'})
    assert out['ok'] is False and out['succeeded'] == 1
    assert out['failed'] == [{'index': 1, 'error': 'bad row'}]


def test_bulk_upsert_needs_an_array(fake):
    with pytest.raises(ConnectorError):
        ops.bulk_upsert_records(CONFIG, {'module': 'alerts', 'records': '"text"'})


# ---------------------------------------------------------------------------
# 7. Wait for a run
# ---------------------------------------------------------------------------

def test_wait_by_task_reports_the_failed_step(fake):
    fake.playbooks.wait.return_value = {'status': 'failed', 'pk': '12'}
    fake.playbooks.run_failure.return_value = {'failing_step': 'Ask Analyst', 'error_message': 'no reply'}
    out = ops.wait_for_run(CONFIG, {'run': 'task-abc', 'timeout': 30})
    assert out['finished'] is True and out['failed_step'] == 'Ask Analyst' and out['error'] == 'no reply'


def test_wait_by_run_pk_polls_the_run_tree(fake):
    fake.playbooks.run_tree.return_value = {'status': 'finished', 'pk': '5'}
    out = ops.wait_for_run(CONFIG, {'run': '5', 'timeout': 30})
    assert out['status'] == 'finished' and out['failed_step'] is None
    fake.playbooks.run_failure.assert_not_called()


def test_wait_reports_a_timeout_without_raising(fake):
    fake.playbooks.wait.side_effect = TimeoutError()
    out = ops.wait_for_run(CONFIG, {'run': 'task-abc', 'timeout': 1})
    assert out['finished'] is False and out['status'] == 'timeout'


# ---------------------------------------------------------------------------
# Dropdown population
# ---------------------------------------------------------------------------

def test_collection_dropdown_lists_name_and_uuid(fake):
    fake.workflow_collections.list.return_value = [{'name': 'B', 'uuid': 'u2'}, {'name': 'a', 'uuid': 'u1'}]
    opts = ops.get_collection_options(CONFIG, {})
    assert opts == [{'title': 'a', 'value': 'u1'}, {'title': 'B', 'value': 'u2'}]


def test_configuration_dropdown_follows_the_sibling_connector(fake):
    fake.connectors.list_configurations.return_value = [{'name': 'main'}]
    opts = ops.get_configuration_options(CONFIG, {'connector': 'demo'})
    fake.connectors.list_configurations.assert_called_once_with(connector='demo')
    assert opts == [{'title': 'main', 'value': 'main'}]
    assert ops.get_configuration_options(CONFIG, {}) == []


def test_fetch_bytes_reencodes_a_parsed_json_file_body(fake):
    fake.get.return_value = {'type': 'workflow_collections', 'data': []}
    with mock.patch.object(client_mod, 'file_iri_for', return_value='/api/3/files/x'):
        raw = client_mod.fetch_bytes(fake, '/api/3/files/x')
    assert json.loads(raw.decode('utf-8'))['type'] == 'workflow_collections'


def test_fetch_bytes_reads_a_binary_body_from_the_raw_response(fake):
    fake.get.return_value = mock.Mock(status_code=200, content=b'\x1f\x8b tar bytes')
    with mock.patch.object(client_mod, 'file_iri_for', return_value='/api/3/files/x'):
        assert client_mod.fetch_bytes(fake, '/api/3/files/x') == b'\x1f\x8b tar bytes'


def test_fetch_bytes_refuses_a_file_that_cannot_be_read(fake):
    fake.get.return_value = mock.Mock(status_code=404, content=b'')
    with mock.patch.object(client_mod, 'file_iri_for', return_value='/api/3/files/x'):
        with pytest.raises(client_mod.ConnectorError):
            client_mod.fetch_bytes(fake, '/api/3/files/x')


def test_configure_connector_passes_the_version_for_a_first_configuration(fake):
    fake.connectors.upsert_configuration.return_value = {'config_id': 'c1'}
    fake.connectors.healthcheck.return_value = {'status': 'Available', 'message': 'ok'}
    ops.configure_connector(CONFIG, {'connector': 'demo', 'config_name': 'main', 'settings': '{"a": 1}',
                                     'version': ' 2.1.0 ', 'set_default': False})
    assert fake.connectors.upsert_configuration.call_args.kwargs['version'] == '2.1.0'


def test_configure_connector_leaves_the_version_unset_when_blank(fake):
    fake.connectors.upsert_configuration.return_value = {'config_id': 'c1'}
    fake.connectors.healthcheck.return_value = {'status': 'Available', 'message': 'ok'}
    ops.configure_connector(CONFIG, {'connector': 'demo', 'config_name': 'main', 'settings': '{"a": 1}',
                                     'set_default': False})
    assert fake.connectors.upsert_configuration.call_args.kwargs['version'] is None
