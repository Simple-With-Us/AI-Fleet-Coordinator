#!/usr/bin/env python3
"""Fleet template sync (AFC-376, GitOps G8).

Deterministic check / apply / plan for the per-repo templates that are
copied once at onboarding and then drift:

  1. The managed block in each repo's AGENTS.md, whose source is this
     repo's TEMPLATE-AGENTS.md.  The block lives between the markers
     BEGIN_MARKER / END_MARKER below.
  2. The workflow templates in github-workflows-template/workflows/,
     which must exist byte-identical at .github/workflows/<name> in
     each target repo.
  3. Each repo's renovate.json, whose "extends" must reference the
     shared fleet preset (renovate-presets/fleet.json in this repo).

Target repos are enumerated at runtime from fleet-apps.json (the
"owner" and each app's "repo" / "codeDir"); no repo list is hardcoded
here.  The source repo itself (the repo that owns fleet-apps.json,
named by --source-repo) is exempt: it is the origin of the templates,
not a target.

Modes:
  --check (default)  Read-only.  Prints one line per repo and a final
                     VERDICT line.  Exit 0 = VERDICT CLEAN,
                     1 = VERDICT DRIFT, 2 = VERDICT BLOCKED (at least
                     one repo could not be verified; a repo that
                     cannot be read is never reported as clean).
  --apply            Rewrite drifted files in the local checkouts
                     (managed block, workflow copies, renovate
                     "extends").  Prints the same verdict lines for
                     the pre-apply state, then APPLIED lines.
  --plan             Print a JSON sync-PR plan to stdout: for every
                     drifted repo with a local checkout, the branch
                     name, PR title, and the full new content of each
                     file that would change.  A relay driver consumes
                     this plan to open one sync PR per repo through
                     the Fleet Tools git-relay (git-data commit +
                     gr_open_pr); this script never talks to GitHub
                     itself.

Per the issue's sequencing rule, the apply half (sync PRs) starts only
after a check run has completed for the whole fleet; a BLOCKED verdict
means the fleet state is unproven, not clean.

Usage:
  python3 scripts/template_sync.py [--check|--apply|--plan]
      [--source-root DIR] [--code-root DIR] [--only REPO ...]
"""

import argparse
import json
import sys
from pathlib import Path

BEGIN_MARKER = (
    "<!-- BEGIN FLEET TEMPLATE (managed by scripts/template_sync.py; do not edit inside) -->"
)
END_MARKER = "<!-- END FLEET TEMPLATE -->"
BRANCH = "Muse-Assist/template-sync"
PR_TITLE = "[ROB] Sync fleet templates from AI-Fleet-Coordinator"


def load_targets(source_root):
    """Enumerate target repos from fleet-apps.json at runtime.

    The file's shape is validated before anything reads it: a malformed
    fleet-apps.json is a precise configuration error, never a downstream
    type error or an invalid target path."""
    data = json.loads((source_root / "fleet-apps.json").read_text())
    if not isinstance(data, dict):
        raise SystemExit("fleet-apps.json: top level must be an object")
    owner = data.get("owner")
    if not isinstance(owner, str) or not owner.strip():
        raise SystemExit("fleet-apps.json: 'owner' must be a non-empty string")
    apps = data.get("apps")
    if not isinstance(apps, list):
        raise SystemExit("fleet-apps.json: 'apps' must be a list")
    targets = []
    for i, app in enumerate(apps):
        if not isinstance(app, dict):
            raise SystemExit(f"fleet-apps.json: apps[{i}] must be an object")
        repo = app.get("repo")
        if not isinstance(repo, str) or not repo.strip():
            raise SystemExit(f"fleet-apps.json: apps[{i}].repo must be a non-empty string")
        code_dir = app.get("codeDir", repo)
        if not isinstance(code_dir, str) or not code_dir.strip():
            raise SystemExit(f"fleet-apps.json: apps[{i}].codeDir must be a non-empty string")
        code_path = Path(code_dir)
        if code_path.is_absolute() or ".." in code_path.parts:
            raise SystemExit(
                f"fleet-apps.json: apps[{i}].codeDir must be a relative path "
                "inside the code root (no absolute paths, no '..')"
            )
        targets.append({"repo": repo, "codeDir": code_dir})
    return owner, targets


def preset_ref(owner, source_repo):
    return f"local>{owner}/{source_repo}//renovate-presets/fleet"


def managed_block(template_text):
    return f"{BEGIN_MARKER}\n{template_text.rstrip()}\n{END_MARKER}\n"


def check_agents(text, template_text):
    """Return (status, new_text). status in ok|missing|drift."""
    block = managed_block(template_text)
    if text is None:
        return "missing", block if False else None
    start = text.find(BEGIN_MARKER)
    end = text.find(END_MARKER)
    if start < 0 or end < 0 or end < start:
        return "missing", None
    current = text[start : end + len(END_MARKER) + 1]
    if current == block:
        return "ok", None
    return "drift", None


def apply_agents(text, template_text):
    block = managed_block(template_text)
    if text is None or not text.strip():
        return block
    start = text.find(BEGIN_MARKER)
    end = text.find(END_MARKER)
    if start >= 0 and end > start:
        return text[:start] + block + text[end + len(END_MARKER) + 1 :].lstrip("\n")
    return text.rstrip() + "\n\n" + block


def check_repo(checkout, source_root, owner, source_repo):
    """Return (items, fixes) where items is a list of (name, status)
    and fixes maps repo-relative path -> full new content for drift."""
    items = []
    fixes = {}
    template_text = (source_root / "TEMPLATE-AGENTS.md").read_text()

    agents_path = checkout / "AGENTS.md"
    agents_text = agents_path.read_text() if agents_path.exists() else None
    status, _ = check_agents(agents_text, template_text)
    items.append(("agents-block", status))
    if status != "ok":
        fixes["AGENTS.md"] = apply_agents(agents_text, template_text)

    tmpl_dir = source_root / "github-workflows-template" / "workflows"
    for tmpl in sorted(tmpl_dir.iterdir()):
        if not tmpl.is_file():
            continue
        rel = f".github/workflows/{tmpl.name}"
        dest = checkout / rel
        want = tmpl.read_bytes()
        if not dest.exists():
            items.append((f"workflow:{tmpl.name}", "missing"))
            fixes[rel] = want.decode()
        elif dest.read_bytes() != want:
            items.append((f"workflow:{tmpl.name}", "drift"))
            fixes[rel] = want.decode()
        else:
            items.append((f"workflow:{tmpl.name}", "ok"))

    renovate_path = checkout / "renovate.json"
    ref = preset_ref(owner, source_repo)
    if not renovate_path.exists():
        items.append(("renovate-preset", "missing"))
        fixes["renovate.json"] = (
            json.dumps(
                {
                    "$schema": "https://docs.renovatebot.com/renovate-schema.json",
                    "extends": ["config:recommended", ref],
                },
                indent=2,
            )
            + "\n"
        )
    else:
        try:
            cfg = json.loads(renovate_path.read_text())
        except json.JSONDecodeError:
            items.append(("renovate-preset", "unparseable"))
        else:
            extends = cfg.get("extends") or []
            if ref in extends:
                items.append(("renovate-preset", "ok"))
            else:
                items.append(("renovate-preset", "drift"))
                cfg["extends"] = list(extends) + [ref]
                fixes["renovate.json"] = json.dumps(cfg, indent=2) + "\n"
    return items, fixes


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="read-only check (default)")
    mode.add_argument(
        "--apply", action="store_true", help="rewrite drifted files in local checkouts"
    )
    mode.add_argument("--plan", action="store_true", help="print a JSON sync-PR plan")
    ap.add_argument(
        "--source-root",
        default=str(Path(__file__).resolve().parent.parent),
        help="checkout of the source repo (holds fleet-apps.json and the templates)",
    )
    ap.add_argument(
        "--code-root",
        default=None,
        help="directory holding one checkout per target repo (default: source root's parent)",
    )
    ap.add_argument(
        "--source-repo",
        default="AI-Fleet-Coordinator",
        help="name of the source repo in fleet-apps.json (exempt from checks)",
    )
    ap.add_argument("--only", nargs="*", default=None, help="restrict to these repo names")
    args = ap.parse_args(argv)

    source_root = Path(args.source_root)
    code_root = Path(args.code_root) if args.code_root else source_root.parent
    owner, targets = load_targets(source_root)

    plan = []
    rep = (lambda *a: print(*a, file=sys.stderr)) if args.plan else print
    any_drift = False
    any_blocked = False
    for target in targets:
        repo = target["repo"]
        if args.only and repo not in args.only:
            continue
        if repo == args.source_repo:
            rep(f"REPO {repo} SOURCE (exempt)")
            continue
        checkout = (code_root.resolve() / target["codeDir"]).resolve()
        if not checkout.is_relative_to(code_root.resolve()):
            raise SystemExit(
                f"fleet-apps.json: codeDir for {repo} resolves outside the code root"
            )
        if not checkout.is_dir():
            rep(f"REPO {repo} UNVERIFIED no-checkout at {checkout}")
            any_blocked = True
            continue
        items, fixes = check_repo(checkout, source_root, owner, args.source_repo)
        bad = [(n, s) for n, s in items if s != "ok"]
        if any(s == "unparseable" for _, s in bad):
            rep(f"REPO {repo} UNVERIFIED " + " ".join(f"{n}={s}" for n, s in bad))
            any_blocked = True
            continue
        if not bad:
            rep(f"REPO {repo} CLEAN")
            continue
        any_drift = True
        rep(f"REPO {repo} DRIFT " + " ".join(f"{n}={s}" for n, s in bad))
        if args.apply:
            for rel, content in fixes.items():
                dest = checkout / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(content)
                print(f"APPLIED {repo} {rel}")
        if args.plan:
            plan.append(
                {
                    "repo": f"{owner}/{repo}",
                    "branch": BRANCH,
                    "title": PR_TITLE,
                    "files": [
                        {"path": rel, "content": content} for rel, content in sorted(fixes.items())
                    ],
                }
            )

    if args.plan:
        print(
            json.dumps(
                {
                    "verdict": "BLOCKED" if any_blocked else "DRIFT" if any_drift else "CLEAN",
                    "sync_prs": plan,
                },
                indent=2,
            )
        )
    verdict = "BLOCKED" if any_blocked else "DRIFT" if any_drift else "CLEAN"
    rep(f"VERDICT {verdict}")
    return 2 if any_blocked else 1 if any_drift else 0


if __name__ == "__main__":
    sys.exit(main())
