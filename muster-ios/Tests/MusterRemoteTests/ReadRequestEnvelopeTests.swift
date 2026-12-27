import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

final class ReadRequestEnvelopeTests: XCTestCase {

    private let nonce = "0123456789abcdef0123456789abcdef"
    private let issuedText = "2026-12-19T12:00:00Z"
    private let expiresText = "2026-12-19T12:02:00Z"
    private var now: Date { ReportTimestamp(text: "2026-12-19T12:00:30Z")!.date }

    private func buildTrustList(
        ownerKey: P256SigningKey,
        macAgreementKey: P256Agreement?,
        devices: [TrustListDevice],
        version: Int64 = 1,
        closed: Bool = false
    ) throws -> SignedTrustList {
        let macAgrSPKI: P256PublicKeySPKI? = try macAgreementKey.map {
            try P256PublicKeySPKI(x963: Array($0.publicKey.x963Representation))
        }
        let services = try TrustListServices(keys: [
            .macPublisher: nil,
            .macExecutor: nil,
            .macAgreement: macAgrSPKI,
            .serverPublisher: nil,
            .serverExecutor: nil,
            .serverExecutorAgreement: nil,
            .serverHelper: nil,
        ])
        let body = try TrustListBody(
            version: version,
            previousSHA256: nil,
            issuedAt: SpecTime(text: "2026-12-19T11:00:00Z")!,
            ownerKey: try ownerKey.publicKey,
            closed: closed,
            devices: closed ? [] : devices,
            services: services,
            reopenTag: nil
        )
        let bodyBytes = try body.toCanonicalValue().canonicalBytes()
        let sig = try ownerKey.sign(MusterMessagePrefix.trustList + bodyBytes)
        return try SignedTrustList(body: body, ownerSignature: sig, countersignatures: [])
    }

    private func makePayload(
        verb: ReadRequestVerb = .refreshCheap,
        deviceId: String,
        issued: String? = nil,
        expires: String? = nil,
        version: Int64 = 1
    ) throws -> ReadRequestPayload {
        try ReadRequestPayload(
            verb: verb,
            deviceId: deviceId,
            nonce: nonce,
            issuedAt: ReportTimestamp(text: issued ?? issuedText)!,
            expiresAt: ReportTimestamp(text: expires ?? expiresText)!,
            trustListVersion: version
        )
    }

    func testRoundTripForEveryReadRequestVerb() throws {
        let ownerKey = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let macAgreement = P256Agreement()
        let macAgreementSPKI = try P256PublicKeySPKI(x963: Array(macAgreement.publicKey.x963Representation))
        let bundle = DeviceKeyBundle.generate()
        let device = try bundle.makeTrustListDevice(name: "Fixture Phone")
        let trustList = try buildTrustList(ownerKey: ownerKey, macAgreementKey: macAgreement, devices: [device])

        for verb in ReadRequestVerb.allCases {
            let payload = try makePayload(verb: verb, deviceId: device.deviceId)
            let sealed = try ReadRequestEnvelope.seal(
                payload: payload,
                deviceRequestSigningKey: bundle.requestKey,
                macAgreementPublicKey: macAgreementSPKI
            )
            let opened = try ReadRequestEnvelope.openAndVerify(
                sealed,
                macAgreementPrivateKey: macAgreement,
                trustList: trustList,
                now: now
            )
            XCTAssertEqual(opened, payload)
        }
    }

    func testRejectsApprovalKeySignature() throws {
        let ownerKey = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let macAgreement = P256Agreement()
        let macAgreementSPKI = try P256PublicKeySPKI(x963: Array(macAgreement.publicKey.x963Representation))
        let bundle = DeviceKeyBundle.generate()
        let device = try bundle.makeTrustListDevice(name: "Fixture Phone")
        let trustList = try buildTrustList(ownerKey: ownerKey, macAgreementKey: macAgreement, devices: [device])
        let payload = try makePayload(deviceId: device.deviceId)

        let sealedWithApprovalKey = try ReadRequestEnvelope.seal(
            payload: payload,
            deviceRequestSigningKey: bundle.approvalKey,
            macAgreementPublicKey: macAgreementSPKI
        )
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                sealedWithApprovalKey,
                macAgreementPrivateKey: macAgreement,
                trustList: trustList,
                now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .signatureInvalid)
        }
    }

    func testRejectsTamperedClosedUnknownUnpinnedAndKeyMismatch() throws {
        let ownerKey = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let macAgreement = P256Agreement()
        let otherMacAgreement = P256Agreement()
        let macAgreementSPKI = try P256PublicKeySPKI(x963: Array(macAgreement.publicKey.x963Representation))
        let bundle = DeviceKeyBundle.generate()
        let otherBundle = DeviceKeyBundle.generate()
        let device = try bundle.makeTrustListDevice(name: "Fixture Phone")
        let otherDevice = try otherBundle.makeTrustListDevice(name: "Other Phone")
        let trustList = try buildTrustList(ownerKey: ownerKey, macAgreementKey: macAgreement, devices: [device])
        let closedTrustList = try buildTrustList(
            ownerKey: ownerKey, macAgreementKey: macAgreement, devices: [], closed: true
        )
        let unpinnedTrustList = try buildTrustList(ownerKey: ownerKey, macAgreementKey: nil, devices: [device])
        let wrongDeviceList = try buildTrustList(
            ownerKey: ownerKey, macAgreementKey: macAgreement, devices: [otherDevice]
        )
        let payload = try makePayload(deviceId: device.deviceId)
        let sealed = try ReadRequestEnvelope.seal(
            payload: payload,
            deviceRequestSigningKey: bundle.requestKey,
            macAgreementPublicKey: macAgreementSPKI
        )

        // Closed trust list.
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                sealed, macAgreementPrivateKey: macAgreement, trustList: closedTrustList, now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .trustListClosed)
        }

        // Unpinned macAgreement key.
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                sealed, macAgreementPrivateKey: macAgreement, trustList: unpinnedTrustList, now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .macAgreementKeyNotPinned)
        }

        // Wrong macAgreement private key.
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                sealed, macAgreementPrivateKey: otherMacAgreement, trustList: trustList, now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .macAgreementKeyNotPinned)
        }

        // Device not on trust list.
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                sealed, macAgreementPrivateKey: macAgreement, trustList: wrongDeviceList, now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .deviceNotAuthorized)
        }

        // Tampered ciphertext fails decryption.
        var json = String(decoding: sealed, as: UTF8.self)
        json = json.replacingOccurrences(of: "\"contract\":\"muster-read-request/1\"", with: "\"contract\":\"muster-read-request/1\",\"extra\":1")
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                Array(json.utf8), macAgreementPrivateKey: macAgreement, trustList: trustList, now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .badFormat)
        }

        // Flipped bit inside ciphertext.
        var parsed = try CanonicalParser.parse(sealed).objectWithExactKeys(["contract", "ct", "deviceId", "enc"])
        if let idx = parsed.firstIndex(where: { $0.key == "ct" }),
           case .string(let ctText) = parsed[idx].value {
            var ctBytes = try Base64URL.decode(ctText)
            ctBytes[0] ^= 0x01
            parsed[idx] = CanonicalMember(key: "ct", value: .string(Base64URL.encode(ctBytes)))
        }
        let tampered = try CanonicalValue.object(parsed).canonicalBytes()
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                tampered, macAgreementPrivateKey: macAgreement, trustList: trustList, now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .decryptionFailed)
        }

        // Outer/inner deviceId mismatch (sealed with inner=device.deviceId, outer replaced with otherDevice.deviceId).
        let bothList = try buildTrustList(
            ownerKey: ownerKey, macAgreementKey: macAgreement, devices: [device, otherDevice]
        )
        let swapped = try CanonicalValue.object(
            try CanonicalParser.parse(sealed).objectWithExactKeys(["contract", "ct", "deviceId", "enc"]).map { member in
                member.key == "deviceId" ? CanonicalMember(key: "deviceId", value: .string(otherDevice.deviceId)) : member
            }
        ).canonicalBytes()
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                swapped, macAgreementPrivateKey: macAgreement, trustList: bothList, now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .decryptionFailed)
        }
    }

    func testRejectsLifetimeExpiryFutureVersionAndOversizedEnvelope() throws {
        let ownerKey = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let macAgreement = P256Agreement()
        let macAgreementSPKI = try P256PublicKeySPKI(x963: Array(macAgreement.publicKey.x963Representation))
        let bundle = DeviceKeyBundle.generate()
        let device = try bundle.makeTrustListDevice(name: "Fixture Phone")
        let trustList = try buildTrustList(
            ownerKey: ownerKey, macAgreementKey: macAgreement, devices: [device], version: 3
        )

        // Lifetime > 120s rejected at construction.
        XCTAssertThrowsError(
            try makePayload(deviceId: device.deviceId, issued: "2026-12-19T12:00:00Z", expires: "2026-12-19T12:02:01Z")
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .badTimestamp)
        }

        // Expired request rejected.
        let payload = try makePayload(deviceId: device.deviceId, version: 2)
        let sealed = try ReadRequestEnvelope.seal(
            payload: payload,
            deviceRequestSigningKey: bundle.requestKey,
            macAgreementPublicKey: macAgreementSPKI
        )
        let afterExpiry = ReportTimestamp(text: "2026-12-19T12:02:01Z")!.date
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                sealed, macAgreementPrivateKey: macAgreement, trustList: trustList, now: afterExpiry
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .expired)
        }

        // Future issuedAt beyond 30s skew rejected.
        let beforeSkew = ReportTimestamp(text: "2026-12-19T11:59:29Z")!.date
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                sealed, macAgreementPrivateKey: macAgreement, trustList: trustList, now: beforeSkew
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .issuedInFuture)
        }

        // Out-of-range trust list version rejected.
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                sealed,
                macAgreementPrivateKey: macAgreement,
                trustList: trustList,
                minimumTrustListVersion: 3,
                now: now
            )
        ) { error in
            XCTAssertEqual(
                error as? ReadRequestEnvelopeError,
                .trustListVersionOutOfRange(received: 2, minimum: 3, applied: 3)
            )
        }

        // Oversized envelope rejected before parsing.
        let oversized = [UInt8](repeating: 0x20, count: ReadRequestEnvelopeLimits.maxEnvelopeBytes + 1)
        XCTAssertThrowsError(
            try ReadRequestEnvelope.openAndVerify(
                oversized, macAgreementPrivateKey: macAgreement, trustList: trustList, now: now
            )
        ) { error in
            XCTAssertEqual(error as? ReadRequestEnvelopeError, .envelopeTooLarge)
        }
    }
}
