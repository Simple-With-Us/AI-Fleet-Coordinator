#!/usr/bin/env python3
"""Install a hosted seat's Zulip bot key into the ST-MCP Worker's secrets.

    python3 -I install_seat_key.py GROK-WEB            # checks only, changes nothing
    python3 -I install_seat_key.py GROK-WEB --apply    # wrangler secret put ZULIP_KEY_GROK_WEB
    python3 -I install_seat_key.py GROK-WEB --delete --apply   # remove it (kill switch)

The key never touches a file, a command line, a log or this process's output.
It is read from Infisical (project "AI Fleet Coordinator", or Fleet-OPS for
CODEX and MA, whose keys already live there;  environment prod, folder /zulip,
through the project's read-only `SIMPLE_TOOLS_MCP_SEAT_KEY_*_INFISICAL_READ_TOKEN`
service-token binding), checked against
Zulip, and written to `wrangler secret put` on stdin.  Spec 3.6 says the
Worker gets its copy from Infisical's Cloudflare sync;  until Jay sets that up
(owner item A4), this script is that sync, run by hand.  Rerun it after a
rotation.

Before anything is written it proves the key is fit for the seat, the same
checks the Worker repeats every 10 minutes:  the seat is in HOSTED_SEATS, the
Infisical email matches the seat's configured Worker email binding, and
Zulip's users/me for the key is that bot, a bot, and a member (role 400), never
an administrator or owner.  So an admin key (openai-dot-bot until Fri, Oct 9) is refused and never installed.

Seat keys come only from Infisical:  `--zuliprc` is gone, so nothing is read from
any local credential file (owner 2026-10-18, AFC-347).

Standard library only.  Python 3.11+.  Run from scripts/simple-tools-mcp/.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import fleet_infisical as scoped_secrets

WRANGLER_JSONC = HERE / "wrangler.jsonc"
INFISICAL_API = "https://app.infisical.com"
INFISICAL_PROJECT = "9bf7417a-fbbb-42ca-870c-2b45207233f5"  # AI Fleet Coordinator (INFISICAL.md)
INFISICAL_ENV = "prod"
INFISICAL_PATH = "/zulip"
AFC_TOKEN_ENV = "SIMPLE_TOOLS_MCP_SEAT_KEY_AFC_INFISICAL_READ_TOKEN"
FLEET_OPS_TOKEN_ENV = "SIMPLE_TOOLS_MCP_SEAT_KEY_FLEETOPS_INFISICAL_READ_TOKEN"
# The folder the handoff names live in:  Fleet-OPS prod /global-api-keys.  The Fleet-OPS
# project root is an alias layer:  a name at the root is a reference to a name in a subfolder,
# and the raw route returns that reference rather than the value,  so a root read of
# CLOUDFLARE_JAY_API_KEY comes back as an unexpanded reference and the shared client refuses
# it (verified against the provider on Nov 25 2026).  The read names the folder where the
# literal is.
HANDOFF_FOLDER = "/global-api-keys"
# This consumer's own scoped read-only service token for the one folder it reads.  The token
# lives in the consumer's own store (the owner's login keychain on the Mac, a private file on a
# server);  the store is the authority and is read first,  and an environment binding is used
# only when the token's own grant metadata proves the narrow grant.
TOKEN_ACCOUNTS = {
    HANDOFF_FOLDER: "install-seat-key-ro",
    "/zulip": "install-seat-key-zulip-ro",
}


class BindingRefused(Exception):
    """The consumer's own scoped token is not usable:  the message names the account and the refusal."""


REALM = "https://simplewithus.zulipchat.com"
ACCOUNT_ID = "3a9368057468d0909cafaa85df12d1b7"  # Usage.Jays.Services (decision D1)
MEMBER_ROLE = 400
ADMIN_ROLE = 200
UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)

# Seat -> (Infisical key prefix, Worker secret name, wrangler var for the email, the bot's seat tag source).
SEATS = {
    "CURSOR": ("ZULIP_CURSOR", "ZULIP_KEY_CURSOR", "ZULIP_EMAIL_CURSOR"),
    "CLAUDE": ("ZULIP_CLAUDE", "ZULIP_CLAUDE_API_KEY", "ZULIP_CLAUDE_EMAIL"),
    # The Fleet-OPS seats carry a 5-tuple:  (project, email name, key name,
    # Worker secret name, email var).  A None project is the Fleet-OPS project,
    # resolved at call time by fleet_ops_project():  env
    # INFISICAL_FLEET_OPS_PROJECT_ID, then ~/.simple-tools/fleet-ops-project-id.
    #
    # Codex's bot key already lives in Fleet-OPS prod /zulip as CODEX_ZULIP_*
    # (names verified live 2026-10-23):  read it there instead of duplicating
    # it into the AI Fleet Coordinator project (secret consolidation).
    "CODEX": (
        None,
        "CODEX_ZULIP_EMAIL",
        "CODEX_ZULIP_KEY",
        "ZULIP_KEY_CODEX",
        "ZULIP_EMAIL_CODEX",
    ),
    # MA (Muse Assist, the seat Jay calls Rob):  its bot key already lives in
    # Fleet-OPS prod /zulip as MA_ZULIP_* (names verified live 2026-10-23), so
    # read it there instead of duplicating it into the AI Fleet Coordinator
    # project (secret consolidation).
    "MA": (
        None,
        "MA_ZULIP_EMAIL",
        "MA_ZULIP_KEY",
        "ZULIP_KEY_MA",
        "ZULIP_EMAIL_MA",
    ),
    "JET": ("ZULIP_JET", "ZULIP_KEY_JET", "ZULIP_EMAIL_JET"),
    # Jet's second login (full tools;  JET itself is wake-only):  the same
    # openai-dot-bot key from the same Infisical entry, under its own names.
    "JET-CHAT": ("ZULIP_JET", "ZULIP_KEY_JET_CHAT", "ZULIP_EMAIL_JET_CHAT"),
    "GROK-WEB": ("ZULIP_GROK_WEB", "ZULIP_KEY_GROK_WEB", "ZULIP_EMAIL_GROK_WEB"),
    "ECHO": ("ZULIP_ECHO", "ZULIP_KEY_ECHO", "ZULIP_EMAIL_ECHO"),
    "WISE": ("ZULIP_WISE", "ZULIP_KEY_WISE", "ZULIP_EMAIL_WISE"),
}
# Bot email local parts whose seat tag is not the upper-cased local part
# (cli.py EMAIL_TAG_OVERRIDES, src/contract.js EMAIL_TAG_OVERRIDES).
TAG_OVERRIDES = {
    "muse-assist": "MA",
    "openai-dot": "JET",
    "instinct-bat": "ECHO",
    "instinct-owl": "WISE",
}

# Seats whose bot signs as another seat's tag (src/contract.js
# SEAT_TAG_EXPECTATIONS):  JET-CHAT runs on Jet's bot, so its key signs JET.
EXPECTED_TAGS = {"JET-CHAT": "JET"}


def fail(message: str) -> NoReturn:  # type: ignore[name-defined]
    raise SystemExit(f"install_seat_key: {message}")


def fleet_ops_project() -> str:
    """Fleet-OPS project id: env INFISICAL_FLEET_OPS_PROJECT_ID, then the first
    line of ~/.simple-tools/fleet-ops-project-id (same sources as
    scripts/fleet_infisical.py).  Fails closed when neither holds a UUID."""
    value = os.environ.get("INFISICAL_FLEET_OPS_PROJECT_ID", "").strip()
    if not value:
        try:
            value = (
                (pathlib.Path.home() / ".simple-tools" / "fleet-ops-project-id")
                .read_text(encoding="utf-8")
                .strip()
                .splitlines()[0]
                .strip()
            )
        except (OSError, RuntimeError, UnicodeDecodeError, IndexError):
            # RuntimeError:  Path.home() when no home directory can be found.
            value = ""
    if not value:
        fail(
            "the Fleet-OPS Infisical project id is not set:  set INFISICAL_FLEET_OPS_PROJECT_ID "
            "or put it in ~/.simple-tools/fleet-ops-project-id (it lives in the private fleet-ops inventory)"
        )
    if not UUID_RE.match(value):
        fail(
            "the Fleet-OPS Infisical project id (INFISICAL_FLEET_OPS_PROJECT_ID or "
            "~/.simple-tools/fleet-ops-project-id) is not a UUID"
        )
    return value


def seat_entry(seat: str, *, resolve_project: bool = True) -> tuple[str | None, str, str, str, str]:
    """(project, email name, key name, Worker secret name, email var) for a seat.
    Legacy seats carry a 3-tuple prefix and derive the AFC project + names; the
    Fleet-OPS seats (CODEX, MA) carry the explicit 5-tuple, and their None
    project is resolved at call time by fleet_ops_project().  With
    resolve_project=False that project stays None, for a caller that never
    reads Infisical (the --delete kill switch)."""
    entry = SEATS[seat]
    if len(entry) == 5:
        project, email_name, key_name, secret_name, email_var = entry
        return (
            fleet_ops_project() if project is None and resolve_project else project,
            email_name,
            key_name,
            secret_name,
            email_var,
        )
    prefix, secret_name, email_var = entry
    return INFISICAL_PROJECT, f"{prefix}_EMAIL", f"{prefix}_API_KEY", secret_name, email_var


_READER_LOCK = threading.RLock()
_READER_CACHE = None
_READER_NAME = "_install_seat_key_fleet_infisical"
_MAX_READER_BYTES = 2 * 1024 * 1024


def _infisical_reader():
    """Execute only the fixed canonical sibling source, never an import-path candidate."""
    global _READER_CACHE
    expected = Path(__file__).resolve().parents[1] / "fleet_infisical.py"
    with _READER_LOCK:
        helper = None
        try:
            directory_fd = os.open(expected.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                directory = os.fstat(directory_fd)
                fd = os.open(
                    expected.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory_fd
                )
                with os.fdopen(fd, "rb") as source:
                    before = os.fstat(source.fileno())
                    if not stat.S_ISREG(before.st_mode) or before.st_size > _MAX_READER_BYTES:
                        raise ValueError()
                    raw = source.read(_MAX_READER_BYTES + 1)
                    after = os.fstat(source.fileno())
                current = os.stat(expected.name, dir_fd=directory_fd, follow_symlinks=False)
                current_directory = expected.parent.lstat()
                if (directory.st_dev, directory.st_ino) != (
                    current_directory.st_dev,
                    current_directory.st_ino,
                ):
                    raise ValueError()
            finally:
                os.close(directory_fd)
            fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
            identities = [
                tuple(getattr(info, key) for key in fields) for info in (before, after, current)
            ]
            if len(raw) > _MAX_READER_BYTES or not identities[0] == identities[1] == identities[2]:
                raise ValueError()
            identity = (str(expected), identities[0], hashlib.sha256(raw).digest())
            if _READER_CACHE is not None and _READER_CACHE[0] == identity:
                sys.modules[_READER_NAME] = _READER_CACHE[1]
                return _READER_CACHE[1]
            spec = importlib.util.spec_from_file_location(_READER_NAME, expected)
            if spec is None or spec.loader is None:
                raise ValueError()
            helper = importlib.util.module_from_spec(spec)
            sys.modules[_READER_NAME] = helper
            exec(compile(raw, str(expected), "exec"), vars(helper))
            if not callable(helper.bounded_fetch_project):
                raise ValueError()
            _READER_CACHE = (identity, helper)
            return helper
        except BaseException as exc:
            cached = None if _READER_CACHE is None else _READER_CACHE[1]
            _READER_CACHE = None
            for owned in (helper, cached):
                if owned is not None and sys.modules.get(_READER_NAME) is owned:
                    del sys.modules[_READER_NAME]
            if isinstance(exc, Exception):
                raise ImportError("canonical Infisical reader unavailable") from None
            raise


def _read_infisical_names(names, folder):
    """Read only this caller's named values through the pinned canonical worker."""
    try:
        client = _infisical_reader()
        declared = os.environ.get("INFISICAL_FLEET_OPS_PROJECT_ID", "").strip()
        if not declared:
            return {}
        project = client.infisical_project_id(
            {"INFISICAL_FLEET_OPS_PROJECT_ID": declared}, Path("/")
        )
        token = _own_token(client, folder, project)
        if not token:
            return {}
        return client.bounded_fetch_project(
            project,
            folder,
            {"INFISICAL_ENVIRONMENT": "prod", "INFISICAL_READ_PATHS": folder},
            token=token,
            names=tuple(names),
            timeout=30,
            max_output_bytes=65536,
            strict_records=True,
        )
    except BindingRefused:
        raise
    except Exception:
        return {}


def _own_token(client, folder, project):
    """This consumer's own scoped token:  its own store first,  a bound copy only when it proves itself.

    The store is the authority:  the consumer's own account token is read from the host's approved
    store first,  and it is the credential the read runs under.  An environment binding is a second
    source only when the token's own grant metadata proves it is this consumer's narrow grant:  the
    workspace is the project,  the permissions are exactly read,  the granted folder is exactly this
    one,  and the token's own name is this account.  A general binding scoped to "/" or to several
    folders fails that check,  so it can no longer serve a consumer,  and a hand-set value never
    replaces the reviewed grant.  The refusal names the account the consumer needs and which
    refusal it was."""
    account = TOKEN_ACCOUNTS.get(folder)
    if not account:
        raise BindingRefused("no scoped token covers %s" % folder)
    home = os.environ.get("HOME", "").strip()
    try:
        token, _source = client.consumer_binding(
            account,
            folder,
            dict(os.environ),
            project,
            home=Path(home) if home else None,
        )
    except Exception as exc:  # noqa: BLE001 - a store that cannot answer is a failure, not an empty token
        detail = getattr(exc, "message", "") or type(exc).__name__
        raise BindingRefused(
            "the %s scoped token for %s could not be resolved (%s)" % (account, folder, detail)
        ) from None
    return token


def handoff(name: str) -> str:
    """This caller's bounded named root read, through its own scoped grant.

    The environment is not a source for a value:  the name resolves from Infisical,  and a refusal
    names the account to provision."""
    if name not in (
        "CLOUDFLARE_JAY_ACCOUNT_EMAIL",
        "CLOUDFLARE_JAY_API_KEY",
        "ZULIP_OWNER_USER_ID",
    ):
        fail("unsupported generic handoff name")
    try:
        value = _read_infisical_names((name,), HANDOFF_FOLDER).get(name, "").strip()
    except BindingRefused as exc:
        fail(str(exc))
    if value:
        return value
    fail(f"{name} is not in the scoped Infisical read (name only; no value printed)")


def wrangler_vars() -> dict:
    """wrangler.jsonc vars (comments stripped outside strings)."""
    text = WRANGLER_JSONC.read_text(encoding="utf-8")
    out, i, in_string = [], 0, False
    while i < len(text):
        c = text[i]
        if in_string:
            out.append(c)
            if c == "\\":
                out.append(text[i + 1])
                i += 1
            elif c == '"':
                in_string = False
        elif c == '"':
            in_string = True
            out.append(c)
        elif text.startswith("//", i):
            while i < len(text) and text[i] != "\n":
                i += 1
            continue
        elif text.startswith("/*", i):
            i = text.index("*/", i) + 2
            continue
        else:
            out.append(c)
        i += 1
    return json.loads("".join(out))["vars"]


def http_json(
    method: str, url: str, *, body: dict | None = None, headers: dict | None = None
) -> dict:
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("User-Agent", "simple-tools-mcp install_seat_key")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        fail(
            f"{method} {urllib.parse.urlsplit(url).netloc}{urllib.parse.urlsplit(url).path} answered HTTP {exc.code}"
        )


def infisical_pair(
    email_name: str, key_name: str, project: str = INFISICAL_PROJECT
) -> tuple[str, str]:
    """(email, key) for a seat from Infisical.  Neither is printed."""
    if project == INFISICAL_PROJECT:
        token_name = AFC_TOKEN_ENV
    elif project == fleet_ops_project():
        token_name = FLEET_OPS_TOKEN_ENV
    else:
        fail("unsupported Infisical project")
    account = TOKEN_ACCOUNTS.get(INFISICAL_PATH)
    if not account:
        fail(f"no scoped token covers {INFISICAL_PATH}")
    env = {
        key: value for key, value in os.environ.items() if key not in scoped_secrets.AUTH_ENV_VARS
    }
    env[scoped_secrets.ENV_API] = INFISICAL_API + "/api"
    env[scoped_secrets.ENV_READ_PATHS] = INFISICAL_PATH
    home = os.environ.get("HOME", "").strip()
    try:
        # The store is the authority:  this consumer's own account token is read from the
        # host's approved store first,  and a bound copy is used only when the token's own
        # grant metadata proves it is this consumer's narrow grant.
        token, _source = scoped_secrets.consumer_binding(
            account,
            INFISICAL_PATH,
            env,
            project,
            env_name=token_name,
            home=Path(home) if home else None,
        )
    except Exception as exc:  # noqa: BLE001 - the reason names the account and the refusal
        detail = getattr(exc, "message", "") or type(exc).__name__
        fail(f"the {account} scoped token could not be resolved ({detail})")
    try:
        found = scoped_secrets.fetch_project(
            project, INFISICAL_PATH, env, token=token, names=(email_name, key_name)
        )
    except scoped_secrets.SecretsError as exc:
        fail("Infisical scoped read failed (" + exc.message + ")")
    email, key = found.get(email_name, ""), found.get(key_name, "")
    if not email or not key:
        fail(
            f"{email_name} or {key_name} is missing or empty in Infisical {INFISICAL_ENV}{INFISICAL_PATH} (project {project})"
        )
    return email.strip(), key.strip()


def seat_tag(user: dict) -> str:
    local = str(user.get("email") or "").split("@", 1)[0].lower()
    local = local.removesuffix("-bot")
    return TAG_OVERRIDES.get(local, local.upper())


def zulip_me(email: str, key: str) -> dict:
    basic = base64.b64encode(f"{email}:{key}".encode()).decode()
    return http_json("GET", f"{REALM}/api/v1/users/me", headers={"Authorization": "Basic " + basic})


def wrangler(args: list[str], stdin: str | None, key_for_scrub: str) -> int:
    env = dict(os.environ)
    env.update(
        {
            "CLOUDFLARE_ACCOUNT_ID": ACCOUNT_ID,
            "CLOUDFLARE_EMAIL": handoff("CLOUDFLARE_JAY_ACCOUNT_EMAIL"),
            "CLOUDFLARE_API_KEY": handoff("CLOUDFLARE_JAY_API_KEY"),
            "WRANGLER_SEND_METRICS": "false",
        }
    )
    proc = subprocess.run(
        ["npx", "--no-install", "wrangler", *args],
        cwd=HERE,
        env=env,
        input=stdin,
        capture_output=True,
        text=True,
        timeout=600,
    )
    for stream in (proc.stdout, proc.stderr):
        for line in stream.splitlines():
            if key_for_scrub and key_for_scrub in line:
                line = line.replace(key_for_scrub, "[redacted]")
            print("  wrangler: " + line)
    return proc.returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("seat", choices=sorted(SEATS))
    parser.add_argument(
        "--apply", action="store_true", help="write the Worker secret (default:  checks only)"
    )
    parser.add_argument(
        "--delete", action="store_true", help="remove the Worker secret instead (with --apply)"
    )
    args = parser.parse_args()

    # The kill switch needs only the Worker secret name and never reads
    # Infisical, so the Fleet-OPS project id is resolved after it:  a malformed
    # INFISICAL_FLEET_OPS_PROJECT_ID or id file never blocks removing a key.
    _, email_name, key_name, secret_name, email_var = seat_entry(args.seat, resolve_project=False)
    vars_ = wrangler_vars()
    hosted = [s.strip() for s in str(vars_.get("HOSTED_SEATS", "")).split(",") if s.strip()]

    if args.delete:
        print(f"{'Removing' if args.apply else 'Would remove'} Worker secret {secret_name}.")
        if not args.apply:
            return 0
        return wrangler(["secret", "delete", secret_name], "y\n", "")

    project = seat_entry(args.seat)[0]

    if args.seat not in hosted:
        fail(
            f"{args.seat} is not in HOSTED_SEATS ({', '.join(hosted) or 'none'}) in wrangler.jsonc;  add it there first (DEPLOY.md)"
        )
    expected_email = str(vars_.get(email_var, "")).strip().lower()
    source = "Infisical"
    email, key = infisical_pair(email_name, key_name, project=project)
    checks = []
    checks.append((f"{source} email equals {email_var}", email.lower() == expected_email))
    checks.append(("key is 32 letters and digits", bool(re.fullmatch(r"[A-Za-z0-9]{32}", key))))
    me = zulip_me(email, key)
    role = me.get("role")
    checks.append(("users/me is a bot", me.get("is_bot") is True))
    checks.append(
        ("users/me email is the seat's bot", str(me.get("email") or "").lower() == expected_email)
    )
    checks.append(
        (
            f"users/me signs as {EXPECTED_TAGS.get(args.seat, args.seat)}",
            seat_tag(me) == EXPECTED_TAGS.get(args.seat, args.seat),
        )
    )
    # The signing tag alone never grants the seat:  the bot's owner must be the
    # pinned fleet owner.  handoff fails closed when the pin is unavailable.
    checks.append(
        (
            "users/me bot owner is the pinned fleet owner (ZULIP_OWNER_USER_ID)",
            str(me.get("bot_owner_id")) == handoff("ZULIP_OWNER_USER_ID"),
        )
    )
    # Member (400) and administrator (200) both serve (owner 2026-11-28:  admin
    # status must not break a seat);  the is_admin flag must agree with the role.
    role_ok = (role == MEMBER_ROLE and not me.get("is_admin")) or (
        role == ADMIN_ROLE and me.get("is_admin") is True
    )
    checks.append(
        (
            f"role is member (400) or admin (200), live role {role}",
            role_ok and not me.get("is_owner"),
        )
    )
    for label, ok in checks:
        print(f"{'PASS' if ok else 'FAIL'}  {label}")
    if not all(ok for _, ok in checks):
        fail("refused:  this key is not fit for a hosted seat (spec 3.6), nothing was written")
    if not args.apply:
        print(f"Checks pass.  Rerun with --apply to write Worker secret {secret_name}.")
        return 0
    print(f"Writing Worker secret {secret_name} (value on stdin, never printed).")
    return wrangler(["secret", "put", secret_name], key, key)


if __name__ == "__main__":
    sys.exit(main())
