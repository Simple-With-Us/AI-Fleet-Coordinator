import Foundation

// MARK: - Request documents (spec sections 4, 5, 6)

/// The job identity every request carries (spec sections 5 and 6).
public struct MusterJob: Equatable, Sendable {
    public let jobId: String
    public let jobNonce: String
    public let deviceId: String

    public init(jobId: String, jobNonce: String, deviceId: String) throws {
        guard ApprovalField.isJobId(jobId) else { throw ApprovalParseError.badJobId }
        guard ApprovalField.isLowercaseHex(jobNonce, length: 32) else { throw ApprovalParseError.badJobNonce }
        try TrustListDevice.validateDeviceId(deviceId)
        self.jobId = jobId
        self.jobNonce = jobNonce
        self.deviceId = deviceId
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "jobId", value: .string(jobId)),
            .init(key: "jobNonce", value: .string(jobNonce)),
        ])
    }

    public static func parse(_ value: CanonicalValue) throws -> MusterJob {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys(["jobId", "jobNonce", "deviceId"])
                .map { ($0.key, $0.value) }
        )
        return try MusterJob(
            jobId: try members["jobId"]!.requireString(),
            jobNonce: try members["jobNonce"]!.requireString(),
            deviceId: try members["deviceId"]!.requireString()
        )
    }
}

/// The framing limits of spec section 5.
public enum MusterRequestLimits {
    /// `server ... --plan` and `--yes` carry at most this many bytes.
    public static let approvalAndPlanBytes = 4_096
    /// `muster trust-list chain --yes` carries at most this many bytes.
    public static let chainBytes = 65_536
    /// A chain holds 1 to 32 entries.
    public static let maximumChainEntries = 32
}

enum MusterRequestDocument {
    static let protocolName = "muster-helper/1"

    static func requireProtocol(_ value: CanonicalValue, keys: Set<String>) throws -> [String: CanonicalValue] {
        var expected = keys
        expected.insert("protocol")
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys(expected).map { ($0.key, $0.value) }
        )
        let protocolName = try members["protocol"]!.requireString()
        guard protocolName == Self.protocolName else { throw ApprovalParseError.unknownProtocol }
        return members
    }
}

/// `{"protocol":"muster-helper/1","job":{"jobId","jobNonce","deviceId"}}`
/// (spec section 5).
public struct PlanRequestDocument: Equatable, Sendable {

    public let job: MusterJob

    public init(job: MusterJob) {
        self.job = job
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "job", value: job.toCanonicalValue()),
            .init(key: "protocol", value: .string(MusterRequestDocument.protocolName)),
        ])
    }

    public func encodedBytes() throws -> [UInt8] {
        try toCanonicalValue().canonicalBytes()
    }

    public static func parse(_ value: CanonicalValue) throws -> PlanRequestDocument {
        let members = try MusterRequestDocument.requireProtocol(value, keys: ["job"])
        return PlanRequestDocument(job: try MusterJob.parse(members["job"]!))
    }

    public static func parse(_ bytes: [UInt8]) throws -> PlanRequestDocument {
        try parse(try CanonicalParser.parse(bytes))
    }
}

/// `{"protocol":"muster-helper/1"}` (spec section 5).
public struct CurrentTrustRequestDocument: Equatable, Sendable {

    public init() {}

    public func toCanonicalValue() -> CanonicalValue {
        .object([.init(key: "protocol", value: .string(MusterRequestDocument.protocolName))])
    }

    public func encodedBytes() throws -> [UInt8] {
        try toCanonicalValue().canonicalBytes()
    }

    public static func parse(_ value: CanonicalValue) throws -> CurrentTrustRequestDocument {
        _ = try MusterRequestDocument.requireProtocol(value, keys: [])
        return CurrentTrustRequestDocument()
    }

    public static func parse(_ bytes: [UInt8]) throws -> CurrentTrustRequestDocument {
        try parse(try CanonicalParser.parse(bytes))
    }
}

/// `{"protocol":"muster-helper/1","chain":[signed list, ...]}`, ascending, 1 to 32
/// entries (spec sections 5 and 8). Every entry is parsed fully and strictly, so one
/// malformed entry makes the whole request `bad_input` wherever it stands.
public struct ChainRequestDocument: Equatable, Sendable {

    public let chain: [SignedTrustList]

    public init(chain: [SignedTrustList]) throws {
        guard chain.count >= 1, chain.count <= MusterRequestLimits.maximumChainEntries else {
            throw TrustListParseError.wrongShape
        }
        self.chain = chain
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "chain", value: .array(chain.map { $0.toCanonicalValue() })),
            .init(key: "protocol", value: .string(MusterRequestDocument.protocolName)),
        ])
    }

    public func encodedBytes() throws -> [UInt8] {
        let bytes = try toCanonicalValue().canonicalBytes()
        guard bytes.count <= MusterRequestLimits.chainBytes else {
            throw TrustListParseError.wrongShape
        }
        return bytes
    }

    public static func parse(_ value: CanonicalValue) throws -> ChainRequestDocument {
        let members = try MusterRequestDocument.requireProtocol(value, keys: ["chain"])
        let entries = try members["chain"]!.requireArray().map { try SignedTrustList.parse($0) }
        return try ChainRequestDocument(chain: entries)
    }

    public static func parse(_ bytes: [UInt8]) throws -> ChainRequestDocument {
        try parse(try CanonicalParser.parse(bytes))
    }
}
