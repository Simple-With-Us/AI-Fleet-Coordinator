#!/usr/bin/env python3
"""Check the declared Zulip realm (scripts/zulip-declared.json) against live state, read-only.  AFC-377.

    python3 scripts/zulip_reconcile.py --check                 # live read via the Zulip API
    python3 scripts/zulip_reconcile.py --check --snapshot F    # live read captured in a snapshot file
    python3 scripts/zulip_reconcile.py --plan                  # same diff, worded as a plan

There is no --apply in this tool.  The issue (AFC-377) gates the apply half on the check half
running clean, and bot creation / key rotation stay owner-run (scripts/zulip_provision_bots.py);
--apply therefore prints the gate and exits 2 instead of changing anything.

Live reads, two routes, both read-only:
  - Direct:  ZULIP_SITE, ZULIP_EMAIL and ZULIP_API_KEY from the caller's own credential store
    (environment for this process only, never printed).  GET /streams, GET /users,
    GET /user_groups and GET /streams/<id>/members.
  - Snapshot:  a JSON file with the same shapes, captured through any read-only route
    (for example the Fleet Tools zulip_channels / zulip_users / zulip_user_groups /
    zulip_channel_members tools).  A snapshot that is missing a section the declaration
    needs makes that section UNVERIFIED, never clean.

The declaration's bot roster is not re-listed here:  at --check time this tool re-reads
fleet-apps.json (the fleet's own seat registry, one directory up) and the ROSTER in
scripts/zulip_provision_bots.py, and refuses to run (VERDICT BLOCKED) when the declaration's
roster no longer matches those sources.  That keeps the declaration honest:  edit the sources
and the declaration together, or the check names the skew.

Verdicts:  CLEAN (no drift), DRIFT (declared state differs; each line names the item),
BLOCKED (a needed live section could not be read, so no verdict on it is claimed).
Exit codes:  0 CLEAN, 1 DRIFT, 2 BLOCKED or a refused mode.
User groups and realm settings are check-only by design (AFC-377):  live groups with no
declared counterpart, and declared bots found live under a different display name, are
reported;  undeclared live bots and channels are REPORT-ONLY lines and never flip the
verdict on their own, because the realm also holds integration bots and debris accounts
that no fleet source declares.
"""

from __future__ import annotations

import argparse
import ast
import base64
import json
import os
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DECLARED = HERE / "zulip-declared.json"
FLEET_APPS = HERE.parent / "fleet-apps.json"
PROVISION = HERE / "zulip_provision_bots.py"
SUBSCRIPTION_CHANNELS = ("Work-In-Progress", "Alerts", "Builds", "Trading", "Ideas")


def declared_roster_from_sources() -> list[dict]:
    """The roster the fleet's own sources declare, enumerated at runtime.  No member list lives here."""
    apps = json.loads(FLEET_APPS.read_text())
    roster: list[dict] = []
    for seat in apps.get("seats", []):
        email = seat.get("zulipBotEmail")
        if seat.get("retired") or not email:
            continue
        roster.append({"seat": seat["tag"], "email": email, "fileCode": seat.get("zulipFileCode")})
    tree = ast.parse(PROVISION.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "ROSTER" for t in node.targets
        ):
            for row in ast.literal_eval(node.value):
                display, short, file_code = row
                if not display.startswith("BF-"):
                    continue
                roster.append(
                    {
                        "seat": display.upper(),
                        "email": f"{short}-bot@simplewithus.zulipchat.com",
                        "fileCode": file_code,
                    }
                )
    return roster


def fetch_live_direct() -> dict:
    site = os.environ.get("ZULIP_SITE", "https://simplewithus.zulipchat.com").rstrip("/")
    email, key = os.environ.get("ZULIP_EMAIL", ""), os.environ.get("ZULIP_API_KEY", "")
    if not email or not key:
        raise RuntimeError(
            "ZULIP_EMAIL / ZULIP_API_KEY are not set for this process; "
            "pass --snapshot FILE or provide the caller's own Zulip credentials"
        )
    auth = base64.b64encode(f"{email}:{key}".encode()).decode()

    def get(path: str):
        req = urllib.request.Request(
            site + "/api/v1" + path, headers={"Authorization": f"Basic {auth}"}
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())

    streams = get("/streams")["streams"]
    users = get("/users")["members"]
    groups = get("/user_groups")["user_groups"]
    members = {}
    for stream in streams:
        if stream["name"] in SUBSCRIPTION_CHANNELS:
            got = get(f"/streams/{stream['stream_id']}/members")
            by_id = {u["user_id"]: u for u in users}
            members[stream["name"]] = [
                by_id[uid]["email"] for uid in got["subscribers"] if uid in by_id
            ]
    return {
        "channels": [
            {
                "name": s["name"],
                "description": s.get("description", ""),
                "public": not s.get("invite_only", False),
            }
            for s in streams
        ],
        "users": [
            {
                "email": u["email"],
                "full_name": u["full_name"],
                "is_bot": u["is_bot"],
                "is_active": u["is_active"],
                "role": u["role"],
            }
            for u in users
        ],
        "user_groups": [{"name": g["name"]} for g in groups],
        "channel_members": members,
    }


def diff(declared: dict, live: dict) -> tuple[list[str], list[str], list[str]]:
    """Return (drift, report_only, unverified) lines."""
    drift: list[str] = []
    report: list[str] = []
    unverified: list[str] = []

    if "channels" not in live:
        unverified.append("channels: live section missing from the snapshot")
        live_channels = {}
    else:
        live_channels = {c["name"]: c for c in live["channels"]}
    for want in declared["channels"]:
        got = live_channels.get(want["name"])
        if got is None:
            drift.append(f"channel missing live: {want['name']}")
            continue
        if (got.get("description") or "") != want["description"]:
            drift.append(
                f"channel {want['name']}: description differs (declared {want['description']!r}, live {got.get('description')!r})"
            )
        if (
            "public" in want
            and got.get("public") is not None
            and bool(got["public"]) != bool(want["public"])
        ):
            drift.append(
                f"channel {want['name']}: public differs (declared {want['public']}, live {got['public']})"
            )
    for name in sorted(set(live_channels) - {c["name"] for c in declared["channels"]}):
        report.append(f"channel live but not declared (report-only): {name}")

    if "users" not in live:
        unverified.append("bots: live section missing from the snapshot")
        live_users = {}
    else:
        live_users = {u["email"]: u for u in live["users"]}
    declared_emails = set()
    for bot in declared["bots"]:
        declared_emails.add(bot["email"])
        got = live_users.get(bot["email"])
        if got is None:
            drift.append(f"bot missing live: {bot['seat']} <{bot['email']}>")
            continue
        if not got.get("is_bot"):
            drift.append(f"bot {bot['seat']} <{bot['email']}>: live account is not a bot")
        if got.get("is_active") is False:
            drift.append(f"bot {bot['seat']} <{bot['email']}>: live account is deactivated")
        if bot.get("displayName") and got.get("full_name") != bot["displayName"]:
            report.append(
                f"bot {bot['seat']} <{bot['email']}>: display name differs (declared {bot['displayName']!r}, live {got.get('full_name')!r}) (report-only)"
            )
    for email in sorted(set(live_users) - declared_emails):
        if live_users[email].get("is_bot"):
            report.append(f"bot live but not declared (report-only): {email}")

    members = live.get("channel_members")
    if members is None:
        unverified.append("subscriptions: live section missing from the snapshot")
    else:
        for channel in declared["subscriptionChannels"]:
            subs = members.get(channel)
            if subs is None:
                unverified.append(f"subscriptions: channel {channel} not present in the snapshot")
                continue
            sub_set = set(subs)
            for bot in declared["bots"]:
                if bot["email"] not in sub_set:
                    drift.append(
                        f"subscription missing: {bot['seat']} <{bot['email']}> is not a member of #{channel}"
                    )

    if "user_groups" not in live:
        unverified.append(
            "user groups: live section missing from the snapshot (check-only section)"
        )
    else:
        live_groups = {g["name"] for g in live["user_groups"]}
        for name in declared.get("userGroupsCheckOnly", []):
            if name not in live_groups:
                report.append(f"user group declared but not live (check-only): {name}")
        for name in sorted(live_groups - set(declared.get("userGroupsCheckOnly", []))):
            report.append(f"user group live but not declared (check-only): {name}")
    return drift, report, unverified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check", action="store_true", help="diff the declaration against live state (default)"
    )
    mode.add_argument("--plan", action="store_true", help="the same diff, worded as a plan")
    mode.add_argument(
        "--apply",
        action="store_true",
        help="refused: the apply half is gated on a clean check (AFC-377)",
    )
    parser.add_argument(
        "--snapshot", type=Path, help="read live state from this JSON snapshot instead of the API"
    )
    parser.add_argument(
        "--declared",
        type=Path,
        default=DECLARED,
        help="declaration file (default: zulip-declared.json beside this script)",
    )
    args = parser.parse_args(argv)

    if args.apply:
        print(
            "VERDICT BLOCKED: --apply is not implemented in this tool.  AFC-377 gates the apply half on the check half running clean, and bot creation / key rotation stay owner-run (scripts/zulip_provision_bots.py)."
        )
        return 2

    declared = json.loads(args.declared.read_text())

    source_roster = {(b["seat"], b["email"]) for b in declared_roster_from_sources()}
    declared_roster = {(b["seat"], b["email"]) for b in declared["bots"]}
    if source_roster != declared_roster:
        print(
            "VERDICT BLOCKED: the declaration's bot roster no longer matches its sources (fleet-apps.json seats + zulip_provision_bots.py ROSTER)."
        )
        for seat, email in sorted(source_roster - declared_roster):
            print(f"  in sources, not declared: {seat} <{email}>")
        for seat, email in sorted(declared_roster - source_roster):
            print(f"  declared, not in sources: {seat} <{email}>")
        return 2

    try:
        live = json.loads(args.snapshot.read_text()) if args.snapshot else fetch_live_direct()
    except Exception as exc:  # noqa: BLE001 - a failed live read is a BLOCKED verdict, not a crash
        print(f"VERDICT BLOCKED: live Zulip state could not be read ({type(exc).__name__}: {exc})")
        return 2

    drift, report, unverified = diff(declared, live)
    word = "PLAN" if args.plan else "CHECK"
    for line in drift:
        print(f"DRIFT {line}")
    for line in report:
        print(f"REPORT {line}")
    for line in unverified:
        print(f"UNVERIFIED {line}")
    if unverified:
        print(
            f"VERDICT BLOCKED: {word} incomplete — {len(unverified)} section(s) unverified, {len(drift)} drift line(s), {len(report)} report-only line(s)"
        )
        return 2
    if drift:
        print(f"VERDICT DRIFT: {len(drift)} drift line(s), {len(report)} report-only line(s)")
        return 1
    print(
        f"VERDICT CLEAN: declaration matches live Zulip state ({len(report)} report-only line(s))"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
