# Use cases and status

The sample collection `Sample - FortiSOAR Admin Ops` (`playbooks/playbooks.yaml`, compiled with
`fsrpb`) holds four playbooks. Each ends in a plain-language `summary` variable.

| Playbook | Operations it chains | Refusals it handles |
|---|---|---|
| Data: Upsert an Indicator and Read It Back | `bulk_upsert_records`, then a record read-back | blank domain; upsert refused |
| Deploy: Activate a Collection and Verify It | `set_collection_playbooks_active`, `export_playbook_collection` | blank or unknown collection |
| Decisions: Fixture - Ask a Question | none (raises a pending decision to practise on) | n/a |
| Decisions: Answer a Pending Decision | `list_pending_decisions`, `answer_pending_decision`, `list_pending_decisions` | blank id or button; id not pending |

## Live status

Live-tested on a FortiSOAR 8.0 lab box, on objects the tests created and removed:

- Every use case above, including each refusal path. The upsert run twice leaves one record.
- `bulk_upsert_records`, `set_collection_playbooks_active`, `export_playbook_collection`,
  `import_playbook_collection` with Replace on, `list_pending_decisions`, `answer_pending_decision`,
  `discard_pending_decision`, `cancel_pending_decision`, `configure_connector`,
  `healthcheck_connector`, `wait_for_run` (a finished run and a failed run), the four option lists,
  `install_solution_pack` (a small pack file: its collection appeared) and `install_connector` (a connector
  bundle: installed, active, then removed).

Not live-tested yet:

- `install_solution_pack` from a URL source, and a pack that carries schema changes.
- `import_playbook_collection` with Replace off, using a collection that holds a real playbook. An
  empty-shell playbook is refused by the platform with a server error, with or without this connector.

## Operation coverage

| Operation | Used by a use case | Live-tested |
|---|---|---|
| install_solution_pack | no | yes (file) |
| import_playbook_collection | no | Replace on only |
| export_playbook_collection | yes (Deploy) | yes |
| set_collection_playbooks_active | yes (Deploy) | yes |
| install_connector | no | yes (file) |
| configure_connector | no | yes |
| healthcheck_connector | no | yes |
| list_pending_decisions | yes (Answer) | yes |
| answer_pending_decision | yes (Answer) | yes |
| discard_pending_decision | no | yes |
| cancel_pending_decision | no | yes |
| bulk_upsert_records | yes (Data) | yes |
| wait_for_run | no | yes |
| get_*_options | dropdowns | yes |

Operations no use case touches are gaps: install and import, configure and healthcheck, discard,
cancel and wait for run still need a playbook that uses them.

## Behavior worth knowing

- **Upsert matching.** A row matches an existing record on the module's unique field. A module with no
  unique field (alerts, for example) inserts every row, and refuses a row that repeats an existing uuid.
  Use a module with a natural key, such as indicators, for a repeatable load.
- **Numeric text.** FortiSOAR stores a numeric-looking value such as a decision id as a number, so
  playbook checks on it use `| string`.
- **Debug.** A run keeps its step output only while the playbook has debug on, and a republish clears it.
- **Installing over an existing connector.** Install connector with Replace off, on a connector that is
  already installed, installs the next patch version beside it (1.0.3 became 1.0.4). Use Replace on to
  upgrade in place.
- **Solution pack from a file.** The import brings the pack's content in (its playbook collection appeared)
  but does not list the pack in the installed-packs view; that view only tracks packs installed from Content Hub.
