# FortiSOAR Admin Ops

A FortiSOAR ConnectorsV2 connector that gives playbooks high-level administration
operations, each a thin wrapper over pyfsr:

| Operation | pyfsr call |
|---|---|
| Install Solution Pack | `ImportConfigAPI` (create_job, generate_options, wait_for_options, inspect_changes, trigger, wait_for_import) |
| Import / Export Playbook Collection | `workflow_collections.import_export`, `workflow_collections.get` |
| Set Collection Playbooks Active | `playbooks.ensure_active` |
| Install Connector | `connectors.install_from_file` |
| Configure Connector | `connectors.upsert_configuration`, `set_default_configuration`, `healthcheck` |
| List / Answer / Discard / Cancel Pending Decision | `manual_input.list` or `find`, `answer`, `delete`, `retrieve` + `playbooks.terminate` |
| Bulk Upsert Records | `records(module).bulk_upsert` |
| Wait For Playbook Run | `playbooks.wait`, `run_tree`, `run_failure` |

## Develop

```
uv venv .venv && uv pip install --python .venv/bin/python -e ~/PycharmProjects/pyfsr pytest
.venv/bin/python -m pytest tests/test_offline.py
```

The connector is built against the pyfsr main checkout while developing. The
shipped build pins the released pyfsr in `requirements.txt`.

## Configuration

Leave the server blank to administer the appliance the connector runs on.
Authenticate with an API key or a username and password. Turn off SSL
verification only for a lab appliance with a self-signed certificate.
