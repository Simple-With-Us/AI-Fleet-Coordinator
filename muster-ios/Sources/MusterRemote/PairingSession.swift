import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - Device key bundle, pairing bootstrap, and trust-chain synchronization (design section 2 & 3)

public enum PairingError: Error, Equatable, Sendable {
    case payloadTooLarge
    case badFormat
    case badContract
    case insecureHubURL
    case badOwnerKey
    case badOwnerFingerprint
    case ownerFingerprintMismatch
    case badPairingToken
    case badFingerprint
}

/// The four P-256 keys generated on a companion device during pairing (spec section 8).
public struct DeviceKeyBundle: @unchecked Sendable {

    public let approvalKey: P256SigningKey
    public let requestKey: P256SigningKey
    public let readingKey: P256Agreement
    public let notificationKey: P256Agreement

    public init(
        approvalKey: P256SigningKey,
        requestKey: P256SigningKey,
        readingKey: P256Agreement,
        notificationKey: P256Agreement
    ) {
        self.approvalKey = approvalKey
        self.requestKey = requestKey
        self.readingKey = readingKey
        self.notificationKey = notificationKey
    }

    public static func generate() -> DeviceKeyBundle {
        DeviceKeyBundle(
            approvalKey: P256SigningKey(),
            requestKey: P256SigningKey(),
            readingKey: P256.KeyAgreement.PrivateKey(),
            notificationKey: P256.KeyAgreement.PrivateKey()
        )
    }

    public var approvalPublicKey: P256PublicKeySPKI {
        get throws { try approvalKey.publicKey }
    }

    public var requestPublicKey: P256PublicKeySPKI {
        get throws { try requestKey.publicKey }
    }

    public var readingPublicKey: P256PublicKeySPKI {
        get throws { try P256PublicKeySPKI(x963: Array(readingKey.publicKey.x963Representation)) }
    }

    public var notificationPublicKey: P256PublicKeySPKI {
        get throws { try P256PublicKeySPKI(x963: Array(notificationKey.publicKey.x963Representation)) }
    }

    /// Canonical device identifier derived from the approval key's SHA-256 SPKI fingerprint:
    /// `d-` followed by the first 24 lowercase hex characters.
    public var deviceId: String {
        get throws {
            let fp = try approvalPublicKey.fingerprintHex
            return "d-\(fp.prefix(24))"
        }
    }

    public func makeTrustListDevice(name: String) throws -> TrustListDevice {
        try TrustListDevice(
            deviceId: try deviceId,
            name: name,
            approvalKey: try approvalPublicKey,
            requestKey: try requestPublicKey,
            readingKey: try readingPublicKey,
            notificationKey: try notificationPublicKey
        )
    }

    /// Formats a full 64-character SHA-256 fingerprint into 16 four-character uppercase
    /// groups across two lines for side-by-side owner verification. Never truncates.
    public static func formatFingerprintForComparison(_ hex: String) throws -> String {
        guard ApprovalField.isLowercaseHex(hex, length: 64) else {
            throw PairingError.badFingerprint
        }
        let upper = hex.uppercased()
        var groups = [String]()
        groups.reserveCapacity(16)
        var index = upper.startIndex
        while index < upper.endIndex {
            let next = upper.index(index, offsetBy: 4)
            groups.append(String(upper[index..<next]))
            index = next
        }
        let firstLine = groups[0..<8].joined(separator: " ")
        let secondLine = groups[8..<16].joined(separator: " ")
        return "\(firstLine)\n\(secondLine)"
    }
}

/// Strictly validated pairing bootstrap code (`muster-pair/1`) handed from the owner's Mac
/// to the phone. Enforces HTTPS (or explicit loopback for tests) and full 64-hex owner
/// fingerprint agreement before any device key or Hub credential is accepted.
public struct PairingCode: Equatable, Sendable {

    public static let contract = "muster-pair/1"
    public static let maxBytes = 2_048
    public static let minTokenBytes = 32
    public static let maxTokenBytes = 128

    public let hubURL: URL
    public let ownerKey: P256PublicKeySPKI
    public let ownerKeyFingerprint: String
    public let pairingToken: String

    public init(
        hubURL: URL,
        ownerKey: P256PublicKeySPKI,
        ownerKeyFingerprint: String,
        pairingToken: String,
        allowLoopbackHTTP: Bool = false
    ) throws {
        guard Self.isAllowedHubURL(hubURL, allowLoopbackHTTP: allowLoopbackHTTP) else {
            throw PairingError.insecureHubURL
        }
        guard ApprovalField.isLowercaseHex(ownerKeyFingerprint, length: 64) else {
            throw PairingError.badOwnerFingerprint
        }
        guard ownerKey.fingerprintHex == ownerKeyFingerprint else {
            throw PairingError.ownerFingerprintMismatch
        }
        guard Self.isValidPairingToken(pairingToken) else {
            throw PairingError.badPairingToken
        }
        self.hubURL = hubURL
        self.ownerKey = ownerKey
        self.ownerKeyFingerprint = ownerKeyFingerprint
        self.pairingToken = pairingToken
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "contract", value: .string(Self.contract)),
            .init(key: "hubURL", value: .string(hubURL.absoluteString)),
            .init(key: "ownerKey", value: .string(ownerKey.base64url)),
            .init(key: "ownerKeyFingerprint", value: .string(ownerKeyFingerprint)),
            .init(key: "pairingToken", value: .string(pairingToken)),
        ])
    }

    public func encodedBytes() throws -> [UInt8] {
        let bytes = try toCanonicalValue().canonicalBytes()
        guard bytes.count <= Self.maxBytes else {
            throw PairingError.payloadTooLarge
        }
        return bytes
    }

    public static func parse(_ bytes: [UInt8], allowLoopbackHTTP: Bool = false) throws -> PairingCode {
        guard bytes.count <= Self.maxBytes else {
            throw PairingError.payloadTooLarge
        }
        let root: CanonicalValue
        do {
            root = try CanonicalParser.parse(bytes)
        } catch {
            throw PairingError.badFormat
        }
        let members: [CanonicalMember]
        do {
            members = try root.objectWithExactKeys([
                "contract", "hubURL", "ownerKey", "ownerKeyFingerprint", "pairingToken",
            ])
        } catch {
            throw PairingError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(), wireContract == Self.contract else {
            throw PairingError.badContract
        }
        guard let urlText = try? map["hubURL"]!.requireString(),
              let hubURL = URL(string: urlText) else {
            throw PairingError.insecureHubURL
        }
        guard let ownerKeyText = try? map["ownerKey"]!.requireString(),
              let ownerKey = try? P256PublicKeySPKI(base64url: ownerKeyText) else {
            throw PairingError.badOwnerKey
        }
        guard let fingerprint = try? map["ownerKeyFingerprint"]!.requireString() else {
            throw PairingError.badOwnerFingerprint
        }
        guard let token = try? map["pairingToken"]!.requireString() else {
            throw PairingError.badPairingToken
        }
        return try PairingCode(
            hubURL: hubURL,
            ownerKey: ownerKey,
            ownerKeyFingerprint: fingerprint,
            pairingToken: token,
            allowLoopbackHTTP: allowLoopbackHTTP
        )
    }

    private static func isAllowedHubURL(_ url: URL, allowLoopbackHTTP: Bool) -> Bool {
        guard let scheme = url.scheme?.lowercased(),
              let host = url.host?.lowercased(),
              !host.isEmpty else {
            return false
        }
        if scheme == "https" { return true }
        if allowLoopbackHTTP, scheme == "http",
           host == "127.0.0.1" || host == "localhost" || host == "::1" || host == "[::1]" {
            return true
        }
        return false
    }

    private static func isValidPairingToken(_ token: String) -> Bool {
        let bytes = Array(token.utf8)
        guard bytes.count >= Self.minTokenBytes, bytes.count <= Self.maxTokenBytes else {
            return false
        }
        return bytes.allSatisfy { $0 > 0x20 && $0 < 0x7F }
    }
}

// MARK: - Trust-chain synchronization state

public enum TrustChainSyncError: Error, Equatable, Sendable {
    case chainTooLarge
    case badFormat
    case emptyChain
    case tooManyEntries
    case nonMonotonicChain
    case contradictsHeld(version: Int64)
    case refused(reason: MusterChainRefusalReason, version: Int64)
    case noHeldTrustList
    case heartbeatInvalid(PublisherHeartbeatError)
}

public enum TrustChainSyncOutcome: Equatable, Sendable {
    case upToDate(version: Int64)
    case advanced(previousVersion: Int64?, newVersion: Int64, appliedCount: Int)
}

/// Manages a companion device's verified `SignedTrustList` chain and publisher heartbeat
/// consistency checks. Commits a newer trust list only after the entire chain verifies
/// under `TrustChainVerifier` (Rules First, A, B; Rule C stays refused `.reopenUnavailable`).
public struct TrustChainSync: Sendable {

    public static let maxHeartbeatBytes = 16_384

    public let verifier: TrustChainVerifier
    public private(set) var held: SignedTrustList?
    public private(set) var lastHeartbeatAssessment: HeartbeatTrustAssessment?

    public init(context: OwnerTrustContext, held: SignedTrustList? = nil) {
        self.verifier = TrustChainVerifier(context: context)
        self.held = held
    }

    /// Parses a raw trust-chain blob fetched from `/v1/trust-chains/latest` (either a
    /// `ChainRequestDocument` with `protocol: "muster-helper/1"` or a bare `{"chain":[...]}`
    /// canonical object) and applies any newer entries atomically.
    public mutating func applyChainBytes(_ bytes: [UInt8]) throws -> TrustChainSyncOutcome {
        guard bytes.count <= MusterRequestLimits.chainBytes else {
            throw TrustChainSyncError.chainTooLarge
        }
        let root: CanonicalValue
        do {
            root = try CanonicalParser.parse(bytes)
        } catch {
            throw TrustChainSyncError.badFormat
        }
        let members: [CanonicalMember]
        do {
            members = try root.requireObject()
        } catch {
            throw TrustChainSyncError.badFormat
        }
        let keys = Set(members.map(\.key))
        guard keys.count == members.count else {
            throw TrustChainSyncError.badFormat
        }
        let entries: [SignedTrustList]
        if keys == ["chain", "protocol"] {
            do {
                entries = try ChainRequestDocument.parse(root).chain
            } catch {
                throw TrustChainSyncError.badFormat
            }
        } else if keys == ["chain"] {
            let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
            let rawArray: [CanonicalValue]
            do {
                rawArray = try map["chain"]!.requireArray()
            } catch {
                throw TrustChainSyncError.badFormat
            }
            guard !rawArray.isEmpty else {
                throw TrustChainSyncError.emptyChain
            }
            guard rawArray.count <= MusterRequestLimits.maximumChainEntries else {
                throw TrustChainSyncError.tooManyEntries
            }
            do {
                entries = try rawArray.map { try SignedTrustList.parse($0) }
            } catch {
                throw TrustChainSyncError.badFormat
            }
        } else {
            throw TrustChainSyncError.badFormat
        }
        return try applyChain(entries)
    }

    /// Verifies and commits a sequence of ascending `SignedTrustList` entries.
    /// Entries at or below the held version are checked for contradiction at `held.version`
    /// and skipped; entries above `held.version` must pass `TrustChainVerifier.verifyChain`.
    public mutating func applyChain(_ entries: [SignedTrustList]) throws -> TrustChainSyncOutcome {
        guard !entries.isEmpty else {
            throw TrustChainSyncError.emptyChain
        }
        guard entries.count <= MusterRequestLimits.maximumChainEntries else {
            throw TrustChainSyncError.tooManyEntries
        }
        for index in 1..<entries.count {
            guard entries[index].body.version == entries[index - 1].body.version + 1 else {
                throw TrustChainSyncError.nonMonotonicChain
            }
        }
        if let held {
            if let matching = entries.first(where: { $0.body.version == held.body.version }),
               matching.entryHashHex != held.entryHashHex {
                throw TrustChainSyncError.contradictsHeld(version: held.body.version)
            }
        }
        let heldVersion = held?.body.version ?? 0
        let pending = entries.filter { $0.body.version > heldVersion }
        if pending.isEmpty {
            guard let held else {
                throw TrustChainSyncError.emptyChain
            }
            return .upToDate(version: held.body.version)
        }
        switch verifier.verifyChain(pending, held: held) {
        case .accepted:
            let previousVersion = held?.body.version
            let latest = pending.last!
            self.held = latest
            return .advanced(
                previousVersion: previousVersion,
                newVersion: latest.body.version,
                appliedCount: pending.count
            )
        case .refused(let reason, let failingEntry):
            throw TrustChainSyncError.refused(reason: reason, version: failingEntry.body.version)
        }
    }

    /// Verifies a `muster-pub/1` publisher heartbeat against the held trust list and records
    /// the resulting consistency assessment.
    public mutating func assessHeartbeat(_ bytes: [UInt8]) throws -> HeartbeatTrustAssessment {
        guard let held else {
            throw TrustChainSyncError.noHeldTrustList
        }
        guard bytes.count <= Self.maxHeartbeatBytes else {
            throw TrustChainSyncError.heartbeatInvalid(.badFormat)
        }
        let heartbeat: PublisherHeartbeat
        do {
            heartbeat = try PublisherHeartbeat.parse(bytes)
        } catch let error as PublisherHeartbeatError {
            throw TrustChainSyncError.heartbeatInvalid(error)
        } catch {
            throw TrustChainSyncError.heartbeatInvalid(.badFormat)
        }
        let assessment: HeartbeatTrustAssessment
        do {
            assessment = try heartbeat.verifyAndAssess(against: held)
        } catch let error as PublisherHeartbeatError {
            throw TrustChainSyncError.heartbeatInvalid(error)
        } catch {
            throw TrustChainSyncError.heartbeatInvalid(.signatureInvalid)
        }
        lastHeartbeatAssessment = assessment
        return assessment
    }
}
