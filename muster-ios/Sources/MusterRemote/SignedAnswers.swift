import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - Signed answers (spec section 13)

public enum SignedAnswerKind: String, Sendable {
    case plan
    case result
    case refusal
    case ack
}

/// The canonical plan objects the phone renders Plan Review from (spec section 13).
public enum CanonicalPlan: Equatable, Sendable {

    case ops(OpsPlan)
    case resource(ResourcePlan)

    public struct OpsPlan: Equatable, Sendable {
        public let scope: String
        public let action: String
        public let target: String
        /// Every command is an argv; numbers in an argv are strings.
        public let commands: [[String]]
        public let auditTarget: String
    }

    public struct ResourcePlan: Equatable, Sendable {
        public let field: String
        /// The saved policy's `before` and `after`, opaque canonical values.
        public let old: CanonicalValue
        public let new: CanonicalValue
        public let revision: String
        public let auditTarget: String
    }

    public func toCanonicalValue() -> CanonicalValue {
        switch self {
        case .ops(let plan):
            return .object([
                .init(key: "action", value: .string(plan.action)),
                .init(key: "auditTarget", value: .string(plan.auditTarget)),
                .init(
                    key: "commands",
                    value: .array(plan.commands.map { .array($0.map { .string($0) }) })
                ),
                .init(key: "contract", value: .string(Self.opsContract)),
                .init(key: "scope", value: .string(plan.scope)),
                .init(key: "target", value: .string(plan.target)),
            ])
        case .resource(let plan):
            return .object([
                .init(key: "auditTarget", value: .string(plan.auditTarget)),
                .init(key: "contract", value: .string(Self.resourceContract)),
                .init(key: "field", value: .string(plan.field)),
                .init(key: "new", value: plan.new),
                .init(key: "old", value: plan.old),
                .init(key: "revision", value: .string(plan.revision)),
            ])
        }
    }

    public static let opsContract = "fleet-ops-plan/1"
    public static let resourceContract = "fleet-resource-plan/1"

    /// Parses a plan and requires it to be exactly one of the canonical plan
    /// objects, so re-encoding gives back the same bytes.
    public static func parse(_ value: CanonicalValue) throws -> CanonicalPlan {
        let members = try value.requireObject()
        let keys = Set(members.map(\.key))
        // Reject duplicate keys before any dictionary is built from the
        // members, so a malformed object is refused instead of trapping.
        guard members.count == keys.count else { throw PlanCheckError.unknownPlanContract }
        if keys == ["action", "auditTarget", "commands", "contract", "scope", "target"] {
            let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
            guard try map["contract"]!.requireString() == opsContract else { throw PlanCheckError.unknownPlanContract }
            var commands = [[String]]()
            for command in try map["commands"]!.requireArray() {
                commands.append(try command.requireArray().map { try $0.requireString() })
            }
            return .ops(OpsPlan(
                scope: try map["scope"]!.requireString(),
                action: try map["action"]!.requireString(),
                target: try map["target"]!.requireString(),
                commands: commands,
                auditTarget: try map["auditTarget"]!.requireString()
            ))
        }
        if keys == ["auditTarget", "contract", "field", "new", "old", "revision"] {
            let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
            guard try map["contract"]!.requireString() == resourceContract else { throw PlanCheckError.unknownPlanContract }
            return .resource(ResourcePlan(
                field: try map["field"]!.requireString(),
                old: map["old"]!,
                new: map["new"]!,
                revision: try map["revision"]!.requireString(),
                auditTarget: try map["auditTarget"]!.requireString()
            ))
        }
        throw PlanCheckError.unknownPlanContract
    }
}

public enum PlanCheckError: Error, Equatable {
    case signatureInvalid
    case claimedMismatch
    case fieldMismatch
    case planHashMismatch
    case planNotCanonical
    case unknownPlanContract
    case wrongKind
    case unknownDevice
}

// MARK: - Answer bodies

/// A signed plan body (spec section 13).
public struct SignedPlanBody: Equatable, Sendable {
    public static let contract = "muster-signed-plan/1"

    public let claimed: MusterJob
    public let host: String
    public let action: String
    public let target: String
    /// The canonical plan bytes as a string.
    public let plan: String
    public let planSHA256: String
    public let helperTrustListVersion: Int64?
    public let issuedAt: SpecTime

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "action", value: .string(action)),
            .init(key: "claimed", value: claimed.toCanonicalValue()),
            .init(key: "contract", value: .string(Self.contract)),
            .init(key: "helperTrustListVersion", value: helperTrustListVersion.map { .int($0) } ?? .null),
            .init(key: "host", value: .string(host)),
            .init(key: "issuedAt", value: .string(issuedAt.text)),
            .init(key: "plan", value: .string(plan)),
            .init(key: "planSHA256", value: .string(planSHA256)),
            .init(key: "target", value: .string(target)),
        ])
    }

    public static func parse(_ value: CanonicalValue) throws -> SignedPlanBody {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys([
                "action", "claimed", "contract", "helperTrustListVersion", "host",
                "issuedAt", "plan", "planSHA256", "target",
            ]).map { ($0.key, $0.value) }
        )
        let contract = try members["contract"]!.requireString()
        guard contract == Self.contract else { throw PlanCheckError.wrongKind }
        let issuedAtText = try members["issuedAt"]!.requireString()
        guard let issuedAt = SpecTime(text: issuedAtText) else { throw PlanCheckError.wrongKind }
        return SignedPlanBody(
            claimed: try MusterJob.parse(members["claimed"]!),
            host: try members["host"]!.requireString(),
            action: try members["action"]!.requireString(),
            target: try members["target"]!.requireString(),
            plan: try members["plan"]!.requireString(),
            planSHA256: try members["planSHA256"]!.requireString(),
            helperTrustListVersion: try optionalInt(members["helperTrustListVersion"]!),
            issuedAt: issuedAt
        )
    }
}

private func optionalInt(_ value: CanonicalValue) throws -> Int64? {
    value.isNull() ? nil : try value.requireInt()
}

private func optionalString(_ value: CanonicalValue) throws -> String? {
    value.isNull() ? nil : try value.requireString()
}

/// A signed result body (spec section 13). For a run, the job, both nonces, the
/// device and the plan hash name the one approval this answers; for a read, the job
/// identity sits under `claimed` and `approvalNonce` is absent.
public struct SignedResultBody: Equatable, Sendable {
    public static let contract = "muster-signed-result/1"

    public enum Identification: Equatable, Sendable {
        case approval(
            jobId: String,
            jobNonce: String,
            approvalNonce: String,
            deviceId: String,
            planSHA256: String
        )
        case read(claimed: MusterJob)
    }

    public let identification: Identification
    public let host: String
    public let action: String
    public let target: String
    public let outcome: String
    public let detail: String
    public let outputB64: String?
    public let auditId: String?
    public let helperTrustListVersion: Int64?
    public let finishedAt: SpecTime

    public var typedOutcome: MusterOutcome? {
        MusterOutcome(rawValue: outcome)
    }

    public func toCanonicalValue() -> CanonicalValue {
        var members = [CanonicalMember]()
        members.append(.init(key: "action", value: .string(action)))
        switch identification {
        case .approval(let jobId, let jobNonce, let approvalNonce, let deviceId, let planSHA256):
            members.append(.init(key: "approvalNonce", value: .string(approvalNonce)))
            members.append(.init(key: "auditId", value: auditId.map { .string($0) } ?? .null))
            members.append(.init(key: "contract", value: .string(Self.contract)))
            members.append(.init(key: "detail", value: .string(detail)))
            members.append(.init(key: "deviceId", value: .string(deviceId)))
            members.append(.init(key: "finishedAt", value: .string(finishedAt.text)))
            members.append(.init(key: "helperTrustListVersion", value: helperTrustListVersion.map { .int($0) } ?? .null))
            members.append(.init(key: "host", value: .string(host)))
            members.append(.init(key: "jobId", value: .string(jobId)))
            members.append(.init(key: "jobNonce", value: .string(jobNonce)))
            members.append(.init(key: "outcome", value: .string(outcome)))
            members.append(.init(key: "outputB64", value: outputB64.map { .string($0) } ?? .null))
            members.append(.init(key: "planSHA256", value: .string(planSHA256)))
            members.append(.init(key: "target", value: .string(target)))
        case .read(let claimed):
            members.append(.init(key: "auditId", value: auditId.map { .string($0) } ?? .null))
            members.append(.init(key: "claimed", value: claimed.toCanonicalValue()))
            members.append(.init(key: "contract", value: .string(Self.contract)))
            members.append(.init(key: "detail", value: .string(detail)))
            members.append(.init(key: "finishedAt", value: .string(finishedAt.text)))
            members.append(.init(key: "helperTrustListVersion", value: helperTrustListVersion.map { .int($0) } ?? .null))
            members.append(.init(key: "host", value: .string(host)))
            members.append(.init(key: "outcome", value: .string(outcome)))
            members.append(.init(key: "outputB64", value: outputB64.map { .string($0) } ?? .null))
            members.append(.init(key: "planSHA256", value: .null))
            members.append(.init(key: "target", value: .string(target)))
        }
        return .object(members)
    }

    public static func parse(_ value: CanonicalValue) throws -> SignedResultBody {
        let members = try value.requireObject()
        let keys = Set(members.map(\.key))
        // Validate the exact shape, rejecting duplicate keys, before any
        // member is read, so a malformed object cannot trap on a force unwrap.
        guard members.count == keys.count else { throw PlanCheckError.wrongKind }
        let expected: Set<String>
        if keys.contains("approvalNonce") {
            expected = [
                "action", "approvalNonce", "auditId", "contract", "detail", "deviceId",
                "finishedAt", "helperTrustListVersion", "host", "jobId", "jobNonce",
                "outcome", "outputB64", "planSHA256", "target",
            ]
        } else {
            expected = [
                "action", "auditId", "claimed", "contract", "detail", "finishedAt",
                "helperTrustListVersion", "host", "outcome", "outputB64", "planSHA256", "target",
            ]
        }
        guard keys == expected else { throw PlanCheckError.wrongKind }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let contract = map["contract"], try contract.requireString() == Self.contract else {
            throw PlanCheckError.wrongKind
        }
        let host = try map["host"]!.requireString()
        let action = try map["action"]!.requireString()
        let target = try map["target"]!.requireString()
        let outcome = try map["outcome"]!.requireString()
        let detail = try map["detail"]!.requireString()
        let outputB64 = try optionalString(map["outputB64"]!)
        let auditId = try optionalString(map["auditId"]!)
        let helperTrustListVersion = try optionalInt(map["helperTrustListVersion"]!)
        let finishedAtText = try map["finishedAt"]!.requireString()
        guard let finishedAt = SpecTime(text: finishedAtText) else { throw PlanCheckError.wrongKind }

        let identification: Identification
        if keys.contains("approvalNonce") {
            let planSHA256 = try map["planSHA256"]!.requireString()
            let jobId = try map["jobId"]!.requireString()
            let jobNonce = try map["jobNonce"]!.requireString()
            let approvalNonce = try map["approvalNonce"]!.requireString()
            let deviceId = try map["deviceId"]!.requireString()
            // The five identifiers must match the section 6 patterns, as
            // `MusterJob.parse` enforces for `claimed`: an unvalidated value
            // would reach the app as a trusted identifier.
            guard ApprovalField.isJobId(jobId),
                  ApprovalField.isLowercaseHex(jobNonce, length: 32),
                  ApprovalField.isLowercaseHex(approvalNonce, length: 32),
                  ApprovalField.isLowercaseHex(planSHA256, length: 64),
                  (try? TrustListDevice.validateDeviceId(deviceId)) != nil
            else { throw PlanCheckError.wrongKind }
            identification = .approval(
                jobId: jobId,
                jobNonce: jobNonce,
                approvalNonce: approvalNonce,
                deviceId: deviceId,
                planSHA256: planSHA256
            )
        } else {
            guard map["planSHA256"]!.isNull() else { throw PlanCheckError.wrongKind }
            identification = .read(claimed: try MusterJob.parse(map["claimed"]!))
        }
        return SignedResultBody(
            identification: identification,
            host: host,
            action: action,
            target: target,
            outcome: outcome,
            detail: detail,
            outputB64: outputB64,
            auditId: auditId,
            helperTrustListVersion: helperTrustListVersion,
            finishedAt: finishedAt
        )
    }
}

/// The job fields a refusal carries. A refusal names fields as verified only after
/// the approval's signature has checked (Y5); otherwise only those that passed their
/// parse pattern travel under `claimed`, which is empty for a refusal before P3.
public struct RefusalClaimedFields: Equatable, Sendable {

    public let jobId: String?
    public let jobNonce: String?
    public let approvalNonce: String?
    public let deviceId: String?
    public let host: String?
    public let action: String?
    public let target: String?
    public let planSHA256: String?

    public init(
        jobId: String? = nil,
        jobNonce: String? = nil,
        approvalNonce: String? = nil,
        deviceId: String? = nil,
        host: String? = nil,
        action: String? = nil,
        target: String? = nil,
        planSHA256: String? = nil
    ) {
        self.jobId = jobId
        self.jobNonce = jobNonce
        self.approvalNonce = approvalNonce
        self.deviceId = deviceId
        self.host = host
        self.action = action
        self.target = target
        self.planSHA256 = planSHA256
    }

    public var isEmpty: Bool {
        self == RefusalClaimedFields()
    }

    func toCanonicalValue() -> CanonicalValue {
        var members = [CanonicalMember]()
        if let action { members.append(.init(key: "action", value: .string(action))) }
        if let approvalNonce { members.append(.init(key: "approvalNonce", value: .string(approvalNonce))) }
        if let deviceId { members.append(.init(key: "deviceId", value: .string(deviceId))) }
        if let host { members.append(.init(key: "host", value: .string(host))) }
        if let jobId { members.append(.init(key: "jobId", value: .string(jobId))) }
        if let jobNonce { members.append(.init(key: "jobNonce", value: .string(jobNonce))) }
        if let planSHA256 { members.append(.init(key: "planSHA256", value: .string(planSHA256))) }
        if let target { members.append(.init(key: "target", value: .string(target))) }
        return .object(members)
    }

    static func parse(_ value: CanonicalValue) throws -> RefusalClaimedFields {
        let members = try value.requireObject()
        let known: Set<String> = [
            "jobId", "jobNonce", "approvalNonce", "deviceId", "host", "action", "target", "planSHA256",
        ]
        for key in members.map(\.key) {
            guard known.contains(key) else { throw PlanCheckError.wrongKind }
        }
        // Reject duplicate keys before the dictionary is built, so a
        // malformed object is refused instead of trapping.
        guard Set(members.map(\.key)).count == members.count else { throw PlanCheckError.wrongKind }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        return RefusalClaimedFields(
            jobId: try optionalStringMember(map, "jobId"),
            jobNonce: try optionalStringMember(map, "jobNonce"),
            approvalNonce: try optionalStringMember(map, "approvalNonce"),
            deviceId: try optionalStringMember(map, "deviceId"),
            host: try optionalStringMember(map, "host"),
            action: try optionalStringMember(map, "action"),
            target: try optionalStringMember(map, "target"),
            planSHA256: try optionalStringMember(map, "planSHA256")
        )
    }
}

private func optionalStringMember(_ map: [String: CanonicalValue], _ key: String) throws -> String? {
    try map[key].map { try $0.requireString() } ?? nil
}

/// The refused entry a chain refusal names (spec section 13). `final` is always
/// `false` until section 17A is settled.
public struct ChainRefusalEntry: Equatable, Sendable {
    public let version: Int64
    public let entrySHA256: String
    public let final: Bool

    public init(version: Int64, entrySHA256: String, final: Bool) {
        self.version = version
        self.entrySHA256 = entrySHA256
        self.final = final
    }

    func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "entrySHA256", value: .string(entrySHA256)),
            .init(key: "final", value: .bool(final)),
            .init(key: "version", value: .int(version)),
        ])
    }

    static func parse(_ value: CanonicalValue) throws -> ChainRefusalEntry {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys(["entrySHA256", "final", "version"])
                .map { ($0.key, $0.value) }
        )
        return ChainRefusalEntry(
            version: try members["version"]!.requireInt(),
            entrySHA256: try members["entrySHA256"]!.requireString(),
            final: try members["final"]!.requireBool()
        )
    }
}

/// A signed refusal body (spec section 13). Three shapes: a refusal of an approval
/// or a plan (with `claimed` or, from Y5 on, the verified fields), and a chain
/// refusal (with `chain`, no `claimed`). The one unsigned answer, `helper_key_missing`,
/// carries only the contract and the code.
public struct SignedRefusalBody: Equatable, Sendable {
    public static let contract = "muster-signed-refusal/1"

    public enum Identification: Equatable, Sendable {
        /// From Y5 on: every field verified.
        case verified(
            jobId: String,
            jobNonce: String,
            approvalNonce: String,
            deviceId: String,
            host: String,
            action: String,
            target: String,
            planSHA256: String
        )
        /// Before Y5: only the fields that passed their parse pattern.
        case claimed(RefusalClaimedFields)
    }

    public enum Shape: Equatable, Sendable {
        case refusal(identification: Identification, helperTrustListVersion: Int64?, refusedAt: SpecTime)
        case chain(entry: ChainRefusalEntry?, helperTrustListVersion: Int64?, refusedAt: SpecTime)
        /// `{"contract","errorCode"}` only: the unsigned `helper_key_missing`.
        case unsignedHelperKeyMissing
    }

    public let errorCode: String
    public let reason: String?
    public let shape: Shape

    public var typedErrorCode: MusterErrorCode? {
        MusterErrorCode(rawValue: errorCode)
    }

    public var typedReason: String? {
        reason
    }

    public var verified: Bool {
        if case .refusal(let identification, _, _) = shape,
           case .verified = identification {
            return true
        }
        return false
    }

    public init(errorCode: String, reason: String?, shape: Shape) {
        self.errorCode = errorCode
        self.reason = reason
        self.shape = shape
    }

    public func toCanonicalValue() -> CanonicalValue {
        switch shape {
        case .unsignedHelperKeyMissing:
            return .object([
                .init(key: "contract", value: .string(Self.contract)),
                .init(key: "errorCode", value: .string(errorCode)),
            ])
        case .refusal(let identification, let helperTrustListVersion, let refusedAt):
            var members = [CanonicalMember]()
            switch identification {
            case .verified(let jobId, let jobNonce, let approvalNonce, let deviceId, let host, let action, let target, let planSHA256):
                members.append(.init(key: "action", value: .string(action)))
                members.append(.init(key: "approvalNonce", value: .string(approvalNonce)))
                members.append(.init(key: "contract", value: .string(Self.contract)))
                members.append(.init(key: "deviceId", value: .string(deviceId)))
                members.append(.init(key: "errorCode", value: .string(errorCode)))
                members.append(.init(key: "helperTrustListVersion", value: helperTrustListVersion.map { .int($0) } ?? .null))
                members.append(.init(key: "host", value: .string(host)))
                members.append(.init(key: "jobId", value: .string(jobId)))
                members.append(.init(key: "jobNonce", value: .string(jobNonce)))
                members.append(.init(key: "planSHA256", value: .string(planSHA256)))
                members.append(.init(key: "reason", value: reason.map { .string($0) } ?? .null))
                members.append(.init(key: "refusedAt", value: .string(refusedAt.text)))
                members.append(.init(key: "target", value: .string(target)))
                members.append(.init(key: "verified", value: .bool(true)))
            case .claimed(let claimed):
                members.append(.init(key: "claimed", value: claimed.toCanonicalValue()))
                members.append(.init(key: "contract", value: .string(Self.contract)))
                members.append(.init(key: "errorCode", value: .string(errorCode)))
                members.append(.init(key: "helperTrustListVersion", value: helperTrustListVersion.map { .int($0) } ?? .null))
                members.append(.init(key: "reason", value: reason.map { .string($0) } ?? .null))
                members.append(.init(key: "refusedAt", value: .string(refusedAt.text)))
                members.append(.init(key: "verified", value: .bool(false)))
            }
            return .object(members)
        case .chain(let entry, let helperTrustListVersion, let refusedAt):
            return .object([
                .init(key: "chain", value: entry.map { $0.toCanonicalValue() } ?? .null),
                .init(key: "contract", value: .string(Self.contract)),
                .init(key: "errorCode", value: .string(errorCode)),
                .init(key: "helperTrustListVersion", value: helperTrustListVersion.map { .int($0) } ?? .null),
                .init(key: "reason", value: reason.map { .string($0) } ?? .null),
                .init(key: "refusedAt", value: .string(refusedAt.text)),
                .init(key: "verified", value: .bool(false)),
            ])
        }
    }

    public static func parse(_ value: CanonicalValue) throws -> SignedRefusalBody {
        let members = try value.requireObject()
        let keys = Set(members.map(\.key))
        // Validate the exact shape, rejecting duplicate keys, before any
        // member is read, so a malformed object cannot trap on a force unwrap.
        guard members.count == keys.count else { throw PlanCheckError.wrongKind }
        let isUnsigned = keys == ["contract", "errorCode"]
        let expected: Set<String>
        if isUnsigned {
            expected = ["contract", "errorCode"]
        } else if keys.contains("chain") {
            expected = [
                "chain", "contract", "errorCode", "helperTrustListVersion", "reason", "refusedAt", "verified",
            ]
        } else if keys.contains("claimed") {
            expected = [
                "claimed", "contract", "errorCode", "helperTrustListVersion", "reason", "refusedAt", "verified",
            ]
        } else {
            expected = [
                "action", "approvalNonce", "contract", "deviceId", "errorCode",
                "helperTrustListVersion", "host", "jobId", "jobNonce", "planSHA256",
                "reason", "refusedAt", "target", "verified",
            ]
        }
        guard keys == expected else { throw PlanCheckError.wrongKind }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let contract = map["contract"], try contract.requireString() == Self.contract else {
            throw PlanCheckError.wrongKind
        }
        let errorCode = try map["errorCode"]!.requireString()

        // The one unsigned answer, which must carry `helper_key_missing`.
        if isUnsigned {
            guard errorCode == "helper_key_missing" else { throw PlanCheckError.wrongKind }
            return SignedRefusalBody(errorCode: errorCode, reason: nil, shape: .unsignedHelperKeyMissing)
        }

        let reason = try optionalString(map["reason"] ?? .null)
        let helperTrustListVersion = try optionalInt(map["helperTrustListVersion"] ?? .null)
        let refusedAtText = try (map["refusedAt"].map { try $0.requireString() }) ?? ""
        guard let refusedAt = SpecTime(text: refusedAtText) else { throw PlanCheckError.wrongKind }

        if keys.contains("chain") {
            // Chain refusal: no `claimed`, `verified` false, `chain` null or an entry.
            guard try map["verified"]!.requireBool() == false else { throw PlanCheckError.wrongKind }
            let entry = map["chain"]!.isNull() ? nil : try ChainRefusalEntry.parse(map["chain"]!)
            return SignedRefusalBody(errorCode: errorCode, reason: reason, shape: .chain(
                entry: entry,
                helperTrustListVersion: helperTrustListVersion,
                refusedAt: refusedAt
            ))
        }

        if keys.contains("claimed") {
            // Unverified: claimed holds only the fields that passed their pattern.
            guard try map["verified"]!.requireBool() == false else { throw PlanCheckError.wrongKind }
            let claimed = try RefusalClaimedFields.parse(map["claimed"]!)
            return SignedRefusalBody(errorCode: errorCode, reason: reason, shape: .refusal(
                identification: .claimed(claimed),
                helperTrustListVersion: helperTrustListVersion,
                refusedAt: refusedAt
            ))
        }

        // Verified refusal: every field top level, `verified` true.
        guard try map["verified"]!.requireBool() == true else { throw PlanCheckError.wrongKind }
        let jobId = try map["jobId"]!.requireString()
        let jobNonce = try map["jobNonce"]!.requireString()
        let approvalNonce = try map["approvalNonce"]!.requireString()
        let deviceId = try map["deviceId"]!.requireString()
        let planSHA256 = try map["planSHA256"]!.requireString()
        // Same section 6 identifier patterns as the approval shape above.
        guard ApprovalField.isJobId(jobId),
              ApprovalField.isLowercaseHex(jobNonce, length: 32),
              ApprovalField.isLowercaseHex(approvalNonce, length: 32),
              ApprovalField.isLowercaseHex(planSHA256, length: 64),
              (try? TrustListDevice.validateDeviceId(deviceId)) != nil
        else { throw PlanCheckError.wrongKind }
        return SignedRefusalBody(errorCode: errorCode, reason: reason, shape: .refusal(
            identification: .verified(
                jobId: jobId,
                jobNonce: jobNonce,
                approvalNonce: approvalNonce,
                deviceId: deviceId,
                host: try map["host"]!.requireString(),
                action: try map["action"]!.requireString(),
                target: try map["target"]!.requireString(),
                planSHA256: planSHA256
            ),
            helperTrustListVersion: helperTrustListVersion,
            refusedAt: refusedAt
        ))
    }
}

/// A signed acknowledgement body (spec section 13). `finalRefusals` is always empty
/// until section 17A is settled; every verifier branches on a null
/// `helperTrustListVersion` first, and a null version means only that nothing is
/// held, so the other fields carry no information.
public struct SignedAckBody: Equatable, Sendable {
    public static let contract = "muster-signed-ack/1"

    public let helperTrustListVersion: Int64?
    public let closed: Bool
    public let signedByCurrentKey: Bool
    public let trustListSHA256: String?
    public let finalRefusals: [ChainRefusalEntry]
    public let at: SpecTime

    public init(
        helperTrustListVersion: Int64?,
        closed: Bool,
        signedByCurrentKey: Bool,
        trustListSHA256: String?,
        finalRefusals: [ChainRefusalEntry] = [],
        at: SpecTime
    ) {
        self.helperTrustListVersion = helperTrustListVersion
        self.closed = closed
        self.signedByCurrentKey = signedByCurrentKey
        self.trustListSHA256 = trustListSHA256
        self.finalRefusals = finalRefusals
        self.at = at
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "at", value: .string(at.text)),
            .init(key: "closed", value: .bool(closed)),
            .init(key: "contract", value: .string(Self.contract)),
            .init(key: "finalRefusals", value: .array(finalRefusals.map { $0.toCanonicalValue() })),
            .init(key: "helperTrustListVersion", value: helperTrustListVersion.map { .int($0) } ?? .null),
            .init(key: "signedByCurrentKey", value: .bool(signedByCurrentKey)),
            .init(key: "trustListSHA256", value: trustListSHA256.map { .string($0) } ?? .null),
        ])
    }

    public static func parse(_ value: CanonicalValue) throws -> SignedAckBody {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys([
                "at", "closed", "contract", "finalRefusals", "helperTrustListVersion",
                "signedByCurrentKey", "trustListSHA256",
            ]).map { ($0.key, $0.value) }
        )
        guard try members["contract"]!.requireString() == Self.contract else { throw PlanCheckError.wrongKind }
        let atText = try members["at"]!.requireString()
        guard let at = SpecTime(text: atText) else { throw PlanCheckError.wrongKind }
        let finalRefusals = try members["finalRefusals"]!.requireArray().map { try ChainRefusalEntry.parse($0) }
        return SignedAckBody(
            helperTrustListVersion: try optionalInt(members["helperTrustListVersion"]!),
            closed: try members["closed"]!.requireBool(),
            signedByCurrentKey: try members["signedByCurrentKey"]!.requireBool(),
            trustListSHA256: try optionalString(members["trustListSHA256"]!),
            finalRefusals: finalRefusals,
            at: at
        )
    }
}

/// A signed answer body.
public enum SignedAnswerBody: Equatable, Sendable {
    case plan(SignedPlanBody)
    case result(SignedResultBody)
    case refusal(SignedRefusalBody)
    case ack(SignedAckBody)
}

/// `{"protocol":"muster-helper/1","kind","body","keyId","signature"}` (spec section
/// 13). Without the helper key the only answer is the unsigned
/// `helper_key_missing` refusal, whose `keyId` and `signature` are null; every
/// verifier treats it as unauthenticated.
public struct SignedAnswer: Equatable, Sendable {

    public static let protocolName = "muster-helper/1"

    public let kind: SignedAnswerKind
    public let body: SignedAnswerBody
    public let keyId: String?
    public let signature: String?

    public init(body: SignedAnswerBody, keyId: String?, signature: String?) throws {
        switch body {
        case .plan: self.kind = .plan
        case .result: self.kind = .result
        case .refusal: self.kind = .refusal
        case .ack: self.kind = .ack
        }
        if let keyId {
            let bytes = Array(keyId.utf8)
            guard bytes.count == 16, bytes.allSatisfy({ byte in
                (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                    || (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "f"))
            }) else {
                throw PlanCheckError.wrongKind
            }
        }
        if let signature, !signature.isEmpty {
            guard ApprovalField.isSignatureForm(signature) else { throw PlanCheckError.wrongKind }
        }
        self.body = body
        self.keyId = keyId
        self.signature = signature
    }

    public func toCanonicalValue() -> CanonicalValue {
        let bodyValue: CanonicalValue
        switch body {
        case .plan(let body): bodyValue = body.toCanonicalValue()
        case .result(let body): bodyValue = body.toCanonicalValue()
        case .refusal(let body): bodyValue = body.toCanonicalValue()
        case .ack(let body): bodyValue = body.toCanonicalValue()
        }
        return .object([
            .init(key: "body", value: bodyValue),
            .init(key: "keyId", value: keyId.map { .string($0) } ?? .null),
            .init(key: "kind", value: .string(kind.rawValue)),
            .init(key: "protocol", value: .string(Self.protocolName)),
            .init(key: "signature", value: signature.map { .string($0) } ?? .null),
        ])
    }

    public func encodedBytes() throws -> [UInt8] {
        try toCanonicalValue().canonicalBytes()
    }

    public static func parse(_ value: CanonicalValue) throws -> SignedAnswer {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys(["body", "keyId", "kind", "protocol", "signature"])
                .map { ($0.key, $0.value) }
        )
        let protocolName = try members["protocol"]!.requireString()
        guard protocolName == Self.protocolName else { throw PlanCheckError.wrongKind }
        let kindText = try members["kind"]!.requireString()
        guard let kind = SignedAnswerKind(rawValue: kindText) else { throw PlanCheckError.wrongKind }
        let bodyValue = members["body"]!
        let body: SignedAnswerBody
        switch kind {
        case .plan:
            body = .plan(try SignedPlanBody.parse(bodyValue))
        case .result:
            body = .result(try SignedResultBody.parse(bodyValue))
        case .refusal:
            body = .refusal(try SignedRefusalBody.parse(bodyValue))
        case .ack:
            body = .ack(try SignedAckBody.parse(bodyValue))
        }
        let keyId = try optionalString(members["keyId"]!)
        let signature = try optionalString(members["signature"]!)
        return try SignedAnswer(body: body, keyId: keyId, signature: signature)
    }

    public static func parse(_ bytes: [UInt8]) throws -> SignedAnswer {
        try parse(try CanonicalParser.parse(bytes))
    }

    /// The bytes this answer is signed over: the kind's prefix, then the canonical
    /// body bytes (spec section 2).
    public func signedBytes() throws -> [UInt8] {
        let prefix: [UInt8]
        switch kind {
        case .plan: prefix = MusterMessagePrefix.signedPlan
        case .result: prefix = MusterMessagePrefix.signedResult
        case .refusal: prefix = MusterMessagePrefix.signedRefusal
        case .ack: prefix = MusterMessagePrefix.signedAck
        }
        var bytes: [UInt8]
        switch body {
        case .plan(let body): bytes = try body.toCanonicalValue().canonicalBytes()
        case .result(let body): bytes = try body.toCanonicalValue().canonicalBytes()
        case .refusal(let body): bytes = try body.toCanonicalValue().canonicalBytes()
        case .ack(let body): bytes = try body.toCanonicalValue().canonicalBytes()
        }
        return prefix + bytes
    }

    /// SHA-256 of the canonical body bytes.
    public func bodySHA256Hex() throws -> String {
        let bytes: [UInt8]
        switch body {
        case .plan(let body): bytes = try body.toCanonicalValue().canonicalBytes()
        case .result(let body): bytes = try body.toCanonicalValue().canonicalBytes()
        case .refusal(let body): bytes = try body.toCanonicalValue().canonicalBytes()
        case .ack(let body): bytes = try body.toCanonicalValue().canonicalBytes()
        }
        return Hex.encode(Array(SHA256.hash(data: Data(bytes))))
    }

    /// Verifies the signature with a candidate helper key (strict decode first).
    public func verifies(with key: P256PublicKeySPKI) -> Bool {
        guard let signature else { return false }
        let signed: [UInt8]
        do {
            signed = try signedBytes()
        } catch {
            return false
        }
        return P256Verifier.verify(signatureBase64url: signature, key: key, over: signed)
    }
}

// MARK: - The phone's plan check (spec section 13)

/// The phone's plan check before Plan Review: the signature with the applied list's
/// `serverHelper` key, the claimed job, the host, action and target, the plan hash,
/// and the plan's own canonical bytes. Any failure means no Plan Review, and the job
/// shows as refused by the phone.
public struct PlanChecker: Sendable {

    public init() {}

    public func check(
        _ answer: SignedAnswer,
        job: MusterJob,
        host: String,
        action: String,
        target: String,
        helperKey: P256PublicKeySPKI
    ) throws -> CanonicalPlan {
        guard case .plan(let body) = answer.body else { throw PlanCheckError.wrongKind }
        guard answer.kind == .plan else { throw PlanCheckError.wrongKind }
        guard answer.verifies(with: helperKey) else { throw PlanCheckError.signatureInvalid }
        guard body.claimed == job else { throw PlanCheckError.claimedMismatch }
        guard body.host == host, body.action == action, body.target == target else {
            throw PlanCheckError.fieldMismatch
        }
        let planBytes = Array(body.plan.utf8)
        guard Hex.encode(Array(SHA256.hash(data: Data(planBytes)))) == body.planSHA256 else {
            throw PlanCheckError.planHashMismatch
        }
        let planValue = try CanonicalParser.parse(planBytes)
        let plan = try CanonicalPlan.parse(planValue)
        guard try plan.toCanonicalValue().canonicalBytes() == planBytes else {
            throw PlanCheckError.planNotCanonical
        }
        return plan
    }
}
