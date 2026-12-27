import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - Reading envelopes, publisher heartbeats, and replay admission (design section 2)

/// Which host produced a reading envelope.
public enum ReadingHost: String, Codable, Equatable, Hashable, Sendable {
    case server
    case mac

    /// The pinned service key slot in `SignedTrustList.body.services` authorized to
    /// sign readings for this host.
    public var publisherServiceName: TrustListServices.ServiceName {
        switch self {
        case .server: return .serverPublisher
        case .mac: return .macPublisher
        }
    }
}

/// A validated ISO-8601 producer timestamp matching `muster_pub.py`'s `REPORT_TIME_RE`:
/// `YYYY-MM-DDTHH:MM:SS(.ffffff)?(Z|[+-]HH:?MM)` with real calendar bounds.
/// Preserves the exact wire text so downstream readers (such as `MusterKit`) never lose
/// microsecond precision through formatter rounding.
public struct ReportTimestamp: Equatable, Comparable, Hashable, Sendable {

    public let text: String
    /// Exact UTC microseconds since 1970-01-01T00:00:00Z.
    public let epochMicroseconds: Int64

    public init?(text: String) {
        let bytes = Array(text.utf8)
        // Minimum form: "YYYY-MM-DDTHH:MM:SSZ" (20 bytes).
        // Maximum form: "YYYY-MM-DDTHH:MM:SS.ffffff+HH:MM" (32 bytes).
        guard bytes.count >= 20, bytes.count <= 32 else { return nil }
        for index in [0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18] {
            guard bytes[index] >= UInt8(ascii: "0"), bytes[index] <= UInt8(ascii: "9") else {
                return nil
            }
        }
        guard bytes[4] == UInt8(ascii: "-"),
              bytes[7] == UInt8(ascii: "-"),
              bytes[10] == UInt8(ascii: "T"),
              bytes[13] == UInt8(ascii: ":"),
              bytes[16] == UInt8(ascii: ":") else {
            return nil
        }

        func digits(_ range: Range<Int>) -> Int64 {
            var value: Int64 = 0
            for index in range {
                value = value * 10 + Int64(bytes[index] - UInt8(ascii: "0"))
            }
            return value
        }

        let year = digits(0..<4)
        let month = digits(5..<7)
        let day = digits(8..<10)
        let hour = digits(11..<13)
        let minute = digits(14..<16)
        let second = digits(17..<19)
        guard year >= 1,
              month >= 1, month <= 12,
              day >= 1, day <= SpecTime.daysInMonth(year: year, month: month),
              hour <= 23, minute <= 59, second <= 59 else {
            return nil
        }

        var cursor = 19
        var microseconds: Int64 = 0
        if cursor < bytes.count, bytes[cursor] == UInt8(ascii: ".") {
            cursor += 1
            let fracStart = cursor
            while cursor < bytes.count,
                  bytes[cursor] >= UInt8(ascii: "0"),
                  bytes[cursor] <= UInt8(ascii: "9") {
                cursor += 1
            }
            let fracCount = cursor - fracStart
            guard fracCount >= 1, fracCount <= 6 else { return nil }
            var value = digits(fracStart..<cursor)
            for _ in fracCount..<6 { value *= 10 }
            microseconds = value
        }

        guard cursor < bytes.count else { return nil }
        let offsetSeconds: Int64
        switch bytes[cursor] {
        case UInt8(ascii: "Z"):
            guard cursor + 1 == bytes.count else { return nil }
            offsetSeconds = 0
        case UInt8(ascii: "+"), UInt8(ascii: "-"):
            let sign: Int64 = bytes[cursor] == UInt8(ascii: "+") ? 1 : -1
            cursor += 1
            let remaining = bytes.count - cursor
            let offsetHour: Int64
            let offsetMinute: Int64
            if remaining == 5, bytes[cursor + 2] == UInt8(ascii: ":") {
                for index in [cursor, cursor + 1, cursor + 3, cursor + 4] {
                    guard bytes[index] >= UInt8(ascii: "0"), bytes[index] <= UInt8(ascii: "9") else {
                        return nil
                    }
                }
                offsetHour = digits(cursor..<(cursor + 2))
                offsetMinute = digits((cursor + 3)..<(cursor + 5))
            } else if remaining == 4 {
                for index in cursor..<(cursor + 4) {
                    guard bytes[index] >= UInt8(ascii: "0"), bytes[index] <= UInt8(ascii: "9") else {
                        return nil
                    }
                }
                offsetHour = digits(cursor..<(cursor + 2))
                offsetMinute = digits((cursor + 2)..<(cursor + 4))
            } else {
                return nil
            }
            guard offsetHour <= 23, offsetMinute <= 59 else { return nil }
            offsetSeconds = sign * (offsetHour * 3_600 + offsetMinute * 60)
        default:
            return nil
        }

        let localSeconds =
            SpecTime.daysFromCivil(year: year, month: month, day: day) * 86_400
            + hour * 3_600 + minute * 60 + second
        let utcSeconds = localSeconds - offsetSeconds
        self.text = text
        self.epochMicroseconds = utcSeconds * 1_000_000 + microseconds
    }

    public var date: Date {
        Date(timeIntervalSince1970: Double(epochMicroseconds) / 1_000_000.0)
    }

    public static func < (lhs: ReportTimestamp, rhs: ReportTimestamp) -> Bool {
        lhs.epochMicroseconds < rhs.epochMicroseconds
    }
}

public enum ReadingEnvelopeError: Error, Equatable, Sendable {
    case envelopeTooLarge
    case badFormat
    case badContract
    case badHost
    case badSource
    case badSchema
    case badTimestamp
    case badTrustListVersion
    case badRecipients
    case badCiphertext
    case badKeyId
    case badSignatureForm
    case signatureInvalid
    case recipientNotIncluded
    case decryptionFailed
}

/// One recipient's HPKE blob inside a `muster-reading/1` envelope.
public struct ReadingRecipientBlob: Equatable, Sendable {
    public let encBase64URL: String
    public let ctBase64URL: String
    public let encapsulatedKey: [UInt8]
    public let ciphertext: [UInt8]

    public init(encBase64URL: String, ctBase64URL: String) throws {
        guard !encBase64URL.isEmpty, !ctBase64URL.isEmpty else {
            throw ReadingEnvelopeError.badCiphertext
        }
        guard let enc = try? Base64URL.decode(encBase64URL),
              let ct = try? Base64URL.decode(ctBase64URL),
              enc.count == HPKEConstants.encapsulatedKeyLength,
              enc[0] == 0x04,
              ct.count >= 16 else {
            throw ReadingEnvelopeError.badCiphertext
        }
        self.encBase64URL = encBase64URL
        self.ctBase64URL = ctBase64URL
        self.encapsulatedKey = enc
        self.ciphertext = ct
    }

    public init(hpke: HPKECiphertext) throws {
        try self.init(
            encBase64URL: Base64URL.encode(hpke.encapsulatedKey),
            ctBase64URL: Base64URL.encode(hpke.ciphertext)
        )
    }

    func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "ct", value: .string(ctBase64URL)),
            .init(key: "enc", value: .string(encBase64URL)),
        ])
    }

    static func parse(_ value: CanonicalValue) throws -> ReadingRecipientBlob {
        let members: [CanonicalMember]
        do {
            members = try value.objectWithExactKeys(["enc", "ct"])
        } catch {
            throw ReadingEnvelopeError.badCiphertext
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let enc = try? map["enc"]!.requireString(),
              let ct = try? map["ct"]!.requireString() else {
            throw ReadingEnvelopeError.badCiphertext
        }
        return try ReadingRecipientBlob(encBase64URL: enc, ctBase64URL: ct)
    }
}

/// A signed, HPKE-sealed `muster-reading/1` envelope produced by `muster_pub.py` or a
/// Mac publisher. Every recipient's ciphertext is covered by the publisher's ECDSA
/// P-256 signature; HPKE AAD binds the envelope header with `ciphertext: null`.
public struct ReadingEnvelope: Equatable, Sendable {

    public static let contract = "muster-reading/1"
    public static let sealInfo = Array("muster-reading/1".utf8)
    public static let maximumBytes = CanonicalParser.maximumBytes
    public static let maximumRecipients = TrustListDevice.maximumDevices

    public let host: ReadingHost
    public let source: String
    public let schema: Int64
    public let collectedAt: ReportTimestamp
    public let publishedAt: ReportTimestamp
    public let trustListVersion: Int64
    public let recipients: [String]
    public let ciphertext: [ReadingRecipientBlob]
    public let keyId: String
    public let signature: String
    /// SHA-256 of the canonical envelope bytes, used for exact-envelope replay tracking.
    public let envelopeDigestHex: String

    public init(
        host: ReadingHost,
        source: String,
        schema: Int64,
        collectedAt: ReportTimestamp,
        publishedAt: ReportTimestamp,
        trustListVersion: Int64,
        recipients: [String],
        ciphertext: [ReadingRecipientBlob],
        keyId: String,
        signature: String
    ) throws {
        guard Self.isValidSource(source) else { throw ReadingEnvelopeError.badSource }
        guard schema >= 1 else { throw ReadingEnvelopeError.badSchema }
        guard publishedAt >= collectedAt else { throw ReadingEnvelopeError.badTimestamp }
        guard trustListVersion >= 1 else { throw ReadingEnvelopeError.badTrustListVersion }
        guard !recipients.isEmpty,
              recipients.count <= Self.maximumRecipients,
              Set(recipients).count == recipients.count else {
            throw ReadingEnvelopeError.badRecipients
        }
        for deviceId in recipients {
            guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
                throw ReadingEnvelopeError.badRecipients
            }
        }
        guard ciphertext.count == recipients.count else { throw ReadingEnvelopeError.badCiphertext }
        guard ApprovalField.isLowercaseHex(keyId, length: 16) else { throw ReadingEnvelopeError.badKeyId }
        guard ApprovalField.isSignatureForm(signature) else { throw ReadingEnvelopeError.badSignatureForm }

        self.host = host
        self.source = source
        self.schema = schema
        self.collectedAt = collectedAt
        self.publishedAt = publishedAt
        self.trustListVersion = trustListVersion
        self.recipients = recipients
        self.ciphertext = ciphertext
        self.keyId = keyId
        self.signature = signature

        let canonical = try Self.makeCanonicalValue(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            recipients: recipients,
            ciphertext: .array(ciphertext.map { $0.toCanonicalValue() }),
            keyId: keyId,
            signature: signature
        ).canonicalBytes()
        guard canonical.count <= Self.maximumBytes else { throw ReadingEnvelopeError.envelopeTooLarge }
        self.envelopeDigestHex = Hex.encode(Array(SHA256.hash(data: Data(canonical))))
    }

    static func isValidSource(_ source: String) -> Bool {
        let bytes = Array(source.utf8)
        guard !bytes.isEmpty, bytes.count <= 64 else { return false }
        return bytes.allSatisfy { byte in
            (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "z"))
                || (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                || byte == UInt8(ascii: "-") || byte == UInt8(ascii: "_")
        }
    }

    private static func makeCanonicalValue(
        host: ReadingHost,
        source: String,
        schema: Int64,
        collectedAt: ReportTimestamp,
        publishedAt: ReportTimestamp,
        trustListVersion: Int64,
        recipients: [String],
        ciphertext: CanonicalValue,
        keyId: String,
        signature: String?
    ) -> CanonicalValue {
        var members: [CanonicalMember] = [
            .init(key: "ciphertext", value: ciphertext),
            .init(key: "collectedAt", value: .string(collectedAt.text)),
            .init(key: "contract", value: .string(Self.contract)),
            .init(key: "host", value: .string(host.rawValue)),
            .init(key: "keyId", value: .string(keyId)),
            .init(key: "publishedAt", value: .string(publishedAt.text)),
            .init(key: "recipients", value: .array(recipients.map { .string($0) })),
            .init(key: "schema", value: .int(schema)),
            .init(key: "source", value: .string(source)),
            .init(key: "trustListVersion", value: .int(trustListVersion)),
        ]
        if let signature {
            members.append(.init(key: "signature", value: .string(signature)))
        }
        return .object(members)
    }

    public func toCanonicalValue() -> CanonicalValue {
        Self.makeCanonicalValue(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            recipients: recipients,
            ciphertext: .array(ciphertext.map { $0.toCanonicalValue() }),
            keyId: keyId,
            signature: signature
        )
    }

    public func encodedBytes() throws -> [UInt8] {
        try toCanonicalValue().canonicalBytes()
    }

    /// Bytes covered by the publisher signature: `muster-reading/1\n` + canonical envelope
    /// without `signature` (including every recipient's ciphertext).
    public func signedBytes() throws -> [UInt8] {
        let body = Self.makeCanonicalValue(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            recipients: recipients,
            ciphertext: .array(ciphertext.map { $0.toCanonicalValue() }),
            keyId: keyId,
            signature: nil
        )
        return MusterMessagePrefix.reading + (try body.canonicalBytes())
    }

    /// HPKE associated data: `muster-reading/1\n` + canonical header with `ciphertext: null`.
    public func aadBytes() throws -> [UInt8] {
        let header = Self.makeCanonicalValue(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            recipients: recipients,
            ciphertext: .null,
            keyId: keyId,
            signature: nil
        )
        return MusterMessagePrefix.reading + (try header.canonicalBytes())
    }

    /// Strictly parses a `muster-reading/1` envelope from canonical JSON bytes.
    public static func parse(_ bytes: [UInt8]) throws -> ReadingEnvelope {
        guard bytes.count <= maximumBytes else { throw ReadingEnvelopeError.envelopeTooLarge }
        let value: CanonicalValue
        do {
            value = try CanonicalParser.parse(bytes)
        } catch {
            throw ReadingEnvelopeError.badFormat
        }
        return try parse(value)
    }

    public static func parse(_ value: CanonicalValue) throws -> ReadingEnvelope {
        let members: [CanonicalMember]
        do {
            members = try value.objectWithExactKeys([
                "ciphertext", "collectedAt", "contract", "host", "keyId",
                "publishedAt", "recipients", "schema", "signature", "source",
                "trustListVersion",
            ])
        } catch {
            throw ReadingEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let contract = try? map["contract"]!.requireString(), contract == Self.contract else {
            throw ReadingEnvelopeError.badContract
        }
        guard let hostText = try? map["host"]!.requireString(), let host = ReadingHost(rawValue: hostText) else {
            throw ReadingEnvelopeError.badHost
        }
        guard let source = try? map["source"]!.requireString() else {
            throw ReadingEnvelopeError.badSource
        }
        guard let schema = try? map["schema"]!.requireInt() else {
            throw ReadingEnvelopeError.badSchema
        }
        guard let collectedText = try? map["collectedAt"]!.requireString(),
              let collectedAt = ReportTimestamp(text: collectedText),
              let publishedText = try? map["publishedAt"]!.requireString(),
              let publishedAt = ReportTimestamp(text: publishedText) else {
            throw ReadingEnvelopeError.badTimestamp
        }
        guard let trustListVersion = try? map["trustListVersion"]!.requireInt() else {
            throw ReadingEnvelopeError.badTrustListVersion
        }
        guard let recipientValues = try? map["recipients"]!.requireArray() else {
            throw ReadingEnvelopeError.badRecipients
        }
        var recipients = [String]()
        recipients.reserveCapacity(recipientValues.count)
        for item in recipientValues {
            guard let id = try? item.requireString() else { throw ReadingEnvelopeError.badRecipients }
            recipients.append(id)
        }
        guard let blobValues = try? map["ciphertext"]!.requireArray() else {
            throw ReadingEnvelopeError.badCiphertext
        }
        let blobs = try blobValues.map { try ReadingRecipientBlob.parse($0) }
        guard let keyId = try? map["keyId"]!.requireString() else {
            throw ReadingEnvelopeError.badKeyId
        }
        guard let signature = try? map["signature"]!.requireString() else {
            throw ReadingEnvelopeError.badSignatureForm
        }
        return try ReadingEnvelope(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            recipients: recipients,
            ciphertext: blobs,
            keyId: keyId,
            signature: signature
        )
    }

    /// Verifies `keyId` and the complete-envelope ECDSA P-256 signature against a pinned
    /// publisher public key.
    public func verify(with publisherKey: P256PublicKeySPKI) -> Bool {
        guard keyId == publisherKey.keyIdHex else { return false }
        guard let bytes = try? signedBytes() else { return false }
        return P256Verifier.verify(signatureBase64url: signature, key: publisherKey, over: bytes)
    }

    /// Verifies the complete envelope under `publisherKey`, then opens this device's HPKE
    /// ciphertext using `readingPrivateKey`.
    public func open(
        for deviceId: String,
        readingPrivateKey: P256.KeyAgreement.PrivateKey,
        publisherKey: P256PublicKeySPKI
    ) throws -> OpenedReading {
        guard verify(with: publisherKey) else { throw ReadingEnvelopeError.signatureInvalid }
        guard let index = recipients.firstIndex(of: deviceId) else {
            throw ReadingEnvelopeError.recipientNotIncluded
        }
        let blob = ciphertext[index]
        let aad = try aadBytes()
        let plaintext: [UInt8]
        do {
            plaintext = try HPKE.open(
                HPKECiphertext(encapsulatedKey: blob.encapsulatedKey, ciphertext: blob.ciphertext),
                aad: aad,
                info: Self.sealInfo,
                recipientPrivateKey: readingPrivateKey,
                aead: .aes256GCM
            )
        } catch {
            throw ReadingEnvelopeError.decryptionFailed
        }
        return OpenedReading(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            envelopeDigestHex: envelopeDigestHex,
            plaintext: plaintext
        )
    }

    /// Seals and signs a reading envelope to one or more recipient devices using the exact
    /// contract of `scripts/muster_agent/muster_pub.py`.
    public static func seal(
        host: ReadingHost,
        source: String,
        schema: Int64,
        collectedAt: ReportTimestamp,
        publishedAt: ReportTimestamp,
        trustListVersion: Int64,
        recipients: [(deviceId: String, readingKey: P256PublicKeySPKI)],
        plaintext: [UInt8],
        signingKey: P256SigningKey,
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil
    ) throws -> ReadingEnvelope {
        let recipientIds = recipients.map(\.deviceId)
        guard !recipientIds.isEmpty,
              recipientIds.count <= maximumRecipients,
              Set(recipientIds).count == recipientIds.count else {
            throw ReadingEnvelopeError.badRecipients
        }
        for deviceId in recipientIds {
            guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
                throw ReadingEnvelopeError.badRecipients
            }
        }
        guard isValidSource(source) else { throw ReadingEnvelopeError.badSource }
        guard schema >= 1 else { throw ReadingEnvelopeError.badSchema }
        guard publishedAt >= collectedAt else { throw ReadingEnvelopeError.badTimestamp }
        guard trustListVersion >= 1 else { throw ReadingEnvelopeError.badTrustListVersion }

        let keyId = try signingKey.publicKey.keyIdHex
        let aadHeader = makeCanonicalValue(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            recipients: recipientIds,
            ciphertext: .null,
            keyId: keyId,
            signature: nil
        )
        let aad = MusterMessagePrefix.reading + (try aadHeader.canonicalBytes())

        var blobs = [ReadingRecipientBlob]()
        blobs.reserveCapacity(recipients.count)
        for (_, readingKey) in recipients {
            let sealed = try HPKE.seal(
                plaintext: plaintext,
                aad: aad,
                info: sealInfo,
                recipientPublicKeyX963: readingKey.x963Bytes,
                ephemeralPrivateKey: ephemeralPrivateKey,
                aead: .aes256GCM
            )
            blobs.append(try ReadingRecipientBlob(hpke: sealed))
        }

        let signedBody = makeCanonicalValue(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            recipients: recipientIds,
            ciphertext: .array(blobs.map { $0.toCanonicalValue() }),
            keyId: keyId,
            signature: nil
        )
        let signature = try signingKey.sign(MusterMessagePrefix.reading + (try signedBody.canonicalBytes()))
        return try ReadingEnvelope(
            host: host,
            source: source,
            schema: schema,
            collectedAt: collectedAt,
            publishedAt: publishedAt,
            trustListVersion: trustListVersion,
            recipients: recipientIds,
            ciphertext: blobs,
            keyId: keyId,
            signature: signature
        )
    }
}

/// An authenticated and opened reading ready to enter `MusterKit.PublishedReadings`.
public struct OpenedReading: Equatable, Sendable {
    public let host: ReadingHost
    public let source: String
    public let schema: Int64
    public let collectedAt: ReportTimestamp
    public let publishedAt: ReportTimestamp
    public let trustListVersion: Int64
    public let envelopeDigestHex: String
    public let plaintext: [UInt8]
}

// MARK: - Publisher heartbeat (`muster-pub/1` signed ack)

public enum PublisherHeartbeatError: Error, Equatable, Sendable {
    case badFormat
    case wrongProtocol
    case wrongKind
    case badKeyId
    case badSignatureForm
    case signatureInvalid
}

/// Outcome of comparing a verified publisher heartbeat against the phone's held trust list
/// (design section 2, "When an acknowledgement contradicts what a side holds").
public enum HeartbeatTrustAssessment: Equatable, Sendable {
    /// The publisher holds no trust list (`helperTrustListVersion == null`).
    case serverHoldsNoList
    /// The publisher holds the exact same trust list version and entry hash.
    case matchesHeld
    /// The publisher lags behind the phone's applied trust list (revocation not yet delivered).
    case serverBehind(serverVersion: Int64, heldVersion: Int64)
    /// The publisher reports a newer trust list version than the phone holds.
    case serverAhead(serverVersion: Int64, heldVersion: Int64)
    /// The publisher reports the same version with a different hash. Warn the owner without
    /// stopping or discarding local controls.
    case contradictsHeld(serverVersion: Int64, serverHash: String?, heldHash: String)
}

/// A signed heartbeat produced by `muster_pub.py`:
/// `{"protocol":"muster-pub/1","kind":"ack","body":<SignedAckBody>,"keyId","signature"}`.
public struct PublisherHeartbeat: Equatable, Sendable {

    public static let protocolName = "muster-pub/1"

    public let body: SignedAckBody
    public let keyId: String
    public let signature: String

    public init(body: SignedAckBody, keyId: String, signature: String) throws {
        guard ApprovalField.isLowercaseHex(keyId, length: 16) else { throw PublisherHeartbeatError.badKeyId }
        guard ApprovalField.isSignatureForm(signature) else { throw PublisherHeartbeatError.badSignatureForm }
        self.body = body
        self.keyId = keyId
        self.signature = signature
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "body", value: body.toCanonicalValue()),
            .init(key: "keyId", value: .string(keyId)),
            .init(key: "kind", value: .string("ack")),
            .init(key: "protocol", value: .string(Self.protocolName)),
            .init(key: "signature", value: .string(signature)),
        ])
    }

    public func signedBytes() throws -> [UInt8] {
        MusterMessagePrefix.signedAck + (try body.toCanonicalValue().canonicalBytes())
    }

    public static func parse(_ bytes: [UInt8]) throws -> PublisherHeartbeat {
        let value: CanonicalValue
        do {
            value = try CanonicalParser.parse(bytes)
        } catch {
            throw PublisherHeartbeatError.badFormat
        }
        return try parse(value)
    }

    public static func parse(_ value: CanonicalValue) throws -> PublisherHeartbeat {
        let members: [CanonicalMember]
        do {
            members = try value.objectWithExactKeys(["body", "keyId", "kind", "protocol", "signature"])
        } catch {
            throw PublisherHeartbeatError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let proto = try? map["protocol"]!.requireString(), proto == Self.protocolName else {
            throw PublisherHeartbeatError.wrongProtocol
        }
        guard let kind = try? map["kind"]!.requireString(), kind == "ack" else {
            throw PublisherHeartbeatError.wrongKind
        }
        let body: SignedAckBody
        do {
            body = try SignedAckBody.parse(map["body"]!)
        } catch {
            throw PublisherHeartbeatError.badFormat
        }
        guard let keyId = try? map["keyId"]!.requireString() else {
            throw PublisherHeartbeatError.badKeyId
        }
        guard let signature = try? map["signature"]!.requireString() else {
            throw PublisherHeartbeatError.badSignatureForm
        }
        return try PublisherHeartbeat(body: body, keyId: keyId, signature: signature)
    }

    public func verify(with publisherKey: P256PublicKeySPKI) -> Bool {
        guard keyId == publisherKey.keyIdHex else { return false }
        guard let bytes = try? signedBytes() else { return false }
        return P256Verifier.verify(signatureBase64url: signature, key: publisherKey, over: bytes)
    }

    /// Evaluates this heartbeat against the phone's applied trust list after verifying
    /// `serverPublisher` in `held.body.services`.
    public func verifyAndAssess(against held: SignedTrustList) throws -> HeartbeatTrustAssessment {
        guard let publisherKey = held.body.services.key(.serverPublisher),
              verify(with: publisherKey) else {
            throw PublisherHeartbeatError.signatureInvalid
        }
        return evaluateConsistency(against: held)
    }

    /// Compares the heartbeat body against `held`, checking a null version first per spec
    /// sections 10 and 13.
    public func evaluateConsistency(against held: SignedTrustList) -> HeartbeatTrustAssessment {
        guard let serverVersion = body.helperTrustListVersion else {
            return .serverHoldsNoList
        }
        if serverVersion < held.body.version {
            return .serverBehind(serverVersion: serverVersion, heldVersion: held.body.version)
        }
        if serverVersion > held.body.version {
            return .serverAhead(serverVersion: serverVersion, heldVersion: held.body.version)
        }
        if body.trustListSHA256 == held.entryHashHex {
            return .matchesHeld
        }
        return .contradictsHeld(
            serverVersion: serverVersion,
            serverHash: body.trustListSHA256,
            heldHash: held.entryHashHex
        )
    }
}

// MARK: - Replay and trust-pinning admission guard

public enum ReadingAdmissionError: Error, Equatable, Sendable {
    case trustListClosed
    case deviceNotAuthorized
    case publisherKeyNotPinned(ReadingHost)
    case trustListVersionOutOfRange(received: Int64, minimum: Int64, applied: Int64)
    case envelopeInvalid(ReadingEnvelopeError)
    case publishedInFuture
    case duplicateEnvelope
    case supersededReading
}

/// Serializable replay-protection state for `ReadingAdmissionGuard`, suitable for
/// durable local storage across app launches.
public struct ReadingAdmissionState: Codable, Equatable, Sendable {
    /// Per `(host/source/partition)` highest accepted `collectedAt` in UTC microseconds.
    public var highWaterMicroseconds: [String: Int64]
    /// Ordered ring of recently accepted envelope SHA-256 hex digests (oldest first).
    public var seenEnvelopeDigests: [String]

    public init(highWaterMicroseconds: [String: Int64] = [:], seenEnvelopeDigests: [String] = []) {
        self.highWaterMicroseconds = highWaterMicroseconds
        self.seenEnvelopeDigests = seenEnvelopeDigests
    }
}

/// Authenticates reading envelopes against the applied `SignedTrustList`, pins each host
/// to its designated publisher key, decrypts with the device's reading private key, and
/// enforces both exact-envelope deduplication and monotonic per-source watermarks before
/// admitting any reading to `MusterKit`.
public struct ReadingAdmissionGuard: Sendable {

    public static let defaultMaxSeenDigests = 4_096
    public static let defaultMaxFutureSkewSeconds: Int64 = 60

    public let deviceId: String
    public private(set) var appliedTrustList: SignedTrustList
    public let minimumTrustListVersion: Int64
    public let maxSeenDigests: Int
    public let maxFutureSkewSeconds: Int64

    private var highWaterMicroseconds: [String: Int64]
    private var seenDigestOrder: [String]
    private var seenDigestSet: Set<String>

    public init(
        deviceId: String,
        appliedTrustList: SignedTrustList,
        minimumTrustListVersion: Int64 = 1,
        maxSeenDigests: Int = defaultMaxSeenDigests,
        maxFutureSkewSeconds: Int64 = defaultMaxFutureSkewSeconds,
        state: ReadingAdmissionState = ReadingAdmissionState()
    ) throws {
        try TrustListDevice.validateDeviceId(deviceId)
        self.deviceId = deviceId
        self.appliedTrustList = appliedTrustList
        self.minimumTrustListVersion = max(1, minimumTrustListVersion)
        self.maxSeenDigests = max(1, maxSeenDigests)
        self.maxFutureSkewSeconds = max(0, maxFutureSkewSeconds)
        self.highWaterMicroseconds = state.highWaterMicroseconds
        let trimmed = Array(state.seenEnvelopeDigests.suffix(self.maxSeenDigests))
        self.seenDigestOrder = trimmed
        self.seenDigestSet = Set(trimmed)
    }

    public mutating func updateTrustList(_ next: SignedTrustList) {
        appliedTrustList = next
    }

    public func exportState() -> ReadingAdmissionState {
        ReadingAdmissionState(
            highWaterMicroseconds: highWaterMicroseconds,
            seenEnvelopeDigests: seenDigestOrder
        )
    }

    /// Parses, authenticates, decrypts, and replay-checks raw envelope bytes.
    /// Watermarks and seen digests advance only when every check succeeds.
    public mutating func admit(
        envelopeBytes: [UInt8],
        readingPrivateKey: P256.KeyAgreement.PrivateKey,
        now: Date
    ) throws -> OpenedReading {
        let envelope: ReadingEnvelope
        do {
            envelope = try ReadingEnvelope.parse(envelopeBytes)
        } catch let error as ReadingEnvelopeError {
            throw ReadingAdmissionError.envelopeInvalid(error)
        }
        return try admit(envelope: envelope, readingPrivateKey: readingPrivateKey, now: now)
    }

    /// Authenticates, decrypts, and replay-checks a parsed `ReadingEnvelope`.
    public mutating func admit(
        envelope: ReadingEnvelope,
        readingPrivateKey: P256.KeyAgreement.PrivateKey,
        now: Date
    ) throws -> OpenedReading {
        guard !appliedTrustList.body.closed else {
            throw ReadingAdmissionError.trustListClosed
        }
        guard appliedTrustList.body.devices.contains(where: { $0.deviceId == deviceId }) else {
            throw ReadingAdmissionError.deviceNotAuthorized
        }
        guard let publisherKey = appliedTrustList.body.services.key(envelope.host.publisherServiceName) else {
            throw ReadingAdmissionError.publisherKeyNotPinned(envelope.host)
        }
        guard envelope.trustListVersion >= minimumTrustListVersion,
              envelope.trustListVersion <= appliedTrustList.body.version else {
            throw ReadingAdmissionError.trustListVersionOutOfRange(
                received: envelope.trustListVersion,
                minimum: minimumTrustListVersion,
                applied: appliedTrustList.body.version
            )
        }
        let nowSeconds = now.timeIntervalSince1970
        guard nowSeconds.isFinite else {
            throw ReadingAdmissionError.publishedInFuture
        }
        let maxPublishedMicros = Int64((nowSeconds + Double(maxFutureSkewSeconds)) * 1_000_000.0)
        guard envelope.publishedAt.epochMicroseconds <= maxPublishedMicros else {
            throw ReadingAdmissionError.publishedInFuture
        }
        if seenDigestSet.contains(envelope.envelopeDigestHex) {
            throw ReadingAdmissionError.duplicateEnvelope
        }

        let opened: OpenedReading
        do {
            opened = try envelope.open(
                for: deviceId,
                readingPrivateKey: readingPrivateKey,
                publisherKey: publisherKey
            )
        } catch let error as ReadingEnvelopeError {
            throw ReadingAdmissionError.envelopeInvalid(error)
        }

        let partition = Self.extractPartition(source: opened.source, plaintext: opened.plaintext)
        let watermarkKey = "\(opened.host.rawValue)|\(opened.source)|\(partition)"
        if let prior = highWaterMicroseconds[watermarkKey],
           opened.collectedAt.epochMicroseconds <= prior {
            throw ReadingAdmissionError.supersededReading
        }

        // Commit state only after every check and decryption has succeeded.
        highWaterMicroseconds[watermarkKey] = opened.collectedAt.epochMicroseconds
        recordDigest(opened.envelopeDigestHex)
        return opened
    }

    private mutating func recordDigest(_ digest: String) {
        if seenDigestSet.insert(digest).inserted {
            seenDigestOrder.append(digest)
            if seenDigestOrder.count > maxSeenDigests {
                let evicted = seenDigestOrder.removeFirst()
                seenDigestSet.remove(evicted)
            }
        }
    }

    /// `server-seat-inventory` emits one independent report per platform; keying watermarks
    /// by platform keeps one platform from suppressing another with an earlier collection time.
    private static func extractPartition(source: String, plaintext: [UInt8]) -> String {
        guard source == "server-seat-inventory",
              let object = try? JSONSerialization.jsonObject(with: Data(plaintext)) as? [String: Any],
              let platform = object["platform"] as? String else {
            return ""
        }
        return platform.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }
}
