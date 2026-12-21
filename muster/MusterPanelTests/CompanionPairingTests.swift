import Foundation
import MusterRemote
import XCTest

final class CompanionPairingTests: XCTestCase {
    private func candidate(_ device: TrustListDevice, id: String? = nil, name: String? = nil,
                           reading: String? = nil) -> CompanionCandidate {
        CompanionCandidate(deviceId: id ?? device.deviceId, name: name ?? device.name,
                           approvalKey: device.approvalKey.base64url, requestKey: device.requestKey.base64url,
                           readingKey: reading ?? device.readingKey.base64url,
                           notificationKey: device.notificationKey.base64url)
    }

    func testOwnerSignsOnlyOneReaderAndTwoPublishers() throws {
        let device = try DeviceKeyBundle.generate().makeTrustListDevice(name: "My iPad")
        let owner = P256SigningKey(), mac = P256SigningKey(), server = P256SigningKey()
        let body = try CompanionOwner.initialBody(device: candidate(device), owner: owner.publicKey,
            mac: mac.publicKey, server: server.publicKey, now: Date(timeIntervalSince1970: 1_800_000_000))
        XCTAssertEqual(body.version, 1)
        XCTAssertNil(body.previousSHA256)
        XCTAssertEqual(body.devices, [device])
        XCTAssertEqual(body.services.keys.values.compactMap { $0 }.count, 2)
        XCTAssertEqual(body.services.key(.macPublisher), try mac.publicKey)
        XCTAssertEqual(body.services.key(.serverPublisher), try server.publicKey)
        let entry = try SignedTrustList(body: body, ownerSignature: owner.sign(body.ownerSigningBytes()),
                                       countersignatures: [])
        let history = try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: owner.publicKey, toSHA256: nil, toVersion: nil)
        ])
        let context = try OwnerTrustContext(pin: OwnerPin(ownerKey: owner.publicKey), history: history)
        let parsed = try SignedTrustList.parse(entry.canonicalEntryBytes())
        XCTAssertEqual(TrustChainVerifier(context: context).verifyChain([parsed], held: nil), .accepted)
    }

    func testCandidateBindsAllKeysAndRejectsMismatchedIdentity() throws {
        let device = try DeviceKeyBundle.generate().makeTrustListDevice(name: "My iPhone")
        let second = try DeviceKeyBundle.generate().makeTrustListDevice(name: "Other iPhone")
        XCTAssertEqual(try candidate(device).validated(), device)
        XCTAssertThrowsError(try candidate(device, id: second.deviceId).validated())
        XCTAssertThrowsError(try candidate(device, name: "Phone\u{202e}name").validated())
        XCTAssertThrowsError(try candidate(device, reading: device.approvalKey.base64url).validated())
        XCTAssertNotEqual(candidate(device).fingerprint,
                          candidate(device, reading: second.readingKey.base64url).fingerprint)
    }

    func testRejectsCommandsAndUntrustedDestinationsBeforeNetworking() async throws {
        let origin = try XCTUnwrap(URL(string: "https://hub.invalid"))
        let relay = CompanionRelay(origin: origin, token: "fixture", serverPublisher: "fixture")
        for raw in ["https://other.invalid/v1/envelopes", "http://hub.invalid/v1/envelopes",
                    "https://hub.invalid:8443/v1/envelopes", "https://hub.invalid/v1/jobs",
                    "https://hub.invalid/v1/envelopes?target=other", "https://hub.invalid/v1/pairings/bad/reviewed"] {
            do {
                _ = try await relay.send(.init(method: "POST", url: XCTUnwrap(URL(string: raw)),
                                               headers: [:], body: nil))
                XCTFail("Unexpected access to \(raw)")
            } catch PairingFailure.configuration { continue }
        }
    }

    func testDedicatedPairingScope() throws {
        XCTAssertEqual(try FleetSecrets.declaredAccount(project: "ai-fleet-coordinator", folder: "/muster-pairing"),
                       "muster-afc-pairing-ro")
        XCTAssertThrowsError(try FleetSecrets().companionValue("MUSTER_HUB_ADMIN_TOKEN"))
    }
}
