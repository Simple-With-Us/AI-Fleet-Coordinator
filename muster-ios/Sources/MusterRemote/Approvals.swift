import Foundation

// MARK: - The approval (spec section 6)

public enum ApprovalParseError: Error, Equatable {
    case badJobId
    case badJobNonce
    case badApprovalNonce
    case equalNonces
    case badHost
    case badAction
    case badTarget
    case badPlanSHA256
    case badDeviceId
    case badIssuedAt
    case badExpiresAt
    case badSignatureForm
    case wrongShape
    case unknownProtocol
}

/// One field word of the `host`, `action` and `target` patterns:
/// `[A-Za-z0-9._@-]{1,128}`.
public enum ApprovalField {
    static func isValidFieldWord(_ text: String) -> Bool {
        let bytes = Array(text.utf8)
        guard bytes.count >= 1, bytes.count <= 128 else { return false }
        return bytes.allSatisfy { byte in
            (byte >= UInt8(ascii: "A") && byte <= UInt8(ascii: "Z"))
                || (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "z"))
                || (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                || byte == UInt8(ascii: ".") || byte == UInt8(ascii: "_")
                || byte == UInt8(ascii: "@") || byte == UInt8(ascii: "-")
        }
    }

    static func isLowercaseHex(_ text: String, length: Int) -> Bool {
        let bytes = Array(text.utf8)
        guard bytes.count == length else { return false }
        return bytes.allSatisfy { byte in
            (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                || (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "f"))
        }
    }

    static func isJobId(_ text: String) -> Bool {
        let bytes = Array(text.utf8)
        guard bytes.count >= 1, bytes.count <= 26 else { return false }
        return bytes.allSatisfy { byte in
            (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "z"))
                || (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
        }
    }

    static func isSignatureForm(_ text: String) -> Bool {
        let bytes = Array(text.utf8)
        guard bytes.count >= 1, bytes.count <= 100 else { return false }
        return bytes.allSatisfy { byte in
            (byte >= UInt8(ascii: "A") && byte <= UInt8(ascii: "Z"))
                || (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "z"))
                || (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                || byte == UInt8(ascii: "-") || byte == UInt8(ascii: "_")
        }
    }
}

/// An approval document (spec section 6). The eleven signed fields plus the DER
/// signature. The phone builds the approval text from exactly these fields, signs it
/// with its device's approval key under Face ID, and may send whichever form of
/// signature its signer produced: a high-S signature is accepted everywhere.
public struct Approval: Equatable, Sendable {

    public let jobId: String
    public let jobNonce: String
    public let approvalNonce: String
    public let host: String
    public let action: String
    public let target: String
    public let planSHA256: String
    public let deviceId: String
    public let issuedAt: SpecTime
    public let expiresAt: SpecTime
    public let signature: String

    public init(
        jobId: String,
        jobNonce: String,
        approvalNonce: String,
        host: String,
        action: String,
        target: String,
        planSHA256: String,
        deviceId: String,
        issuedAt: SpecTime,
        expiresAt: SpecTime,
        signature: String = ""
    ) throws {
        guard ApprovalField.isJobId(jobId) else { throw ApprovalParseError.badJobId }
        guard ApprovalField.isLowercaseHex(jobNonce, length: 32) else { throw ApprovalParseError.badJobNonce }
        guard ApprovalField.isLowercaseHex(approvalNonce, length: 32) else { throw ApprovalParseError.badApprovalNonce }
        // Refused `bad_input` (spec sections 6 and 15): the two nonces must differ.
        guard approvalNonce != jobNonce else { throw ApprovalParseError.equalNonces }
        guard ApprovalField.isValidFieldWord(host) else { throw ApprovalParseError.badHost }
        guard ApprovalField.isValidFieldWord(action) else { throw ApprovalParseError.badAction }
        guard ApprovalField.isValidFieldWord(target) else { throw ApprovalParseError.badTarget }
        guard ApprovalField.isLowercaseHex(planSHA256, length: 64) else { throw ApprovalParseError.badPlanSHA256 }
        try TrustListDevice.validateDeviceId(deviceId)
        // An empty signature is the phone's in-progress form, before it signs; any
        // other value must match the section 6 pattern.
        if !signature.isEmpty {
            guard ApprovalField.isSignatureForm(signature) else { throw ApprovalParseError.badSignatureForm }
        }
        self.jobId = jobId
        self.jobNonce = jobNonce
        self.approvalNonce = approvalNonce
        self.host = host
        self.action = action
        self.target = target
        self.planSHA256 = planSHA256
        self.deviceId = deviceId
        self.issuedAt = issuedAt
        self.expiresAt = expiresAt
        self.signature = signature
    }

    /// The approval text (spec section 6): the eleven values joined by a single line
    /// feed, no trailing line feed, ASCII.
    public func approvalText() -> String {
        [
            "muster-approve/1",
            jobId,
            jobNonce,
            approvalNonce,
            host,
            action,
            target,
            planSHA256,
            deviceId,
            issuedAt.text,
            expiresAt.text,
        ].joined(separator: "\n")
    }

    /// The bytes the approval key signs.
    public func signingPayload() -> [UInt8] {
        Array(approvalText().utf8)
    }

    /// Returns a copy signed by the given key. CryptoKit produces a deterministic
    /// signature; the phone need not make low-S signatures (spec section 6, v5.1).
    public func signed(with key: P256SigningKey) throws -> Approval {
        let signature = try key.sign(signingPayload())
        return try Approval(
            jobId: jobId,
            jobNonce: jobNonce,
            approvalNonce: approvalNonce,
            host: host,
            action: action,
            target: target,
            planSHA256: planSHA256,
            deviceId: deviceId,
            issuedAt: issuedAt,
            expiresAt: expiresAt,
            signature: signature
        )
    }

    /// Verifies this approval's signature with a candidate key (strict decode of the
    /// base64url and DER first; a stray trailing bit or a bad form fails here, which
    /// the checker reports `bad_signature`).
    public func verifySignature(with key: P256PublicKeySPKI) -> Bool {
        P256Verifier.verify(signatureBase64url: signature, key: key, over: signingPayload())
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "action", value: .string(action)),
            .init(key: "approvalNonce", value: .string(approvalNonce)),
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "expiresAt", value: .string(expiresAt.text)),
            .init(key: "host", value: .string(host)),
            .init(key: "issuedAt", value: .string(issuedAt.text)),
            .init(key: "jobId", value: .string(jobId)),
            .init(key: "jobNonce", value: .string(jobNonce)),
            .init(key: "planSHA256", value: .string(planSHA256)),
            .init(key: "signature", value: .string(signature)),
            .init(key: "target", value: .string(target)),
        ])
    }

    /// Strictly parses the approval object of a request document: every field of the
    /// stated type and pattern, the two nonces different, every string printable
    /// ASCII, unknown keys refused.
    public static func parse(_ value: CanonicalValue) throws -> Approval {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys([
                "jobId", "jobNonce", "approvalNonce", "host", "action", "target",
                "planSHA256", "deviceId", "issuedAt", "expiresAt", "signature",
            ]).map { ($0.key, $0.value) }
        )
        func string(_ key: String) throws -> String {
            try members[key]!.requireString()
        }
        let jobId = try string("jobId")
        let jobNonce = try string("jobNonce")
        let approvalNonce = try string("approvalNonce")
        let host = try string("host")
        let action = try string("action")
        let target = try string("target")
        let planSHA256 = try string("planSHA256")
        let deviceId = try string("deviceId")
        let issuedAtText = try string("issuedAt")
        let expiresAtText = try string("expiresAt")
        let signature = try string("signature")
        // The wire form always carries a signature; the empty one is the phone's
        // in-progress form and never appears in a document (section 6), so the
        // parser refuses it here instead of letting it fail as a bad signature
        // one step later.
        guard !signature.isEmpty else { throw ApprovalParseError.badSignatureForm }
        guard let issuedAt = SpecTime(text: issuedAtText) else { throw ApprovalParseError.badIssuedAt }
        guard let expiresAt = SpecTime(text: expiresAtText) else { throw ApprovalParseError.badExpiresAt }
        return try Approval(
            jobId: jobId,
            jobNonce: jobNonce,
            approvalNonce: approvalNonce,
            host: host,
            action: action,
            target: target,
            planSHA256: planSHA256,
            deviceId: deviceId,
            issuedAt: issuedAt,
            expiresAt: expiresAt,
            signature: signature
        )
    }
}

/// `{"protocol":"muster-helper/1","approval":{...}}` (spec section 5).
public struct ApprovalRequestDocument: Equatable, Sendable {

    public static let protocolName = "muster-helper/1"

    public let approval: Approval

    public init(approval: Approval) {
        self.approval = approval
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "approval", value: approval.toCanonicalValue()),
            .init(key: "protocol", value: .string(Self.protocolName)),
        ])
    }

    public func encodedBytes() throws -> [UInt8] {
        // An approval document is only ever sent signed.
        guard !approval.signature.isEmpty else { throw ApprovalParseError.badSignatureForm }
        return try toCanonicalValue().canonicalBytes()
    }

    public static func parse(_ value: CanonicalValue) throws -> ApprovalRequestDocument {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys(["approval", "protocol"]).map { ($0.key, $0.value) }
        )
        let protocolName = try members["protocol"]!.requireString()
        guard protocolName == Self.protocolName else { throw ApprovalParseError.unknownProtocol }
        return ApprovalRequestDocument(approval: try Approval.parse(members["approval"]!))
    }

    public static func parse(_ bytes: [UInt8]) throws -> ApprovalRequestDocument {
        try parse(try CanonicalParser.parse(bytes))
    }
}

// MARK: - The phone's clock estimate (spec section 7, v5.2)

/// The two-minute window the phone sets. `issuedAt` is the phone's estimate of the
/// server's clock at the moment it signs — its own clock plus the offset it saw at
/// the plan answer, rounded down to the whole second — and never the plan's own
/// `issuedAt`, because any Plan Review longer than 120 seconds would otherwise sign
/// an approval that is already `expired`. `expiresAt` is at most 120 seconds later.
public enum ApprovalTimes {

    public static let maximumWindowSeconds: Int64 = 120

    public enum WindowError: Error, Equatable {
        case windowTooLong
        case instantOutOfRange
    }

    public static func window(
        serverClockEstimate: Int64,
        validitySeconds: Int64 = maximumWindowSeconds
    ) throws -> (issuedAt: SpecTime, expiresAt: SpecTime) {
        guard validitySeconds >= 1, validitySeconds <= maximumWindowSeconds else {
            throw WindowError.windowTooLong
        }
        let issued = Int64(serverClockEstimate)
        let (expires, overflow) = issued.addingReportingOverflow(validitySeconds)
        guard !overflow,
              let issuedAt = SpecTime(text: SpecTime.format(issued)),
              let expiresAt = SpecTime(text: SpecTime.format(expires))
        else { throw WindowError.instantOutOfRange }
        return (issuedAt, expiresAt)
    }
}
