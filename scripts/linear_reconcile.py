#!/usr/bin/env python3
"""Check the declared Linear workflow states and flat labels (scripts/linear-declared.json) against live state, read-only.  AFC-381.

    python3 scripts/linear_reconcile.py --check                 # live read via the Linear GraphQL API
    python3 scripts/linear_reconcile.py --check --snapshot F    # live read captured in a snapshot file
    python3 scripts/linear_reconcile.py --plan                  # same diff, worded as a plan

There is no --apply in this tool.  AFC-381 gates the apply half on the check half running
clean for all teams;  --apply therefore prints the gate and exits 2 instead of changing
anything.  Teams, apps, webhooks and integrations are Jay's and stay report-only here,
exactly as the issue files them.

Live reads, two routes, both read-only:
  - Direct:  LINEAR_API_KEY from the caller's own credential store (environment for this
    process only, never printed), POSTed to https://api.linear.app/graphql.  Teams are
    enumerated at runtime from the workspace itself;  nothing about the team set is
    hardcoded in this tool.
  - Snapshot:  a JSON file {"teams": [...], "workflowStates": [...], "issueLabels": [...]}
    captured through any read-only route (for example the Fleet Tools linear_query /
    linear_list_* tools).  The snapshot carries a "completeness" object;  a section the
    capture could not enumerate in full must be marked false there, and this tool then
    reports that section UNVERIFIED instead of guessing.  (The Fleet Tools surface caps a
    connection at 10 nodes per response and its label pagination ends early — see the
    first drift report on AFC-381 — so label captures go by exact-name queries for the
    candidate names this tool derives from fleet-apps.json, not by walking pages.)

What is checked:
  - Every live team carries exactly the declared canonical workflow-state template
    (name, type, color, position).  A live team the declaration does not know, or a
    declared state missing / differing on a team, is DRIFT.
  - Flat workspace labels (team null, not a group, no parent):  every declared label
    exists with its declared color;  every live flat label that matches a declared
    family (claimed:<TAG>, seat:<TAG>, app:<slug>) resolves to a tag or slug enumerated
    from fleet-apps.json at check time.  Flat labels outside the declared set and
    families are REPORT-ONLY:  the workspace also holds labels no fleet source declares.
  - Team-scoped labels are REPORT-ONLY (the issue declares the flat workspace set).

Verdicts:  CLEAN, DRIFT, BLOCKED (a needed section could not be read in full).
Exit codes:  0 CLEAN, 1 DRIFT, 2 BLOCKED or a refused mode.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DECLARED = HERE / "linear-declared.json"
FLEET_APPS = HERE.parent / "fleet-apps.json"
API = "https://api.linear.app/graphql"


def fleet_candidates() -> tuple[set[str], set[str]]:
    """(seat tags, app slugs) enumerated from fleet-apps.json at runtime.  No member list lives here."""
    apps = json.loads(FLEET_APPS.read_text())
    tags = {s["tag"] for s in apps.get("seats", [])}
    seat_apps = apps.get("seatApps", {})
    tags |= set(seat_apps.get("bySeat", {}))
    tags |= set(seat_apps.get("extraSeats", {}))
    for pattern in seat_apps.get("patterns", []):
        match = pattern.get("match", "")
        if match.endswith("-*"):
            for role in (pattern.get("lane") or {}).get("roles", []):
                tags.add(f"{match[:-1]}{role}")
    provision = HERE / "zulip_provision_bots.py"
    if provision.exists():
        import ast

        for node in ast.walk(ast.parse(provision.read_text())):
            if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "ROSTER" for t in node.targets
            ):
                for row in ast.literal_eval(node.value):
                    if row[0].startswith("BF-"):
                        tags.add(row[0].upper())
    slugs = set()
    for app in apps.get("apps", []):
        slugs.add(app["acronym"].lower())
        slugs.add(app["repo"].lower())
    slugs |= {v.lower() for v in seat_apps.get("bySeat", {}).values()}
    slugs |= {v.lower() for v in seat_apps.get("extraSeats", {}).values()}
    return tags, slugs


def graphql(query: str, key: str) -> dict:
    req = urllib.request.Request(
        API,
        data=json.dumps({"query": query}).encode(),
        headers={"Authorization": key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read())
    if payload.get("errors"):
        raise RuntimeError(
            f"Linear GraphQL errors: {payload['errors'][0].get('message', 'unknown')}"
        )
    return payload["data"]


def fetch_connection(connection: str, fields: str, key: str) -> list:
    """Every node of one connection, paginated to exhaustion.  A connection that still
    claims a next page after 50 pages raises, so the run lands on BLOCKED instead of
    silently checking a truncated census (Kody finding on PR #3038)."""
    nodes: list = []
    after = None
    for _ in range(50):
        cursor = f', after: "{after}"' if after else ""
        query = (
            "{ "
            + connection
            + "(first: 100"
            + cursor
            + ") { nodes { "
            + fields
            + " } pageInfo { hasNextPage endCursor } } }"
        )
        data = graphql(query, key)[connection]
        nodes.extend(data["nodes"])
        page_info = data.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            return nodes
        after = page_info.get("endCursor")
        if not after:
            raise RuntimeError(f"{connection}: hasNextPage without an endCursor")
    raise RuntimeError(f"{connection}: pagination did not exhaust within 50 pages")


def fetch_live_direct() -> dict:
    key = os.environ.get("LINEAR_API_KEY", "")
    if not key:
        raise RuntimeError(
            "LINEAR_API_KEY is not set for this process; pass --snapshot FILE or provide the caller's own Linear key"
        )
    return {
        "teams": fetch_connection("teams", "id key name", key),
        "workflowStates": fetch_connection(
            "workflowStates", "name type color position team { key }", key
        ),
        "issueLabels": fetch_connection(
            "issueLabels", "name color isGroup team { key } parent { name }", key
        ),
        "completeness": {"teams": True, "workflowStates": True, "issueLabels": True},
    }


def diff(declared: dict, live: dict) -> tuple[list[str], list[str], list[str]]:
    drift: list[str] = []
    report: list[str] = []
    unverified: list[str] = []
    completeness = live.get("completeness") or {}

    def section(name: str) -> list | None:
        if name not in live or completeness.get(name) is False:
            unverified.append(f"{name}: live section missing or marked incomplete in the snapshot")
            return None
        return live[name]

    teams = section("teams")
    states = section("workflowStates")
    labels = section("issueLabels")

    template = {
        (s["name"], s["type"], s["color"], s["position"]) for s in declared["workflowStates"]
    }
    if teams is not None and states is not None:
        live_keys = {t["key"] for t in teams}
        for key in sorted(set(declared["teams"]) - live_keys):
            drift.append(f"team declared but not live: {key}")
        for key in sorted(live_keys - set(declared["teams"])):
            drift.append(f"team live but not declared: {key}")
        by_team: dict[str, set] = {}
        for s in states:
            by_team.setdefault((s.get("team") or {}).get("key"), set()).add(
                (s["name"], s["type"], s["color"], s["position"])
            )
        for key in sorted(live_keys):
            got = by_team.get(key, set())
            for name, *_ in sorted(template - got):
                drift.append(f"team {key}: declared workflow state missing or differing: {name}")
            for name, *_ in sorted(got - template):
                drift.append(f"team {key}: workflow state not in the declared template: {name}")

    if labels is not None:
        tags, slugs = fleet_candidates()
        flat_live = {}
        for lab in labels:
            if lab.get("team") is not None:
                report.append(
                    f"team-scoped label (report-only): {lab['name']} on {(lab['team'] or {}).get('key')}"
                )
                continue
            if lab.get("isGroup") or (lab.get("parent") or {}).get("name"):
                report.append(f"grouped label (report-only): {lab['name']}")
                continue
            flat_live[lab["name"]] = lab.get("color")
        grouped_live = {}
        for lab in labels:
            if lab.get("team") is None and (
                (lab.get("parent") or {}).get("name") or lab.get("isGroup")
            ):
                grouped_live[lab["name"]] = lab.get("color")
        for group, members in sorted((declared.get("labelGroups") or {}).items()):
            for member in members:
                if member["name"] not in grouped_live:
                    report.append(
                        f"grouped label declared in {group} but not live (report-only): {member['name']}"
                    )
                elif grouped_live[member["name"]] != member["color"]:
                    report.append(
                        f"grouped label {member['name']} ({group}): color differs (declared {member['color']}, live {grouped_live[member['name']]}) (report-only)"
                    )
        declared_flat = {lab["name"]: lab["color"] for lab in declared["flatLabels"]}
        for name, color in sorted(declared_flat.items()):
            if name not in flat_live:
                drift.append(f"flat label declared but not live: {name}")
            elif flat_live[name] != color:
                drift.append(
                    f"flat label {name}: color differs (declared {color}, live {flat_live[name]})"
                )
        families = declared.get("labelFamilies", {})
        for name in sorted(set(flat_live) - set(declared_flat)):
            matched = False
            for prefix, fam in families.items():
                if name.startswith(prefix):
                    member = name[len(prefix) :]
                    pool = tags if fam["source"] == "fleet-apps.json seats" else slugs
                    pool = pool | set(fam.get("extraMembers", []))
                    matched = True
                    if (
                        member not in pool
                        and member.upper() not in pool
                        and member not in {p.lower() for p in pool}
                    ):
                        drift.append(
                            f"flat label {name}: {prefix} member {member!r} is not enumerated in {fam['source']}"
                        )
                    elif flat_live[name] != fam["color"]:
                        drift.append(
                            f"flat label {name}: color differs (family declares {fam['color']}, live {flat_live[name]})"
                        )
                    break
            if not matched:
                report.append(f"flat label live but not declared (report-only): {name}")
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
        help="refused: the apply half is gated on a clean check (AFC-381)",
    )
    parser.add_argument(
        "--snapshot", type=Path, help="read live state from this JSON snapshot instead of the API"
    )
    parser.add_argument(
        "--declared",
        type=Path,
        default=DECLARED,
        help="declaration file (default: linear-declared.json beside this script)",
    )
    args = parser.parse_args(argv)

    if args.apply:
        print(
            "VERDICT BLOCKED: --apply is not implemented in this tool.  AFC-381 gates the apply half on the check half passing for all teams, and teams / apps / webhooks / integrations stay Jay's."
        )
        return 2

    declared = json.loads(args.declared.read_text())
    try:
        live = json.loads(args.snapshot.read_text()) if args.snapshot else fetch_live_direct()
    except Exception as exc:  # noqa: BLE001 - a failed live read is a BLOCKED verdict, not a crash
        print(f"VERDICT BLOCKED: live Linear state could not be read ({type(exc).__name__}: {exc})")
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
        f"VERDICT CLEAN: declaration matches live Linear state ({len(report)} report-only line(s))"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
