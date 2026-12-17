"""Offline schema checks for release proof, not evidence collection or authority."""

from __future__ import annotations

from main_release_plan import Refused, _fixed_hex

_RUNTIMES = frozenset({"server", "mac", "hosted"})


def qualify_service(plan, proof):
    """Qualify a trusted adapter's initial service receipt after restart.

    Never interpret caller-provided data as proof. The operator-owned adapter
    must verify service identity, live audit and read results independently;
    this function only binds its completed checks to the candidate inventory.
    """
    fields = {
        "sourceCommit",
        "candidateInventorySha256",
        "serviceGeneration",
        "previousGeneration",
        "outstandingWritesBefore",
        "unverifiedWritesAfter",
        "health",
        "authenticatedRead",
    }
    if (
        not isinstance(plan, dict)
        or not isinstance(proof, dict)
        or set(proof) != fields
        or plan.get("verdict") != "candidate"
    ):
        raise Refused("incomplete-service-proof")
    if (
        proof["sourceCommit"] != plan.get("sourceCommit")
        or proof["candidateInventorySha256"] != plan.get("candidateInventorySha256")
        or not _fixed_hex(proof["serviceGeneration"], 64)
        or not _fixed_hex(proof["previousGeneration"], 64)
        or proof["serviceGeneration"] == proof["previousGeneration"]
    ):
        raise Refused("service-proof-not-bound-to-candidate")
    if (
        type(proof["outstandingWritesBefore"]) is not int
        or proof["outstandingWritesBefore"] != 0
        or type(proof["unverifiedWritesAfter"]) is not int
        or proof["unverifiedWritesAfter"] != 0
        or proof["health"] != 200
        or proof["authenticatedRead"] is not True
    ):
        raise Refused("service-not-qualified")
    return {
        "serviceState": "qualified",
        "sourceCommit": proof["sourceCommit"],
        "candidateInventorySha256": proof["candidateInventorySha256"],
        "serviceGeneration": proof["serviceGeneration"],
    }


def client_coverage(service, client_proofs):
    """A release may be healthy while one or more existing clients are unverified."""
    if (
        not isinstance(service, dict)
        or service.get("serviceState") != "qualified"
        or not _fixed_hex(service.get("serviceGeneration"), 64)
    ):
        raise Refused("qualified-service-receipt-required")
    if not isinstance(client_proofs, dict) or set(client_proofs) - _RUNTIMES:
        raise Refused("unexpected-client-surface")
    verified = []
    for surface, proof in sorted(client_proofs.items()):
        if (
            not isinstance(proof, dict)
            or set(proof) != {"sourceCommit", "serviceGeneration", "authenticatedRead"}
            or proof["sourceCommit"] != service["sourceCommit"]
            or proof["serviceGeneration"] != service["serviceGeneration"]
            or proof["authenticatedRead"] is not True
        ):
            raise Refused("client-proof-not-bound-to-service")
        verified.append(surface)
    return {"verified": tuple(verified), "unverified": tuple(sorted(_RUNTIMES - set(verified)))}


def qualify_rollback(plan, proof):
    """Separate restored-service proof from successful-candidate proof."""
    fields = {
        "baselineCommit",
        "restoredInventorySha256",
        "serviceGeneration",
        "failedGeneration",
        "unverifiedWritesAfter",
        "health",
        "authenticatedRead",
    }
    if (
        not isinstance(plan, dict)
        or not isinstance(proof, dict)
        or set(proof) != fields
        or plan.get("verdict") != "candidate"
    ):
        raise Refused("incomplete-rollback-proof")
    if (
        proof["baselineCommit"] != plan.get("baselineCommit")
        or proof["restoredInventorySha256"] != plan.get("beforeInventorySha256")
        or not _fixed_hex(proof["serviceGeneration"], 64)
        or not _fixed_hex(proof["failedGeneration"], 64)
        or proof["serviceGeneration"] == proof["failedGeneration"]
    ):
        raise Refused("rollback-proof-not-bound-to-baseline")
    if (
        type(proof["unverifiedWritesAfter"]) is not int
        or proof["unverifiedWritesAfter"] != 0
        or proof["health"] != 200
        or proof["authenticatedRead"] is not True
    ):
        raise Refused("rollback-not-qualified")
    return {
        "serviceState": "restored",
        "sourceCommit": proof["baselineCommit"],
        "restoredInventorySha256": proof["restoredInventorySha256"],
        "serviceGeneration": proof["serviceGeneration"],
    }
