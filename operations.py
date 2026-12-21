"""Operation handlers for FortiSOAR Admin Ops.

Each handler takes ``(config, params)`` and returns a JSON-serializable dict.
The ``get_*_options`` handlers feed dynamic dropdowns; they are hidden in
info.json. Inputs are passed on as given: the playbook author owns their
accuracy, so the connector only checks what it needs to run.

Each operation names the pyfsr call it wraps in its docstring.
"""

import shutil
import time

from pyfsr.api.import_config import ImportConfigAPI, inspect_changes, keep_existing, overwrite_all, skip_schema_changes

from connectors.core.connector import ConnectorError

from .client import (
    as_bool,
    build_client,
    fetch_bytes,
    file_iri_for,
    json_value,
    local_connector_bundle,
    plain,
    required,
    verify_flag,
)

FAILED_STATUSES = ('error', 'failed', 'failure')
TERMINAL_RUN_STATUSES = ('finished', 'failed', 'error', 'cancelled', 'aborted', 'terminated')
RESOLVERS = {
    'overwrite': overwrite_all,
    'keep_existing': keep_existing,
    'skip_schema': skip_schema_changes,
}


def _status(value):
    return str(value or '').strip().lower()


# ---------------------------------------------------------------------------
# 1. Solution pack through the Import Wizard
# ---------------------------------------------------------------------------

def install_solution_pack(config, params):
    """Wraps ImportConfigAPI: create_job, generate_options, wait_for_options,
    inspect_changes, set_options, trigger, wait_for_import, wait_until_ready.

    Refuses risky schema changes (table rename, type change, unique-constraint
    change) unless ``resolve`` or ``allow_schema_changes`` says how to proceed,
    the same guard pyfsr's import_file applies.
    """
    client = build_client(config)
    verify = verify_flag(config)
    source = required(params, 'source')
    resolve = str(params.get('resolve') or '').strip()
    if resolve and resolve not in RESOLVERS:
        raise ConnectorError('resolve must be one of %s or blank' % ', '.join(sorted(RESOLVERS)))
    allow = as_bool(params.get('allow_schema_changes'), default=False)
    timeout = float(params.get('timeout') or 600)

    file_iri = file_iri_for(client, source, verify=verify)
    wizard = ImportConfigAPI(client)
    job = wizard.create_job(file_iri)
    wizard.generate_options(job)
    options = wizard.wait_for_options(job, timeout=120)
    risks = inspect_changes(options)
    applied = 'server defaults'
    if resolve:
        options = RESOLVERS[resolve](options)
        wizard.set_options(job, options)
        applied = resolve
    elif risks and not allow:
        listed = '; '.join('[%s] %s' % (r.get('module'), r.get('message')) for r in risks)
        raise ConnectorError(
            'refusing to install: the import carries schema changes that can fail or wedge the migrate: %s. '
            'Set resolve to keep_existing or skip_schema, or allow_schema_changes to true.' % listed)
    wizard.trigger(job)
    final = wizard.wait_for_import(job, interval=3.0, timeout=timeout)
    status = _status(final.status)
    if status in FAILED_STATUSES:
        raise ConnectorError('solution pack import failed: %s' % (final.errorMessage or status))
    if status == 'import complete':
        wizard.wait_until_ready(interval=3.0, timeout=300)
    return {
        'job_uuid': job,
        'status': final.status,
        'resolve': applied,
        'schema_risks': risks,
    }


# ---------------------------------------------------------------------------
# 2. Playbook collections
# ---------------------------------------------------------------------------

def import_playbook_collection(config, params):
    """Imports a collection export. Without replace this is WorkflowCollectionsAPI.import_export
    (a new collection). With replace it is WorkflowCollectionsAPI.deploy, which updates
    the existing collection and its playbooks in place. The destructive
    import_export(replace=True) is not used: it hard-deletes the collection first
    and can leave it gone when the re-post fails."""
    import json as _json
    client = build_client(config)
    raw = fetch_bytes(client, required(params, 'source'), verify=verify_flag(config))
    try:
        envelope = _json.loads(raw.decode('utf-8'))
    except ValueError as err:
        raise ConnectorError('source is not a FortiSOAR playbook collection export (JSON): %s' % err)
    if as_bool(params.get('replace')):
        report = plain(client.workflow_collections.deploy(envelope))
        return {'collection': report.get('collection'), 'uuid': report.get('collection_uuid'),
                'new': report.get('new') or [], 'changed': report.get('changed') or [],
                'unchanged': report.get('unchanged') or [], 'mode': 'deploy in place'}
    rows = client.workflow_collections.import_export(envelope, replace=False)
    return {'collections': [{'uuid': r.get('uuid'), 'name': r.get('name')} for r in plain(rows) or []],
            'mode': 'import'}


def export_playbook_collection(config, params):
    """Wraps WorkflowCollectionsAPI.get(uuid, relationships=True) and returns the
    UI export envelope {"type": "workflow_collections", "data": [...]}."""
    client = build_client(config)
    uuid = _collection_uuid(client, required(params, 'collection'))
    collection = plain(client.workflow_collections.get(uuid, relationships=True))
    return {
        'collection': collection.get('name'),
        'uuid': uuid,
        'playbook_count': len(collection.get('workflows') or []),
        'export': {'type': 'workflow_collections', 'data': [collection]},
    }


def set_collection_playbooks_active(config, params):
    """Wraps WorkflowCollectionsAPI.get (to list the playbooks) and
    PlaybooksAPI.ensure_active for each one (no PUT when already correct)."""
    client = build_client(config)
    uuid = _collection_uuid(client, required(params, 'collection'))
    active = as_bool(params.get('active'), default=True)
    collection = plain(client.workflow_collections.get(uuid, relationships=True))
    changed, unchanged = [], []
    for wf in collection.get('workflows') or []:
        ident = wf.get('uuid') or wf.get('@id')
        before = wf.get('isActive')
        record = plain(client.playbooks.ensure_active(ident, active=active))
        row = {'name': wf.get('name'), 'uuid': wf.get('uuid')}
        (unchanged if before == record.get('isActive') else changed).append(row)
    return {'collection': collection.get('name'), 'active': active, 'changed': changed, 'unchanged': unchanged}


def _collection_uuid(client, collection):
    text = str(collection).strip()
    if len(text) == 36 and text.count('-') == 4:
        return text
    matches = [c for c in client.workflow_collections.list() if str(c.get('name')) == text]
    if not matches:
        raise ConnectorError('no playbook collection named %s' % text)
    if len(matches) > 1:
        raise ConnectorError('more than one playbook collection is named %s; pass its uuid' % text)
    return matches[0].get('uuid')


# ---------------------------------------------------------------------------
# 3 and 4. Connectors and configurations
# ---------------------------------------------------------------------------

def install_connector(config, params):
    """Wraps ConnectorsAPI.install_from_file (replace=True replaces the installed
    version; the upload runs inside the call)."""
    client = build_client(config)
    path, workdir = local_connector_bundle(client, required(params, 'source'), verify=verify_flag(config))
    try:
        installed = client.connectors.install_from_file(path, replace=as_bool(params.get('replace')))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    row = plain(installed) or {}
    return {'name': row.get('name'), 'version': row.get('version'), 'status': row.get('status') or 'installed'}


def configure_connector(config, params):
    """Wraps ConnectorsAPI.upsert_configuration (create, or update in place if the
    name exists), then set_default_configuration when set_default is true, then
    ConnectorsAPI.healthcheck when run_healthcheck is true."""
    client = build_client(config)
    connector = required(params, 'connector')
    name = required(params, 'config_name')
    settings = json_value(params.get('settings'), 'settings', want=dict)
    if not isinstance(settings, dict):
        raise ConnectorError('settings must be a JSON object of field values')
    version = str(params.get('version') or '').strip() or None
    made = client.connectors.upsert_configuration(connector, settings, name=name, version=version, default=False)
    if as_bool(params.get('set_default'), default=True):
        client.connectors.set_default_configuration(connector, name=name)
    result = {'connector': connector, 'config_name': name, 'config_id': plain(made).get('config_id')
              or plain(made).get('@id')}
    if as_bool(params.get('run_healthcheck'), default=True):
        result['health'] = _health(client, connector, name)
    return result


def healthcheck_connector(config, params):
    """Wraps ConnectorsAPI.healthcheck for one named configuration."""
    client = build_client(config)
    connector = required(params, 'connector')
    return {'connector': connector, 'config_name': required(params, 'config_name'),
            'health': _health(client, connector, params['config_name'])}


def _health(client, connector, name):
    result = plain(client.connectors.healthcheck(connector, config=name))
    if isinstance(result, dict):
        return {'status': result.get('status'), 'message': result.get('message')}
    return {'status': str(result)}


# ---------------------------------------------------------------------------
# 5. Pending decisions (manual inputs)
# ---------------------------------------------------------------------------

def list_pending_decisions(config, params):
    """Wraps ManualInputAPI.find (GET with record/type/workflow filters) when any
    filter is set, otherwise ManualInputAPI.list (the inbox POST)."""
    client = build_client(config)
    kind = str(params.get('kind') or 'any').strip().lower()
    is_approval = {'approval': True, 'input': False}.get(kind)
    assigned_to = str(params.get('assigned_to') or 'all')
    record = str(params.get('record') or '').strip() or None
    run = str(params.get('workflow') or '').strip() or None
    prompt_type = str(params.get('type') or '').strip() or None
    if record or run or prompt_type:
        rows = client.manual_input.find(record=record, workflow=run, type=prompt_type, is_approval=is_approval)
    else:
        rows = client.manual_input.list(assigned_to=assigned_to, is_approval=is_approval)
    out = [_decision_row(r) for r in rows]
    return {'count': len(out), 'decisions': out}


def answer_pending_decision(config, params):
    """Wraps ManualInputAPI.answer(value, input_id=..., inputs=..., option=...):
    fills the prompt and resumes its playbook in one call."""
    client = build_client(config)
    input_id = required(params, 'input_id')
    inputs = json_value(params.get('inputs'), 'inputs', want=dict)
    value = params.get('answer')
    if inputs is not None and not isinstance(inputs, dict):
        raise ConnectorError('inputs must be a JSON object keyed by variable name')
    resumed = client.manual_input.answer(
        value if value not in ('', None) else None,
        input_id=input_id,
        inputs=inputs or None,
        option=str(params.get('option') if params.get('option') not in (None, '') else 0),
    )
    row = plain(resumed) or {}
    return {'input_id': input_id, 'resumed': True, 'result': row}


def discard_pending_decision(config, params):
    """Wraps ManualInputAPI.delete (DELETE manual-wf-input/<id>/). The prompt is
    removed and its paused step is abandoned. There is no undo."""
    client = build_client(config)
    input_id = required(params, 'input_id')
    client.manual_input.delete(input_id)
    return {'input_id': input_id, 'discarded': True}


def cancel_pending_decision(config, params):
    """Wraps ManualInputAPI.retrieve (to find the owning run) and
    PlaybooksAPI.terminate (the UI's Terminate current instance route).

    A pending prompt has no cancel route of its own: cancelling it means
    terminating the run that is waiting on it."""
    client = build_client(config)
    input_id = required(params, 'input_id')
    run = plain(client.manual_input.retrieve(input_id)).get('workflow')
    if run in (None, ''):
        raise ConnectorError('decision %s has no owning run to terminate' % input_id)
    outcome = plain(client.playbooks.terminate(run))
    return {'input_id': input_id, 'run': run, 'terminated': True, 'result': outcome}


def get_pending_decision_options(config, params):
    client = build_client(config)
    options = []
    for r in client.manual_input.list(assigned_to='all'):
        label = '%s: %s' % (r.get('id'), r.get('title') or r.get('type') or 'pending input')
        options.append({'title': label, 'value': str(r.get('id'))})
    return options


def _decision_row(row):
    data = plain(row) or {}
    return {
        'id': data.get('id'),
        'title': data.get('title'),
        'type': data.get('type'),
        'record': data.get('record'),
        'workflow': data.get('workflow'),
        'is_approval': data.get('is_approval'),
        'timeout': data.get('timeout'),
    }


# ---------------------------------------------------------------------------
# 6. Bulk upsert
# ---------------------------------------------------------------------------

def bulk_upsert_records(config, params):
    """Wraps RecordSet.bulk_upsert (POST /api/3/bulkupsert/<module>) with parse=True,
    so the result reports succeeded and failed rows and an ok flag."""
    client = build_client(config)
    module = required(params, 'module')
    rows = json_value(params.get('records'), 'records')
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list):
        raise ConnectorError('records must be a JSON array of objects')
    result = client.records(module).bulk_upsert(rows, parse=True)
    failed = [{'index': f.index, 'error': f.message} for f in (result.failed or [])] \
        if hasattr(result, 'failed') else []
    raw = result.raw if isinstance(getattr(result, 'raw', None), dict) else {}
    # On a box, the bulk route can answer with a plain hydra collection that pyfsr's
    # parse leaves empty. The rows the server returned are the successes then.
    returned = len(raw.get('hydra:member') or raw.get('success') or [])
    succeeded = len(result.succeeded or []) or returned
    return {
        'module': module,
        'ok': not failed,
        'succeeded': succeeded,
        'failed': failed,
    }


def get_collection_options(config, params):
    client = build_client(config)
    return sorted(
        [{'title': str(c.get('name')), 'value': str(c.get('uuid'))} for c in plain(client.workflow_collections.list())],
        key=lambda o: o['title'].lower())


def get_connector_options(config, params):
    client = build_client(config)
    rows = plain(client.connectors.list_configured())
    options = [{'title': '%s %s' % (r.get('name'), r.get('version') or ''), 'value': str(r.get('name'))}
               for r in rows or []]
    return sorted(options, key=lambda o: o['title'].lower())


def get_configuration_options(config, params):
    """Configurations of the connector chosen in the sibling 'connector' parameter."""
    client = build_client(config)
    connector = str(params.get('connector') or '').strip()
    if not connector:
        return []
    rows = plain(client.connectors.list_configurations(connector=connector))
    return sorted([{'title': str(r.get('name')), 'value': str(r.get('name'))} for r in rows or []],
                  key=lambda o: o['title'].lower())


# ---------------------------------------------------------------------------
# 7. Wait for a run
# ---------------------------------------------------------------------------

def wait_for_run(config, params):
    """Wraps PlaybooksAPI.wait(task_id) for a task id, or polls
    PlaybooksAPI.run_tree(pk) for a run pk. A failed run is explained with
    PlaybooksAPI.run_failure (the failing step and its error)."""
    client = build_client(config)
    run = str(required(params, 'run')).strip()
    timeout = float(params.get('timeout') or 300)
    deadline = time.monotonic() + timeout
    if run.isdigit():
        status, pk = None, run
        while time.monotonic() < deadline:
            node = plain(client.playbooks.run_tree(run))
            status = _status(node.get('status'))
            if status in TERMINAL_RUN_STATUSES:
                break
            time.sleep(3)
    else:
        try:
            summary = plain(client.playbooks.wait(run, timeout=timeout, interval=3))
        except TimeoutError:
            summary = {'status': 'timeout'}
        status = _status(summary.get('status'))
        pk = summary.get('pk') or summary.get('id')
    finished = status in TERMINAL_RUN_STATUSES
    failed_step, error = None, None
    if finished and status not in ('finished',):
        failure = plain(client.playbooks.run_failure(run))
        if failure:
            failed_step = failure.get('failing_step')
            error = failure.get('error_message')
    return {'run': run, 'pk': pk, 'status': status or 'unknown', 'finished': finished,
            'failed_step': failed_step, 'error': error}


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

operations = {
    'install_solution_pack': install_solution_pack,
    'import_playbook_collection': import_playbook_collection,
    'export_playbook_collection': export_playbook_collection,
    'set_collection_playbooks_active': set_collection_playbooks_active,
    'install_connector': install_connector,
    'configure_connector': configure_connector,
    'healthcheck_connector': healthcheck_connector,
    'list_pending_decisions': list_pending_decisions,
    'answer_pending_decision': answer_pending_decision,
    'discard_pending_decision': discard_pending_decision,
    'cancel_pending_decision': cancel_pending_decision,
    'bulk_upsert_records': bulk_upsert_records,
    'wait_for_run': wait_for_run,
    'get_collection_options': get_collection_options,
    'get_connector_options': get_connector_options,
    'get_configuration_options': get_configuration_options,
    'get_pending_decision_options': get_pending_decision_options,
}


def check_health(config):
    """Identify the caller with whoami. An API key has no People record, so pyfsr
    refuses whoami for it; the API-key principal is read from actors/current."""
    from pyfsr.exceptions import UnsupportedAuthOperationError
    client = build_client(config)
    try:
        who = client.users.whoami()
        return {'ok': True, 'user': plain(who).get('loginid')}
    except UnsupportedAuthOperationError:
        actor = client.get('/api/3/actors/current')
        name = actor.get('title') or actor.get('name') if isinstance(actor, dict) else None
        return {'ok': True, 'user': name or 'api-key'}
