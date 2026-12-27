import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

final class PairingSessionTests: XCTestCase {

    private func signList(
        body: TrustListBody,
        ownerKey: P256SigningKey,
        countersigners: [(String, P256SigningKey)] = []
    ) throws -> SignedTrustList {
        let bodyBytes = try body.toCanonicalValue().canonicalBytes()
        let ownerSig = try ownerKey.sign(MusterMessagePrefix.trustList + bodyBytes)
        let counters = try countersigners.map { deviceId, key in
            try TrustListCountersignature(
                deviceId: deviceId,
                signature: try key.sign(MusterMessagePrefix.countersignature + bodyBytes)
            )
        }
        return try SignedTrustList(body: body, ownerSignature: ownerSig, countersignatures: counters)
    }

    func testDeviceKeyBundleAndFingerprintFormatting() throws {
        let bundle = DeviceKeyBundle.generate()
        let device = try bundle.makeTrustListDevice(name: "Fixture Phone")
        XCTAssertTrue(device.deviceId.hasPrefix("d-"))
        XCTAssertEqual(device.deviceId.count, 26)
        XCTAssertEqual(device.approvalKey, try bundle.approvalPublicKey)

        let formatted = try DeviceKeyBundle.formatFingerprintForComparison(device.approvalKey.fingerprintHex)
        let lines = formatted.split(separator: "\n")
        XCTAssertEqual(lines.count, 2)
        let stripped = formatted.replacingOccurrences(of: " ", with: "").replacingOccurrences(of: "\n", with: "")
        XCTAssertEqual(stripped, device.approvalKey.fingerprintHex.uppercased())
        XCTAssertEqual(stripped.count, 64)

        XCTAssertThrowsError(try DeviceKeyBundle.formatFingerprintForComparison("abcd")) { error in
            XCTAssertEqual(error as? PairingError, .badFingerprint)
        }
    }

    func testPairingCodeRoundTripAndSecurityChecks() throws {
        let ownerPub = try TestKeys.signingKey(label: TestKeys.Labels.owner).publicKey
        let code = try PairingCode(
            hubURL: URL(string: "https://hub.example.test")!,
            ownerKey: ownerPub,
            ownerKeyFingerprint: ownerPub.fingerprintHex,
            pairingToken: String(repeating: "t", count: 40)
        )
        let encoded = try code.encodedBytes()
        let parsed = try PairingCode.parse(encoded)
        XCTAssertEqual(parsed, code)

        // Plain HTTP non-loopback is refused.
        XCTAssertThrowsError(
            try PairingCode(
                hubURL: URL(string: "http://hub.example.test")!,
                ownerKey: ownerPub,
                ownerKeyFingerprint: ownerPub.fingerprintHex,
                pairingToken: String(repeating: "t", count: 40)
            )
        ) { error in
            XCTAssertEqual(error as? PairingError, .insecureHubURL)
        }

        // Mismatched fingerprint is refused.
        XCTAssertThrowsError(
            try PairingCode(
                hubURL: URL(string: "https://hub.example.test")!,
                ownerKey: ownerPub,
                ownerKeyFingerprint: String(repeating: "0", count: 64),
                pairingToken: String(repeating: "t", count: 40)
            )
        ) { error in
            XCTAssertEqual(error as? PairingError, .ownerFingerprintMismatch)
        }
    }

    func testTrustChainSyncAdvancesRefusesReopenAndChecksHeartbeat() throws {
        let ownerKey = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let ownerPub = try ownerKey.publicKey
        let serverPub = try TestKeys.signingKey(label: "server publisher")
        let bundleA = DeviceKeyBundle.generate()
        let bundleB = DeviceKeyBundle.generate()
        let deviceA = try bundleA.makeTrustListDevice(name: "Fixture Phone A")
        let deviceB = try bundleB.makeTrustListDevice(name: "Fixture Tablet B")

        let pin = OwnerPin(ownerKey: ownerPub)
        let history = try OwnerHistory(lines: [
            try OwnerHistoryLine(fromVersion: 1, ownerKey: ownerPub, toSHA256: nil, toVersion: nil)
        ])
        let context = try OwnerTrustContext(pin: pin, history: history)

        let services = try TrustListServices(keys: [
            .macPublisher: nil,
            .macExecutor: nil,
            .macAgreement: nil,
            .serverPublisher: try serverPub.publicKey,
            .serverExecutor: nil,
            .serverExecutorAgreement: nil,
            .serverHelper: nil,
        ])

        let v1Body = try TrustListBody(
            version: 1,
            previousSHA256: nil,
            issuedAt: SpecTime(text: "2026-12-19T04:00:00Z")!,
            ownerKey: ownerPub,
            closed: false,
            devices: [deviceA],
            services: services,
            reopenTag: nil
        )
        let v1 = try signList(body: v1Body, ownerKey: ownerKey)

        let v2Body = try TrustListBody(
            version: 2,
            previousSHA256: v1.bodyHashHex,
            issuedAt: SpecTime(text: "2026-12-19T04:05:00Z")!,
            ownerKey: ownerPub,
            closed: false,
            devices: [deviceA, deviceB],
            services: services,
            reopenTag: nil
        )
        let v2 = try signList(body: v2Body, ownerKey: ownerKey, countersigners: [(deviceA.deviceId, bundleA.approvalKey)])

        var sync = TrustChainSync(context: context, held: nil)
        let firstDoc = try ChainRequestDocument(chain: [v1, v2])
        let firstOutcome = try sync.applyChainBytes(try firstDoc.encodedBytes())
        XCTAssertEqual(firstOutcome, .advanced(previousVersion: nil, newVersion: 2, appliedCount: 2))
        XCTAssertEqual(sync.held, v2)

        // Re-applying the same chain is a no-op `.upToDate`.
        let repeatOutcome = try sync.applyChain([v1, v2])
        XCTAssertEqual(repeatOutcome, .upToDate(version: 2))

        // Heartbeat matching v2 verifies cleanly.
        let hbBody = SignedAckBody(
            helperTrustListVersion: 2,
            closed: false,
            signedByCurrentKey: true,
            trustListSHA256: v2.entryHashHex,
            finalRefusals: [],
            at: SpecTime(text: "2026-12-19T04:06:00Z")!
        )
        let hbSig = try serverPub.sign(MusterMessagePrefix.signedAck + (try hbBody.toCanonicalValue().canonicalBytes()))
        let hb = try PublisherHeartbeat(body: hbBody, keyId: try serverPub.publicKey.keyIdHex, signature: hbSig)
        let assessment = try sync.assessHeartbeat(try hb.toCanonicalValue().canonicalBytes())
        XCTAssertEqual(assessment, .matchesHeld)

        // Rule B close (v3) succeeds; Rule C reopen (v4) is refused `.reopenUnavailable`
        // without mutating `held`.
        let v3Body = try TrustListBody(
            version: 3,
            previousSHA256: v2.bodyHashHex,
            issuedAt: SpecTime(text: "2026-12-19T04:10:00Z")!,
            ownerKey: ownerPub,
            closed: true,
            devices: [],
            services: services,
            reopenTag: nil
        )
        let v3 = try signList(body: v3Body, ownerKey: ownerKey)
        let closeOutcome = try sync.applyChain([v3])
        XCTAssertEqual(closeOutcome, .advanced(previousVersion: 2, newVersion: 3, appliedCount: 1))
        XCTAssertEqual(sync.held, v3)

        let v4Body = try TrustListBody(
            version: 4,
            previousSHA256: v3.bodyHashHex,
            issuedAt: SpecTime(text: "2026-12-19T04:15:00Z")!,
            ownerKey: ownerPub,
            closed: false,
            devices: [deviceA],
            services: services,
            reopenTag: String(repeating: "c", count: 64)
        )
        let v4 = try signList(body: v4Body, ownerKey: ownerKey)
        XCTAssertThrowsError(try sync.applyChain([v4])) { error in
            XCTAssertEqual(error as? TrustChainSyncError, .refused(reason: .reopenUnavailable, version: 4))
        }
        XCTAssertEqual(sync.held, v3)
    }
}
