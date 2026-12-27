import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - Signed & HPKE-sealed notification and widget envelopes (design section 2 / Milestone 4)

public enum NotificationEnvelopeError: Error, Equatable, Sendable {
    case envelopeTooLarge
    case badFormat
    case badContract
    case badDeviceId
    case badEventId
    case badRuleId
    case badHost
    case badSeverity
    case badSubject
    case badSummary
    case badStatus
    case badTimestamp
    case badTrustListVersion
    case trustListClosed
    case deviceNotAuthorized
    case publisherKeyNotPinned(ReadingHost)
    case trustListVersionOutOfRange(received: Int64, minimum: Int64, applied: Int64)
    case badCiphertext
    case badKeyId
    case badSignatureForm
    case signatureInvalid
    case eventIdMismatch
    case expired
    case createdInFuture
    case sealingFailed
    case decryptionFailed
}

public enum AttentionEventSeverity: String, Codable, Equatable, Sendable {
    case warning
    case critical
}

/// Authenticated payload inside a `muster-attention-event/1` push or Hub envelope.
/// Carries only redacted state-change metadata (no secrets, raw commands, or file paths).
public struct AttentionEventPayload: Equatable, Sendable {
    public static let contract = "muster-attention-event/1"
    public static let maxRuleIdBytes = 64
    public static let maxSubjectBytes = 80
    public static let maxSummaryBytes = 160
    public static let maxAgeSeconds: Int64 = 900
    public static let maxLifetimeSeconds: Int64 = 86_400

    public let eventId: String
    public let ruleId: String
    public let host: ReadingHost
    public let subject: String
    public let severity: AttentionEventSeverity
    public let summary: String
    public let createdAt: ReportTimestamp
    public let expiresAt: ReportTimestamp
    public let trustListVersion: Int64

    public init(
        eventId: String,
        ruleId: String,
        host: ReadingHost,
        subject: String,
        severity: AttentionEventSeverity,
        summary: String,
        createdAt: ReportTimestamp,
        expiresAt: ReportTimestamp,
        trustListVersion: Int64
    ) throws {
        guard ApprovalField.isLowercaseHex(eventId, length: 32) else {
            throw NotificationEnvelopeError.badEventId
        }
        guard Self.isValidIdentifier(ruleId, maxBytes: Self.maxRuleIdBytes) else {
            throw NotificationEnvelopeError.badRuleId
        }
        guard Self.isSafeRedactedText(subject, maxBytes: Self.maxSubjectBytes) else {
            throw NotificationEnvelopeError.badSubject
        }
        guard Self.isSafeRedactedText(summary, maxBytes: Self.maxSummaryBytes) else {
            throw NotificationEnvelopeError.badSummary
        }
        guard expiresAt.epochMicroseconds > createdAt.epochMicroseconds,
              (expiresAt.epochMicroseconds - createdAt.epochMicroseconds) <= Self.maxLifetimeSeconds * 1_000_000 else {
            throw NotificationEnvelopeError.badTimestamp
        }
        guard trustListVersion >= 1, trustListVersion <= canonicalMaximumInteger else {
            throw NotificationEnvelopeError.badTrustListVersion
        }
        self.eventId = eventId
        self.ruleId = ruleId
        self.host = host
        self.subject = subject
        self.severity = severity
        self.summary = summary
        self.createdAt = createdAt
        self.expiresAt = expiresAt
        self.trustListVersion = trustListVersion
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "contract", value: .string(Self.contract)),
            .init(key: "createdAt", value: .string(createdAt.text)),
            .init(key: "eventId", value: .string(eventId)),
            .init(key: "expiresAt", value: .string(expiresAt.text)),
            .init(key: "host", value: .string(host.rawValue)),
            .init(key: "ruleId", value: .string(ruleId)),
            .init(key: "severity", value: .string(severity.rawValue)),
            .init(key: "subject", value: .string(subject)),
            .init(key: "summary", value: .string(summary)),
            .init(key: "trustListVersion", value: .int(trustListVersion)),
        ])
    }

    public static func parse(_ value: CanonicalValue) throws -> AttentionEventPayload {
        let members: [CanonicalMember]
        do {
            members = try value.objectWithExactKeys([
                "contract", "createdAt", "eventId", "expiresAt", "host",
                "ruleId", "severity", "subject", "summary", "trustListVersion",
            ])
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(), wireContract == Self.contract else {
            throw NotificationEnvelopeError.badContract
        }
        guard let eventId = try? map["eventId"]!.requireString() else {
            throw NotificationEnvelopeError.badEventId
        }
        guard let ruleId = try? map["ruleId"]!.requireString() else {
            throw NotificationEnvelopeError.badRuleId
        }
        guard let hostText = try? map["host"]!.requireString(),
              let host = ReadingHost(rawValue: hostText) else {
            throw NotificationEnvelopeError.badHost
        }
        guard let severityText = try? map["severity"]!.requireString(),
              let severity = AttentionEventSeverity(rawValue: severityText) else {
            throw NotificationEnvelopeError.badSeverity
        }
        guard let subject = try? map["subject"]!.requireString() else {
            throw NotificationEnvelopeError.badSubject
        }
        guard let summary = try? map["summary"]!.requireString() else {
            throw NotificationEnvelopeError.badSummary
        }
        guard let createdAtText = try? map["createdAt"]!.requireString(),
              let createdAt = ReportTimestamp(text: createdAtText),
              let expiresAtText = try? map["expiresAt"]!.requireString(),
              let expiresAt = ReportTimestamp(text: expiresAtText) else {
            throw NotificationEnvelopeError.badTimestamp
        }
        guard let version = try? map["trustListVersion"]!.requireInt() else {
            throw NotificationEnvelopeError.badTrustListVersion
        }
        return try AttentionEventPayload(
            eventId: eventId,
            ruleId: ruleId,
            host: host,
            subject: subject,
            severity: severity,
            summary: summary,
            createdAt: createdAt,
            expiresAt: expiresAt,
            trustListVersion: version
        )
    }

    static func isValidIdentifier(_ text: String, maxBytes: Int) -> Bool {
        let bytes = Array(text.utf8)
        guard !bytes.isEmpty, bytes.count <= maxBytes else { return false }
        return bytes.allSatisfy { b in
            (b >= UInt8(ascii: "a") && b <= UInt8(ascii: "z"))
                || (b >= UInt8(ascii: "0") && b <= UInt8(ascii: "9"))
                || b == UInt8(ascii: ".") || b == UInt8(ascii: "-") || b == UInt8(ascii: "_")
        }
    }

    static func isSafeRedactedText(_ text: String, maxBytes: Int) -> Bool {
        let bytes = Array(text.utf8)
        guard !bytes.isEmpty, bytes.count <= maxBytes else { return false }
        guard !text.trimmingCharacters(in: .whitespaces).isEmpty else { return false }
        // Single-line printable ASCII only, refusing file paths and URL schemes.
        guard bytes.allSatisfy({ $0 >= 0x20 && $0 <= 0x7E }) else { return false }
        if text.contains("://") || text.contains("/") || text.contains("\\") {
            return false
        }
        // Refuse credential-shaped markers so leaked tokens can never enter push or widget text.
        let lowered = text.lowercased()
        let credentialMarkers = [
            "ghp_", "ghs_", "gho_", "github_pat_", "xoxb-", "xoxp-",
            "sk-", "akia", "bearer ", "-----begin ", "st.",
        ]
        if credentialMarkers.contains(where: { lowered.contains($0) }) {
            return false
        }
        return true
    }
}

/// Sign-then-HPKE-seal envelope for `muster-attention-event/1`.
/// The Notification Service Extension and the main app share this verifier so unverified
/// or tampered push payloads never surface user-visible text.
public enum AttentionEventEnvelope {

    public static let contract = "muster-attention-event/1"
    public static let hpkeInfo = Array("muster-attention-event/1".utf8)
    public static let maxEnvelopeBytes = 16_384
    public static let defaultMaxFutureSkewSeconds: Int64 = 60

    public static func aad(deviceId: String) -> [UInt8] {
        Array("\(contract)\n\(deviceId)".utf8)
    }

    public static func seal(
        payload: AttentionEventPayload,
        deviceId: String,
        deviceNotificationPublicKey: P256PublicKeySPKI,
        publisherSigningKey: P256SigningKey,
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil
    ) throws -> [UInt8] {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw NotificationEnvelopeError.badDeviceId
        }
        let bodyBytes: [UInt8]
        let publisherPub: P256PublicKeySPKI
        let signature: String
        do {
            bodyBytes = try payload.toCanonicalValue().canonicalBytes()
            publisherPub = try publisherSigningKey.publicKey
            signature = try publisherSigningKey.sign(MusterMessagePrefix.attentionEvent + bodyBytes)
        } catch {
            throw NotificationEnvelopeError.sealingFailed
        }
        let signedInner = CanonicalValue.object([
            .init(key: "body", value: payload.toCanonicalValue()),
            .init(key: "keyId", value: .string(publisherPub.keyIdHex)),
            .init(key: "signature", value: .string(signature)),
        ])
        let plaintext: [UInt8]
        do {
            plaintext = try signedInner.canonicalBytes()
        } catch {
            throw NotificationEnvelopeError.sealingFailed
        }
        let sealed: HPKECiphertext
        do {
            sealed = try HPKE.seal(
                plaintext: plaintext,
                aad: aad(deviceId: deviceId),
                info: hpkeInfo,
                recipientPublicKeyX963: deviceNotificationPublicKey.x963Bytes,
                ephemeralPrivateKey: ephemeralPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw NotificationEnvelopeError.sealingFailed
        }
        let outer = CanonicalValue.object([
            .init(key: "contract", value: .string(contract)),
            .init(key: "ct", value: .string(Base64URL.encode(sealed.ciphertext))),
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "enc", value: .string(Base64URL.encode(sealed.encapsulatedKey))),
            .init(key: "eventId", value: .string(payload.eventId)),
        ])
        let encoded: [UInt8]
        do {
            encoded = try outer.canonicalBytes()
        } catch {
            throw NotificationEnvelopeError.sealingFailed
        }
        guard encoded.count <= maxEnvelopeBytes else {
            throw NotificationEnvelopeError.envelopeTooLarge
        }
        return encoded
    }

    public static func open(
        _ bytes: [UInt8],
        expectedDeviceId: String,
        expectedEventId: String? = nil,
        notificationPrivateKey: P256.KeyAgreement.PrivateKey,
        appliedTrustList: SignedTrustList,
        minimumTrustListVersion: Int64 = 1,
        maxFutureSkewSeconds: Int64 = defaultMaxFutureSkewSeconds,
        now: Date
    ) throws -> AttentionEventPayload {
        guard (try? TrustListDevice.validateDeviceId(expectedDeviceId)) != nil else {
            throw NotificationEnvelopeError.badDeviceId
        }
        guard !appliedTrustList.body.closed else {
            throw NotificationEnvelopeError.trustListClosed
        }
        guard appliedTrustList.body.devices.contains(where: { $0.deviceId == expectedDeviceId }) else {
            throw NotificationEnvelopeError.deviceNotAuthorized
        }
        guard bytes.count <= maxEnvelopeBytes else {
            throw NotificationEnvelopeError.envelopeTooLarge
        }
        let root: CanonicalValue
        do {
            root = try CanonicalParser.parse(bytes)
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let members: [CanonicalMember]
        do {
            members = try root.objectWithExactKeys(["contract", "ct", "deviceId", "enc", "eventId"])
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(), wireContract == contract else {
            throw NotificationEnvelopeError.badContract
        }
        guard let wireDeviceId = try? map["deviceId"]!.requireString(), wireDeviceId == expectedDeviceId else {
            throw NotificationEnvelopeError.badDeviceId
        }
        guard let outerEventId = try? map["eventId"]!.requireString(),
              ApprovalField.isLowercaseHex(outerEventId, length: 32) else {
            throw NotificationEnvelopeError.badEventId
        }
        if let expectedEventId, outerEventId != expectedEventId {
            throw NotificationEnvelopeError.eventIdMismatch
        }
        guard let encText = try? map["enc"]!.requireString(),
              let ctText = try? map["ct"]!.requireString(),
              let enc = try? Base64URL.decode(encText),
              let ct = try? Base64URL.decode(ctText),
              enc.count == HPKEConstants.encapsulatedKeyLength,
              enc[0] == 0x04,
              ct.count >= 16 else {
            throw NotificationEnvelopeError.badCiphertext
        }

        let plaintext: [UInt8]
        do {
            plaintext = try HPKE.open(
                HPKECiphertext(encapsulatedKey: enc, ciphertext: ct),
                aad: aad(deviceId: expectedDeviceId),
                info: hpkeInfo,
                recipientPrivateKey: notificationPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw NotificationEnvelopeError.decryptionFailed
        }

        let innerRoot: CanonicalValue
        do {
            innerRoot = try CanonicalParser.parse(plaintext)
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let innerMembers: [CanonicalMember]
        do {
            innerMembers = try innerRoot.objectWithExactKeys(["body", "keyId", "signature"])
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let innerMap = Dictionary(uniqueKeysWithValues: innerMembers.map { ($0.key, $0.value) })
        let payload = try AttentionEventPayload.parse(innerMap["body"]!)
        guard payload.eventId == outerEventId else {
            throw NotificationEnvelopeError.eventIdMismatch
        }
        guard let keyId = try? innerMap["keyId"]!.requireString(),
              ApprovalField.isLowercaseHex(keyId, length: 16) else {
            throw NotificationEnvelopeError.badKeyId
        }
        guard let signature = try? innerMap["signature"]!.requireString(),
              ApprovalField.isSignatureForm(signature) else {
            throw NotificationEnvelopeError.badSignatureForm
        }
        let minVersion = max(1, minimumTrustListVersion)
        guard payload.trustListVersion >= minVersion,
              payload.trustListVersion <= appliedTrustList.body.version else {
            throw NotificationEnvelopeError.trustListVersionOutOfRange(
                received: payload.trustListVersion,
                minimum: minVersion,
                applied: appliedTrustList.body.version
            )
        }
        guard let publisherKey = appliedTrustList.body.services.key(payload.host.publisherServiceName) else {
            throw NotificationEnvelopeError.publisherKeyNotPinned(payload.host)
        }
        guard keyId == publisherKey.keyIdHex else {
            throw NotificationEnvelopeError.signatureInvalid
        }
        let canonicalBody: [UInt8]
        do {
            canonicalBody = try payload.toCanonicalValue().canonicalBytes()
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        guard P256Verifier.verify(
            signatureBase64url: signature,
            key: publisherKey,
            over: MusterMessagePrefix.attentionEvent + canonicalBody
        ) else {
            throw NotificationEnvelopeError.signatureInvalid
        }

        let nowSeconds = now.timeIntervalSince1970
        guard nowSeconds.isFinite else {
            throw NotificationEnvelopeError.createdInFuture
        }
        let nowMicros = Int64(nowSeconds * 1_000_000.0)
        let maxSkewMicros = max(0, maxFutureSkewSeconds) * 1_000_000
        guard payload.createdAt.epochMicroseconds <= nowMicros + maxSkewMicros else {
            throw NotificationEnvelopeError.createdInFuture
        }
        guard nowMicros - payload.createdAt.epochMicroseconds <= AttentionEventPayload.maxAgeSeconds * 1_000_000 else {
            throw NotificationEnvelopeError.expired
        }
        guard nowMicros < payload.expiresAt.epochMicroseconds else {
            throw NotificationEnvelopeError.expired
        }
        return payload
    }
}

/// Time-window deduplicator for 128-bit `eventId` values enforcing the design's 24-hour
/// replay window (86,400 seconds) so neither push retries nor Hub replays alert twice.
public struct NotificationEventDeduplicator: Sendable {
    public static let defaultDedupWindowSeconds: Int64 = 86_400
    public static let maxSafetyEntries = 16_384

    public let dedupWindowSeconds: Int64
    private var order: [String]
    private var seenAtEpochSeconds: [String: Int64]

    public init(
        dedupWindowSeconds: Int64 = defaultDedupWindowSeconds,
        seenEvents: [String: Int64] = [:]
    ) {
        self.dedupWindowSeconds = max(1, dedupWindowSeconds)
        var validOrder = [String]()
        var validMap = [String: Int64]()
        for (id, ts) in seenEvents.sorted(by: { $0.value < $1.value }) {
            guard ApprovalField.isLowercaseHex(id, length: 32) else { continue }
            validMap[id] = ts
            validOrder.append(id)
        }
        if validOrder.count > Self.maxSafetyEntries {
            let overflow = validOrder.count - Self.maxSafetyEntries
            for evicted in validOrder.prefix(overflow) {
                validMap.removeValue(forKey: evicted)
            }
            validOrder.removeFirst(overflow)
        }
        self.order = validOrder
        self.seenAtEpochSeconds = validMap
    }

    public func contains(_ eventId: String, now: Date) -> Bool {
        guard let seenAt = seenAtEpochSeconds[eventId] else { return false }
        let nowSec = Int64(now.timeIntervalSince1970)
        return nowSec - seenAt < dedupWindowSeconds
    }

    /// Prunes entries older than `dedupWindowSeconds`, then admits `eventId` if it is a
    /// valid 32-char lowercase hex identifier not seen within the active 24-hour window.
    @discardableResult
    public mutating func recordIfNew(_ eventId: String, now: Date) -> Bool {
        guard ApprovalField.isLowercaseHex(eventId, length: 32) else { return false }
        let nowSeconds = now.timeIntervalSince1970
        guard nowSeconds.isFinite else { return false }
        let nowSec = Int64(nowSeconds)
        prune(nowEpochSeconds: nowSec)
        guard seenAtEpochSeconds[eventId] == nil else { return false }
        seenAtEpochSeconds[eventId] = nowSec
        order.append(eventId)
        if order.count > Self.maxSafetyEntries {
            let evicted = order.removeFirst()
            seenAtEpochSeconds.removeValue(forKey: evicted)
        }
        return true
    }

    public mutating func prune(now: Date) {
        let nowSeconds = now.timeIntervalSince1970
        guard nowSeconds.isFinite else { return }
        prune(nowEpochSeconds: Int64(nowSeconds))
    }

    private mutating func prune(nowEpochSeconds: Int64) {
        let cutoff = nowEpochSeconds - dedupWindowSeconds
        seenAtEpochSeconds = seenAtEpochSeconds.filter { $0.value > cutoff }
        order = order.filter { seenAtEpochSeconds[$0] != nil }
    }

    public func exportSeenEvents() -> [String: Int64] {
        seenAtEpochSeconds
    }
}

// MARK: - Signed & HPKE-sealed redacted widget summary envelope

public enum WidgetSummaryStatus: String, Codable, Equatable, Sendable {
    case reported
    case attention
    case incomplete
}

/// Strictly redacted glance payload for lock-screen / Home Screen widgets.
/// Carries a random 128-bit `eventId` and `createdAt` per design section 2 (Attention Events
/// And The Widget Summary), with zero hostnames, unit names, paths, or action outcomes.
public struct WidgetSummaryPayload: Equatable, Sendable {
    public static let contract = "muster-widget-summary/1"
    public static let maxLifetimeSeconds: Int64 = 3_600

    public let eventId: String
    public let host: ReadingHost
    public let status: WidgetSummaryStatus
    public let collectedAt: ReportTimestamp
    public let createdAt: ReportTimestamp
    public let expiresAt: ReportTimestamp
    public let trustListVersion: Int64

    public init(
        eventId: String,
        host: ReadingHost,
        status: WidgetSummaryStatus,
        collectedAt: ReportTimestamp,
        createdAt: ReportTimestamp,
        expiresAt: ReportTimestamp,
        trustListVersion: Int64
    ) throws {
        guard ApprovalField.isLowercaseHex(eventId, length: 32) else {
            throw NotificationEnvelopeError.badEventId
        }
        guard createdAt.epochMicroseconds >= collectedAt.epochMicroseconds,
              expiresAt.epochMicroseconds > collectedAt.epochMicroseconds,
              expiresAt.epochMicroseconds > createdAt.epochMicroseconds,
              (expiresAt.epochMicroseconds - collectedAt.epochMicroseconds) <= Self.maxLifetimeSeconds * 1_000_000 else {
            throw NotificationEnvelopeError.badTimestamp
        }
        guard trustListVersion >= 1, trustListVersion <= canonicalMaximumInteger else {
            throw NotificationEnvelopeError.badTrustListVersion
        }
        self.eventId = eventId
        self.host = host
        self.status = status
        self.collectedAt = collectedAt
        self.createdAt = createdAt
        self.expiresAt = expiresAt
        self.trustListVersion = trustListVersion
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "collectedAt", value: .string(collectedAt.text)),
            .init(key: "contract", value: .string(Self.contract)),
            .init(key: "createdAt", value: .string(createdAt.text)),
            .init(key: "eventId", value: .string(eventId)),
            .init(key: "expiresAt", value: .string(expiresAt.text)),
            .init(key: "host", value: .string(host.rawValue)),
            .init(key: "status", value: .string(status.rawValue)),
            .init(key: "trustListVersion", value: .int(trustListVersion)),
        ])
    }

    public static func parse(_ value: CanonicalValue) throws -> WidgetSummaryPayload {
        let members: [CanonicalMember]
        do {
            members = try value.objectWithExactKeys([
                "collectedAt", "contract", "createdAt", "eventId",
                "expiresAt", "host", "status", "trustListVersion",
            ])
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(), wireContract == Self.contract else {
            throw NotificationEnvelopeError.badContract
        }
        guard let eventId = try? map["eventId"]!.requireString() else {
            throw NotificationEnvelopeError.badEventId
        }
        guard let hostText = try? map["host"]!.requireString(),
              let host = ReadingHost(rawValue: hostText) else {
            throw NotificationEnvelopeError.badHost
        }
        guard let statusText = try? map["status"]!.requireString(),
              let status = WidgetSummaryStatus(rawValue: statusText) else {
            throw NotificationEnvelopeError.badStatus
        }
        guard let collectedAtText = try? map["collectedAt"]!.requireString(),
              let collectedAt = ReportTimestamp(text: collectedAtText),
              let createdAtText = try? map["createdAt"]!.requireString(),
              let createdAt = ReportTimestamp(text: createdAtText),
              let expiresAtText = try? map["expiresAt"]!.requireString(),
              let expiresAt = ReportTimestamp(text: expiresAtText) else {
            throw NotificationEnvelopeError.badTimestamp
        }
        guard let version = try? map["trustListVersion"]!.requireInt() else {
            throw NotificationEnvelopeError.badTrustListVersion
        }
        return try WidgetSummaryPayload(
            eventId: eventId,
            host: host,
            status: status,
            collectedAt: collectedAt,
            createdAt: createdAt,
            expiresAt: expiresAt,
            trustListVersion: version
        )
    }
}

/// Sign-then-HPKE-seal envelope for `muster-widget-summary/1`.
public enum WidgetSummaryEnvelope {

    public static let contract = "muster-widget-summary/1"
    public static let hpkeInfo = Array("muster-widget-summary/1".utf8)
    public static let maxEnvelopeBytes = 8_192
    public static let defaultMaxFutureSkewSeconds: Int64 = 60

    public static func aad(deviceId: String) -> [UInt8] {
        Array("\(contract)\n\(deviceId)".utf8)
    }

    public static func seal(
        payload: WidgetSummaryPayload,
        deviceId: String,
        deviceNotificationPublicKey: P256PublicKeySPKI,
        publisherSigningKey: P256SigningKey,
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil
    ) throws -> [UInt8] {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw NotificationEnvelopeError.badDeviceId
        }
        let bodyBytes: [UInt8]
        let publisherPub: P256PublicKeySPKI
        let signature: String
        do {
            bodyBytes = try payload.toCanonicalValue().canonicalBytes()
            publisherPub = try publisherSigningKey.publicKey
            signature = try publisherSigningKey.sign(MusterMessagePrefix.widgetSummary + bodyBytes)
        } catch {
            throw NotificationEnvelopeError.sealingFailed
        }
        let signedInner = CanonicalValue.object([
            .init(key: "body", value: payload.toCanonicalValue()),
            .init(key: "keyId", value: .string(publisherPub.keyIdHex)),
            .init(key: "signature", value: .string(signature)),
        ])
        let plaintext: [UInt8]
        do {
            plaintext = try signedInner.canonicalBytes()
        } catch {
            throw NotificationEnvelopeError.sealingFailed
        }
        let sealed: HPKECiphertext
        do {
            sealed = try HPKE.seal(
                plaintext: plaintext,
                aad: aad(deviceId: deviceId),
                info: hpkeInfo,
                recipientPublicKeyX963: deviceNotificationPublicKey.x963Bytes,
                ephemeralPrivateKey: ephemeralPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw NotificationEnvelopeError.sealingFailed
        }
        let outer = CanonicalValue.object([
            .init(key: "contract", value: .string(contract)),
            .init(key: "ct", value: .string(Base64URL.encode(sealed.ciphertext))),
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "enc", value: .string(Base64URL.encode(sealed.encapsulatedKey))),
            .init(key: "eventId", value: .string(payload.eventId)),
        ])
        let encoded: [UInt8]
        do {
            encoded = try outer.canonicalBytes()
        } catch {
            throw NotificationEnvelopeError.sealingFailed
        }
        guard encoded.count <= maxEnvelopeBytes else {
            throw NotificationEnvelopeError.envelopeTooLarge
        }
        return encoded
    }

    public static func open(
        _ bytes: [UInt8],
        expectedDeviceId: String,
        expectedEventId: String? = nil,
        notificationPrivateKey: P256.KeyAgreement.PrivateKey,
        appliedTrustList: SignedTrustList,
        minimumTrustListVersion: Int64 = 1,
        maxFutureSkewSeconds: Int64 = defaultMaxFutureSkewSeconds,
        now: Date
    ) throws -> WidgetSummaryPayload {
        guard (try? TrustListDevice.validateDeviceId(expectedDeviceId)) != nil else {
            throw NotificationEnvelopeError.badDeviceId
        }
        guard !appliedTrustList.body.closed else {
            throw NotificationEnvelopeError.trustListClosed
        }
        guard appliedTrustList.body.devices.contains(where: { $0.deviceId == expectedDeviceId }) else {
            throw NotificationEnvelopeError.deviceNotAuthorized
        }
        guard bytes.count <= maxEnvelopeBytes else {
            throw NotificationEnvelopeError.envelopeTooLarge
        }
        let root: CanonicalValue
        do {
            root = try CanonicalParser.parse(bytes)
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let members: [CanonicalMember]
        do {
            members = try root.objectWithExactKeys(["contract", "ct", "deviceId", "enc", "eventId"])
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(), wireContract == contract else {
            throw NotificationEnvelopeError.badContract
        }
        guard let wireDeviceId = try? map["deviceId"]!.requireString(), wireDeviceId == expectedDeviceId else {
            throw NotificationEnvelopeError.badDeviceId
        }
        guard let outerEventId = try? map["eventId"]!.requireString(),
              ApprovalField.isLowercaseHex(outerEventId, length: 32) else {
            throw NotificationEnvelopeError.badEventId
        }
        if let expectedEventId, outerEventId != expectedEventId {
            throw NotificationEnvelopeError.eventIdMismatch
        }
        guard let encText = try? map["enc"]!.requireString(),
              let ctText = try? map["ct"]!.requireString(),
              let enc = try? Base64URL.decode(encText),
              let ct = try? Base64URL.decode(ctText),
              enc.count == HPKEConstants.encapsulatedKeyLength,
              enc[0] == 0x04,
              ct.count >= 16 else {
            throw NotificationEnvelopeError.badCiphertext
        }
        let plaintext: [UInt8]
        do {
            plaintext = try HPKE.open(
                HPKECiphertext(encapsulatedKey: enc, ciphertext: ct),
                aad: aad(deviceId: expectedDeviceId),
                info: hpkeInfo,
                recipientPrivateKey: notificationPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw NotificationEnvelopeError.decryptionFailed
        }
        let innerRoot: CanonicalValue
        do {
            innerRoot = try CanonicalParser.parse(plaintext)
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let innerMembers: [CanonicalMember]
        do {
            innerMembers = try innerRoot.objectWithExactKeys(["body", "keyId", "signature"])
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        let innerMap = Dictionary(uniqueKeysWithValues: innerMembers.map { ($0.key, $0.value) })
        let payload = try WidgetSummaryPayload.parse(innerMap["body"]!)
        guard payload.eventId == outerEventId else {
            throw NotificationEnvelopeError.eventIdMismatch
        }
        guard let keyId = try? innerMap["keyId"]!.requireString(),
              ApprovalField.isLowercaseHex(keyId, length: 16) else {
            throw NotificationEnvelopeError.badKeyId
        }
        guard let signature = try? innerMap["signature"]!.requireString(),
              ApprovalField.isSignatureForm(signature) else {
            throw NotificationEnvelopeError.badSignatureForm
        }
        let minVersion = max(1, minimumTrustListVersion)
        guard payload.trustListVersion >= minVersion,
              payload.trustListVersion <= appliedTrustList.body.version else {
            throw NotificationEnvelopeError.trustListVersionOutOfRange(
                received: payload.trustListVersion,
                minimum: minVersion,
                applied: appliedTrustList.body.version
            )
        }
        guard let publisherKey = appliedTrustList.body.services.key(payload.host.publisherServiceName) else {
            throw NotificationEnvelopeError.publisherKeyNotPinned(payload.host)
        }
        guard keyId == publisherKey.keyIdHex else {
            throw NotificationEnvelopeError.signatureInvalid
        }
        let canonicalBody: [UInt8]
        do {
            canonicalBody = try payload.toCanonicalValue().canonicalBytes()
        } catch {
            throw NotificationEnvelopeError.badFormat
        }
        guard P256Verifier.verify(
            signatureBase64url: signature,
            key: publisherKey,
            over: MusterMessagePrefix.widgetSummary + canonicalBody
        ) else {
            throw NotificationEnvelopeError.signatureInvalid
        }
        let nowSeconds = now.timeIntervalSince1970
        guard nowSeconds.isFinite else {
            throw NotificationEnvelopeError.createdInFuture
        }
        let nowMicros = Int64(nowSeconds * 1_000_000.0)
        let maxSkewMicros = max(0, maxFutureSkewSeconds) * 1_000_000
        guard payload.createdAt.epochMicroseconds <= nowMicros + maxSkewMicros,
              payload.collectedAt.epochMicroseconds <= nowMicros + maxSkewMicros else {
            throw NotificationEnvelopeError.createdInFuture
        }
        guard nowMicros < payload.expiresAt.epochMicroseconds else {
            throw NotificationEnvelopeError.expired
        }
        return payload
    }
}
