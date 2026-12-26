"""Verify the signed app and widget in a locally exported Muster TestFlight IPA."""

import argparse
import plistlib
import stat
import subprocess
import tempfile
import zipfile
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from verify_device_archive import check_bundle

TEAM = "CC8UTF7ATG"
BUNDLE_ID = "com.simplewithus.muster.ios"
APP_GROUP = "group.com.simplewithus.muster"
GROUP_KEY = "com.apple.security.application-groups"
CODESIGN = "/usr/bin/codesign"


def extract_payload(ipa, destination):
    with zipfile.ZipFile(ipa) as archive:
        for member in archive.infolist():
            if not member.filename.startswith("Payload/"):
                continue
            path = PurePosixPath(member.filename)
            mode = member.external_attr >> 16
            if ".." in path.parts or stat.S_ISLNK(mode):
                raise ValueError("Unexpected link or path in the IPA payload")
            file = destination / path
            if not member.is_dir() and file.exists():
                raise ValueError("Duplicate file in the IPA payload")
            archive.extract(member, destination)
            if not member.is_dir() and mode & 0o111:
                file.chmod(0o700)


def signing_tool(bundle, operation, *args):
    try:
        result = subprocess.run(args, capture_output=True, check=False, timeout=60)
    except subprocess.TimeoutExpired:
        raise ValueError(f"{bundle.name} timed out during {operation}") from None
    if result.returncode:
        raise ValueError(f"{bundle.name} failed {operation} (exit {result.returncode})")
    return result.stdout


def check_profile(bundle, identifier, signed, profile, leaf):
    if not isinstance(profile, dict) or not isinstance(signed, dict):
        raise ValueError(f"Invalid signing metadata for {bundle.name}")
    expires = profile.get("ExpirationDate")
    if not isinstance(expires, datetime) or expires.replace(tzinfo=UTC) <= datetime.now(UTC):
        raise ValueError(f"{bundle.name} needs a current provisioning profile")
    if (
        profile.get("TeamIdentifier") != [TEAM]
        or "iOS" not in profile.get("Platform", [])
        or "ProvisionedDevices" in profile
        or profile.get("ProvisionsAllDevices", False) is not False
    ):
        raise ValueError(f"{bundle.name} needs this team's App Store distribution profile")
    if not leaf or leaf not in profile.get("DeveloperCertificates", []):
        raise ValueError(f"{bundle.name} signing certificate is absent from the profile")
    allowed = profile.get("Entitlements")
    if not isinstance(allowed, dict) or allowed.get("beta-reports-active") is not True:
        raise ValueError(f"{bundle.name} profile does not authorize App Store beta distribution")
    # The App ID prefix can differ from the team identifier on older accounts.
    prefixes = profile.get("ApplicationIdentifierPrefix", [])
    expected_ids = {f"{prefix}.{identifier}" for prefix in prefixes}
    if allowed.get("application-identifier") not in expected_ids:
        raise ValueError(f"{bundle.name} needs a profile for its exact application identifier")
    if signed.get("application-identifier") != allowed["application-identifier"]:
        raise ValueError(f"{bundle.name} signed application identifier differs from its profile")
    for entitlements in (allowed, signed):
        if entitlements.get("com.apple.developer.team-identifier") != TEAM:
            raise ValueError(f"{bundle.name} has an unexpected entitlement team")
        if entitlements.get("get-task-allow", False) is not False:
            raise ValueError(f"{bundle.name} allows debugging")
    groups = allowed.get(GROUP_KEY)
    if (
        not isinstance(groups, list)
        or APP_GROUP not in groups
        or signed.get(GROUP_KEY) != [APP_GROUP]
    ):
        raise ValueError(f"{bundle.name} needs the signed and provisioned Muster App Group")


def check_signature(bundle, identifier, scratch):
    # Apple WWDR CPS identifies 1.2.840.113635.100.6.1.4 as iPhone Software Submission Signing.
    requirement = (
        f'anchor apple generic and identifier "{identifier}" and '
        f'certificate leaf[subject.OU] = "{TEAM}" and '
        "certificate leaf[field.1.2.840.113635.100.6.1.4] exists"
    )
    signing_tool(
        bundle,
        "distribution signature verification",
        CODESIGN,
        "--verify",
        "--strict",
        "--all-architectures",
        f"-R={requirement}",
        bundle,
    )
    signed = signing_tool(
        bundle,
        "reading signed entitlements",
        CODESIGN,
        "--display",
        "--entitlements",
        "-",
        "--xml",
        bundle,
    )
    profile = signing_tool(
        bundle,
        "decoding the provisioning profile",
        "/usr/bin/security",
        "cms",
        "-D",
        "-i",
        bundle / "embedded.mobileprovision",
    )
    prefix = scratch / f"{bundle.stem}-cert"
    signing_tool(
        bundle,
        "extracting the signing certificate",
        CODESIGN,
        "--display",
        f"--extract-certificates={prefix}",
        bundle,
    )
    check_profile(
        bundle,
        identifier,
        plistlib.loads(signed),
        plistlib.loads(profile),
        Path(f"{prefix}0").read_bytes(),
    )


def verify(ipa, build, marketing):
    with tempfile.TemporaryDirectory() as temporary:
        scratch = Path(temporary)
        extract_payload(ipa, scratch)
        payload = scratch / "Payload"
        app = payload / "MusterIOS.app"
        widget = app / "PlugIns/MusterWidgets.appex"
        if list(payload.rglob("*.app")) != [app] or list(payload.rglob("*.appex")) != [widget]:
            raise ValueError("Expected only MusterIOS.app and its embedded MusterWidgets.appex")
        for bundle, identifier in ((app, BUNDLE_ID), (widget, BUNDLE_ID + ".widgets")):
            if check_bundle(bundle, identifier) != (marketing, build):
                raise ValueError(
                    f"{bundle.name} marketing version or build differs from the requested export"
                )
            check_signature(bundle, identifier, scratch)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ipa", type=Path)
    parser.add_argument("build")
    parser.add_argument("marketing")
    args = parser.parse_args()
    try:
        verify(args.ipa, args.build, args.marketing)
    except (OSError, ValueError, zipfile.BadZipFile, plistlib.InvalidFileException) as error:
        parser.error(str(error))
    print(
        f"Verified signed Muster {args.marketing} ({args.build}) for iPhone and iPad, including the widget and App Group."
    )
