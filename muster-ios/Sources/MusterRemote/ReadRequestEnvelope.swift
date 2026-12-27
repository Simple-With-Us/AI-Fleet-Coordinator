import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - Signed & HPKE-sealed Mac read-request envelopes (design section 2, Read Requests)

/// Explicit owner-initiated read verbs the phone may send to the Mac bridge.
public enum ReadRequestVerb: String, CaseIterable, Equatable, Hashable, Sendable {
    case refreshCheap = "refresh-cheap"
    case refreshSeats = "refresh-seats"
    case refreshFleetView = "refresh-fleet-view"
    case refreshControls = "refresh-controls"
    case refreshRecall = "refresh-recall"
    case refreshServer = "refresh-server"
}

public enum ReadRequestEnvelopeLimits {
    /// Maximum raw JSON envelope bytes accepted before parsing.
    public static let maxEnvelopeBytes = 16_384
    /// Maximum canonical signed inner plaintext bytes accepted after decryption.
    public static let maxPlaintextBytes = 4_096
    /// Maximum lifetime of a read request per design § Read Requests (two minutes).
    public static let maxLifetimeSeconds: Int64 = 120
    /// Tolerated forward clock skew between device and Mac clocks.
    public static let maxClockSkewSeconds: Int64 = 30
}

public enum ReadRequestEnvelopeError: Error, Equatable, Sendable {
    case envelopeTooLarge
    case plaintextTooLarge
    case badFormat
    case badContract
    case badDeviceId
    case badVerb
    case badNonce
    case badTimestamp
    case badTrustListVersion
    case trustListClosed
    case deviceNotAuthorized
    case macAgreementKeyNotPinned
    case deviceIdMismatch
    case trustListVersionOutOfRange(received: Int64, minimum: Int64, applied: Int64)
    case badCiphertext
    case badKeyId
    case badSignatureForm
    case signatureInvalid
    case expired
    case issuedInFuture
    case sealingFailed
    case decryptionFailed
}

/// Authenticated payload inside a `muster-read-request/1` envelope.
public struct ReadRequestPayload: Equatable, Sendable {
    public static let contract = "muster-read-request/1"
    public static let signingPrefix = Array("muster-read-request/1\n".utf8)

    public let verb: ReadRequestVerb
    public let deviceId: String
    public let nonce: String
    public let issuedAt: ReportTimestamp
    public let expiresAt: ReportTimestamp
    public let trustListVersion: Int64

    public init(
        verb: ReadRequestVerb,
        deviceId: String,
        nonce: String,
        issuedAt: ReportTimestamp,
        expiresAt: ReportTimestamp,
        trustListVersion: Int64
    ) throws {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw ReadRequestEnvelopeError.badDeviceId
        }
        guard ApprovalField.isLowercaseHex(nonce, length: 32) else {
            throw ReadRequestEnvelopeError.badNonce
        }
        let lifetime = expiresAt.epochMicroseconds - issuedAt.epochMicroseconds
        guard lifetime > 0, lifetime <= ReadRequestEnvelopeLimits.maxLifetimeSeconds * 1_000_000 else {
            throw ReadRequestEnvelopeError.badTimestamp
        }
        guard trustListVersion >= 1, trustListVersion <= canonicalMaximumInteger else {
            throw ReadRequestEnvelopeError.badTrustListVersion
        }
        self.verb = verb
        self.deviceId = deviceId
        self.nonce = nonce
        self.issuedAt = issuedAt
        self.expiresAt = expiresAt
        self.trustListVersion = trustListVersion
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "contract", value: .string(Self.contract)),
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "expiresAt", value: .string(expiresAt.text)),
            .init(key: "issuedAt", value: .string(issuedAt.text)),
            .init(key: "nonce", value: .string(nonce)),
            .init(key: "trustListVersion", value: .int(trustListVersion)),
            .init(key: "verb", value: .string(verb.rawValue)),
        ])
    }

    public func signingInput() throws -> [UInt8] {
        Self.signingPrefix + (try toCanonicalValue().canonicalBytes())
    }

    public static func parse(_ value: CanonicalValue) throws -> ReadRequestPayload {
        let members: [CanonicalMember]
        do {
            members = try value.objectWithExactKeys([
                "contract", "deviceId", "expiresAt", "issuedAt", "nonce", "trustListVersion", "verb",
            ])
        } catch {
            throw ReadRequestEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(),
              wireContract == contract else {
            throw ReadRequestEnvelopeError.badContract
        }
        guard let verbText = try? map["verb"]!.requireString(),
              let verb = ReadRequestVerb(rawValue: verbText) else {
            throw ReadRequestEnvelopeError.badVerb
        }
        guard let deviceId = try? map["deviceId"]!.requireString() else {
            throw ReadRequestEnvelopeError.badDeviceId
        }
        guard let nonce = try? map["nonce"]!.requireString() else {
            throw ReadRequestEnvelopeError.badNonce
        }
        guard let issuedText = try? map["issuedAt"]!.requireString(),
              let issuedAt = ReportTimestamp(text: issuedText),
              let expiresText = try? map["expiresAt"]!.requireString(),
              let expiresAt = ReportTimestamp(text: expiresText) else {
            throw ReadRequestEnvelopeError.badTimestamp
        }
        guard let trustListVersion = try? map["trustListVersion"]!.requireInt() else {
            throw ReadRequestEnvelopeError.badTrustListVersion
        }
        return try ReadRequestPayload(
            verb: verb,
            deviceId: deviceId,
            nonce: nonce,
            issuedAt: issuedAt,
            expiresAt: expiresAt,
            trustListVersion: trustListVersion
        )
    }
}

/// Signed inner document carried inside a `muster-read-request/1` HPKE envelope.
public struct SignedReadRequest: Equatable, Sendable {
    public let body: ReadRequestPayload
    public let keyId: String
    public let signature: String

    public init(body: ReadRequestPayload, keyId: String, signature: String) {
        self.body = body
        self.keyId = keyId
        self.signature = signature
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "body", value: body.toCanonicalValue()),
            .init(key: "keyId", value: .string(keyId)),
            .init(key: "signature", value: .string(signature)),
        ])
    }

    public static func parse(_ value: CanonicalValue) throws -> SignedReadRequest {
        let members: [CanonicalMember]
        do {
            members = try value.objectWithExactKeys(["body", "keyId", "signature"])
        } catch {
            throw ReadRequestEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        let body = try ReadRequestPayload.parse(map["body"]!)
        guard let keyId = try? map["keyId"]!.requireString(),
              ApprovalField.isLowercaseHex(keyId, length: 16) else {
            throw ReadRequestEnvelopeError.badKeyId
        }
        guard let signature = try? map["signature"]!.requireString(),
              (try? ECDSASignature.parse(base64url: signature)) != nil else {
            throw ReadRequestEnvelopeError.badSignatureForm
        }
        return SignedReadRequest(body: body, keyId: keyId, signature: signature)
    }
}

/// Wire format for device-signed, HPKE-sealed `muster-read-request/1` envelopes sent to the Mac.
public enum ReadRequestEnvelope {
    public static let contract = "muster-read-request/1"
    public static let hpkeInfo = Array("muster-read-request/1".utf8)

    public static func aad(deviceId: String) -> [UInt8] {
        Array("\(contract)\n\(deviceId)".utf8)
    }

    /// Signs `payload` with the device's `requestKey` and HPKE-seals it to the Mac's agreement key.
    public static func seal(
        payload: ReadRequestPayload,
        deviceRequestSigningKey: P256SigningKey,
        macAgreementPublicKey: P256PublicKeySPKI,
        ephemeralPrivateKey: P256Agreement? = nil
    ) throws -> [UInt8] {
        let requestPublicKey: P256PublicKeySPKI
        let signature: String
        do {
            requestPublicKey = try deviceRequestSigningKey.publicKey
            signature = try deviceRequestSigningKey.sign(try payload.signingInput())
        } catch {
            throw ReadRequestEnvelopeError.sealingFailed
        }
        let inner = SignedReadRequest(
            body: payload,
            keyId: requestPublicKey.keyIdHex,
            signature: signature
        )
        let plaintext: [UInt8]
        do {
            plaintext = try inner.toCanonicalValue().canonicalBytes()
        } catch {
            throw ReadRequestEnvelopeError.sealingFailed
        }
        guard plaintext.count <= ReadRequestEnvelopeLimits.maxPlaintextBytes else {
            throw ReadRequestEnvelopeError.plaintextTooLarge
        }
        let sealed: HPKECiphertext
        do {
            sealed = try HPKE.seal(
                plaintext: plaintext,
                aad: aad(deviceId: payload.deviceId),
                info: hpkeInfo,
                recipientPublicKeyX963: macAgreementPublicKey.x963Bytes,
                ephemeralPrivateKey: ephemeralPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw ReadRequestEnvelopeError.sealingFailed
        }
        let envelope = CanonicalValue.object([
            .init(key: "contract", value: .string(contract)),
            .init(key: "ct", value: .string(Base64URL.encode(sealed.ciphertext))),
            .init(key: "deviceId", value: .string(payload.deviceId)),
            .init(key: "enc", value: .string(Base64URL.encode(sealed.encapsulatedKey))),
        ])
        let encoded: [UInt8]
        do {
            encoded = try envelope.canonicalBytes()
        } catch {
            throw ReadRequestEnvelopeError.sealingFailed
        }
        guard encoded.count <= ReadRequestEnvelopeLimits.maxEnvelopeBytes else {
            throw ReadRequestEnvelopeError.envelopeTooLarge
        }
        return encoded
    }

    /// Opens and verifies a `muster-read-request/1` envelope against the applied trust list.
    ///
    /// Verification always uses `device.requestKey` (never `device.approvalKey`), enforces
    /// the pinned `macAgreement` key, checks trust-list closure and version bounds, and validates
    /// the request's `issuedAt`/`expiresAt` window at `now`.
    public static func openAndVerify(
        _ envelopeBytes: [UInt8],
        macAgreementPrivateKey: P256Agreement,
        trustList: SignedTrustList,
        minimumTrustListVersion: Int64 = 1,
        now: Date
    ) throws -> ReadRequestPayload {
        guard envelopeBytes.count <= ReadRequestEnvelopeLimits.maxEnvelopeBytes else {
            throw ReadRequestEnvelopeError.envelopeTooLarge
        }
        guard !trustList.body.closed else {
            throw ReadRequestEnvelopeError.trustListClosed
        }
        guard let pinnedMacAgreement = trustList.body.services.key(.macAgreement) else {
            throw ReadRequestEnvelopeError.macAgreementKeyNotPinned
        }
        guard Array(macAgreementPrivateKey.publicKey.x963Representation) == pinnedMacAgreement.x963Bytes else {
            throw ReadRequestEnvelopeError.macAgreementKeyNotPinned
        }
        let root: CanonicalValue
        do {
            root = try CanonicalParser.parse(envelopeBytes)
        } catch {
            throw ReadRequestEnvelopeError.badFormat
        }
        let members: [CanonicalMember]
        do {
            members = try root.objectWithExactKeys(["contract", "ct", "deviceId", "enc"])
        } catch {
            throw ReadRequestEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(),
              wireContract == contract else {
            throw ReadRequestEnvelopeError.badContract
        }
        guard let outerDeviceId = try? map["deviceId"]!.requireString(),
              (try? TrustListDevice.validateDeviceId(outerDeviceId)) != nil else {
            throw ReadRequestEnvelopeError.badDeviceId
        }
        guard let device = trustList.body.devices.first(where: { $0.deviceId == outerDeviceId }) else {
            throw ReadRequestEnvelopeError.deviceNotAuthorized
        }
        guard let encText = try? map["enc"]!.requireString(),
              let ctText = try? map["ct"]!.requireString(),
              let enc = try? Base64URL.decode(encText),
              let ct = try? Base64URL.decode(ctText),
              enc.count == HPKEConstants.encapsulatedKeyLength,
              enc[0] == 0x04,
              ct.count >= 16 else {
            throw ReadRequestEnvelopeError.badCiphertext
        }
        let plaintext: [UInt8]
        do {
            plaintext = try HPKE.open(
                HPKECiphertext(encapsulatedKey: enc, ciphertext: ct),
                aad: aad(deviceId: outerDeviceId),
                info: hpkeInfo,
                recipientPrivateKey: macAgreementPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw ReadRequestEnvelopeError.decryptionFailed
        }
        guard plaintext.count <= ReadRequestEnvelopeLimits.maxPlaintextBytes else {
            throw ReadRequestEnvelopeError.plaintextTooLarge
        }
        let innerValue: CanonicalValue
        do {
            innerValue = try CanonicalParser.parse(plaintext)
        } catch {
            throw ReadRequestEnvelopeError.badFormat
        }
        let signed = try SignedReadRequest.parse(innerValue)
        let payload = signed.body
        guard payload.deviceId == outerDeviceId else {
            throw ReadRequestEnvelopeError.deviceIdMismatch
        }
        guard signed.keyId == device.requestKey.keyIdHex else {
            throw ReadRequestEnvelopeError.signatureInvalid
        }
        let signingBytes: [UInt8]
        do {
            signingBytes = try payload.signingInput()
        } catch {
            throw ReadRequestEnvelopeError.badFormat
        }
        guard P256Verifier.verify(
            signatureBase64url: signed.signature,
            key: device.requestKey,
            over: signingBytes
        ) else {
            throw ReadRequestEnvelopeError.signatureInvalid
        }
        guard payload.trustListVersion >= minimumTrustListVersion,
              payload.trustListVersion <= trustList.body.version else {
            throw ReadRequestEnvelopeError.trustListVersionOutOfRange(
                received: payload.trustListVersion,
                minimum: minimumTrustListVersion,
                applied: trustList.body.version
            )
        }
        let nowMicroseconds = Int64((now.timeIntervalSince1970 * 1_000_000.0).rounded(.down))
        let skewMicroseconds = ReadRequestEnvelopeLimits.maxClockSkewSeconds * 1_000_000
        if nowMicroseconds < payload.issuedAt.epochMicroseconds - skewMicroseconds {
            throw ReadRequestEnvelopeError.issuedInFuture
        }
        if nowMicroseconds > payload.expiresAt.epochMicroseconds {
            throw ReadRequestEnvelopeError.expired
        }
        return payload
    }
}
