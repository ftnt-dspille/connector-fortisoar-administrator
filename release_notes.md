# Release notes

## 1.0.6

- Install connector and Install solution pack read a tar or zip file from the appliance as raw bytes. Before, a binary file read through a file IRI failed with "response body is not valid JSON".

## 1.0.5

- Configure connector takes an optional Connector Version, to pin the version a configuration is created against. Left blank it uses the installed version, as before.

## 1.0.4

- Import playbook collection with replace updates the collection in place (WorkflowCollectionsAPI.deploy). The earlier replace path (import_export replace=True) hard-deletes the collection and could leave it gone on a failed re-post.

## 1.0.3

- A file IRI whose body is JSON (a collection export) is read back as JSON bytes, not rejected.

## 1.0.2

- Bulk upsert counts the rows the server returned when pyfsr parses no successes (a box answers the bulk route with a plain hydra collection).

## 1.0.1

- Bulk upsert reports the rows sent and the raw response shape (diagnostic for a live zero-success result).

## 1.0.0

- First release. High-level FortiSOAR administration operations built on pyfsr 0.38.10:
  - Install a solution pack through the Import Wizard (file IRI or URL). Risky schema changes are refused unless a resolve strategy or allow_schema_changes says how to proceed.
  - Import (with replace) and export a playbook collection; set the active flag on every playbook in a collection.
  - Install a connector .tgz (file IRI or URL, with replace).
  - Create or update a connector configuration, set it as default, and run its health check.
  - List pending decisions (manual inputs) with filters; answer, discard or cancel one. Cancel terminates the run that waits on the prompt, because a prompt has no cancel route of its own.
  - Bulk upsert records into a module.
  - Wait for a playbook run by task id or run id; a failed run reports the failing step.
  - Dynamic dropdowns for collections, connectors, configurations and pending decisions.
- Authentication: API key (pyfsr signs it with HMAC) or username and password (JWT). The health check calls whoami; an API key falls back to the API-key actor, because pyfsr refuses whoami for API keys.
