# Draft storage

Drafts preserve an incomplete `FormTree` so an interrupted editing session can
resume. That fidelity includes typed secret values.

!!! danger "Draft JSON contains plaintext secrets"

    `save_draft`, automatic FormTree draft JSON, and the in-memory undo
    snapshots serialize the authoritative tree. `SecretStr` and `SecretBytes`
    values are therefore recoverable as plaintext (bytes use their reversible
    hex representation). Browser payload redaction does not change these
    files or snapshots.

Use draft persistence only on trusted local storage:

- keep the draft directory private to the editor process and operator;
- do not place drafts in shared folders, synced drives, source control, build
  artifacts, support bundles, or untrusted backups;
- remove obsolete drafts after a successful submit; and
- apply host-level disk encryption and retention controls appropriate for the
  secrets being edited.

New draft files use owner-only permissions, but permissions do not make a
shared or compromised host trustworthy. If plaintext at rest is unacceptable,
disable the workflow that creates FormTree drafts and snapshots or supply an
application-level protected storage design before loading production secrets.

## Browser redaction is a different boundary

The HTML renderer's default wire view replaces a real `SecretNode`'s `value`
and `default` with `null`, adds `has_value`, and masks preview output. The
authoritative server tree, undo snapshots, and draft JSON are intentionally
left unchanged. `reveal_secrets=True` restores the legacy browser payload but
does not change at-rest storage either. See [Web security](security.md).
