# Source components

The working copies below are the migration inputs for the existing services.
They remain isolated until each module is mounted behind the unified API.

- `atlas-portal` from `zleung9/atlas-portal`
- `polymer-atlas` from `zleung9/polymer-atlas`
- `literature-atlas` from `zleung9/literature-atlas`
- `bench-atlas` from `zleung9/bench-atlas`
- `atlas-auth` contains the previous Keycloak deployment scripts

The published Bench SQLite snapshot is intentionally kept out of Git because
it is a 189 MB generated artifact. The import script reads it directly during
the migration job.
