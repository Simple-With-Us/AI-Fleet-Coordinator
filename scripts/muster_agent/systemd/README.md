# Hardened Systemd Unit Templates (Reference Only)

These templates document the sandboxed systemd units for the unprivileged `muster-pub` and `muster-exec` accounts described in `docs/muster-ios/design.md` §2.

- They are checked in as reference templates only and are **never installed or enabled automatically**.
- Production deployment remains gated on owner activation (`docs/muster-ios/design.md` §8): creating the dedicated `muster-pub` / `muster-exec` system accounts, provisioning `/etc/muster/owner.pub` and `/etc/muster/owner-history.jsonl` with `muster_agent_cli.py install`, and syncing runtime bearer tokens from Infisical.
- Every service unit enforces `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=yes`, `PrivateTmp=yes`, `PrivateDevices=yes`, `UMask=0077`, and dedicated unprivileged accounts.
