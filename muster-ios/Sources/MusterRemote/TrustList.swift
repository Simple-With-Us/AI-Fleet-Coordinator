import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - The trust list (spec sections 5 and 8)

public enum TrustListParseError: Error, Equatable {
    case wrongShape
    case unknownKey(String)
    case missingKey(String)
    case badContract
    case badVersion
    case badHash(String)
    case badIssuedAt
    case badKey(String)
    case badClosed
    case badName
    case badDeviceId
    case badSignatureForm(String)
    case tooManyDevices
    case tooManyCountersignatures
    case entryTooLarge
    case nonPrintableString
}

/// A device entry of a trust list (spec section 8).
public struct TrustListDevice: Equatable, Sendable {
    public let deviceId: String
    public let name: String
    public let approvalKey: P256PublicKeySPKI
    public let requestKey: P256PublicKeySPKI
    public let readingKey: P256PublicKeySPKI
    public let notificationKey: P256PublicKeySPKI

    public static let maximumDevices = 64

    public init(
        deviceId: String,
        name: String,
        approvalKey: P256PublicKeySPKI,
        requestKey: P256PublicKeySPKI,
        readingKey: P256PublicKeySPKI,
        notificationKey: P256PublicKeySPKI
    ) throws {
        try Self.validateDeviceId(deviceId)
        try Self.validateName(name)
        self.deviceId = deviceId
        self.name = name
        self.approvalKey = approvalKey
        self.requestKey = requestKey
        self.readingKey = readingKey
        self.notificationKey = notificationKey
    }

    static func validateDeviceId(_ deviceId: String) throws {
        let bytes = Array(deviceId.utf8)
        guard bytes.count == 26 else { throw TrustListParseError.badDeviceId }
        guard deviceId.hasPrefix("d-") else { throw TrustListParseError.badDeviceId }
        for byte in bytes[2...] {
            guard (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                || (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "f")) else {
                throw TrustListParseError.badDeviceId
            }
        }
    }

    static func validateName(_ name: String) throws {
        let bytes = Array(name.utf8)
        guard bytes.count >= 1, bytes.count <= 40 else { throw TrustListParseError.badName }
        guard bytes.allSatisfy({ $0 >= 0x20 && $0 <= 0x7E }) else { throw TrustListParseError.badName }
    }

    func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "approvalKey", value: .string(approvalKey.base64url)),
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "name", value: .string(name)),
            .init(key: "notificationKey", value: .string(notificationKey.base64url)),
            .init(key: "readingKey", value: .string(readingKey.base64url)),
            .init(key: "requestKey", value: .string(requestKey.base64url)),
        ])
    }

    static func parse(_ value: CanonicalValue) throws -> TrustListDevice {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys([
                "deviceId", "name", "approvalKey", "requestKey", "readingKey", "notificationKey",
            ]).map { ($0.key, $0.value) }
        )
        let deviceId = try members["deviceId"]!.requireString()
        try validateDeviceId(deviceId)
        let name = try members["name"]!.requireString()
        try validateName(name)
        return try TrustListDevice(
            deviceId: deviceId,
            name: name,
            approvalKey: try parseKey(members["approvalKey"]!, field: "approvalKey"),
            requestKey: try parseKey(members["requestKey"]!, field: "requestKey"),
            readingKey: try parseKey(members["readingKey"]!, field: "readingKey"),
            notificationKey: try parseKey(members["notificationKey"]!, field: "notificationKey")
        )
    }

    static func parseKey(_ value: CanonicalValue, field: String) throws -> P256PublicKeySPKI {
        let text = try value.requireString()
        guard let key = try? P256PublicKeySPKI(base64url: text) else {
            throw TrustListParseError.badKey(field)
        }
        return key
    }
}

/// The seven `services` keys, each always present, each a key or `null`
/// (spec section 8).
public struct TrustListServices: Equatable, Sendable {

    public enum ServiceName: String, CaseIterable, Sendable {
        case macPublisher
        case macExecutor
        case macAgreement
        case serverPublisher
        case serverExecutor
        case serverExecutorAgreement
        case serverHelper
    }

    public let keys: [ServiceName: P256PublicKeySPKI?]

    public init(keys: [ServiceName: P256PublicKeySPKI?]) throws {
        guard keys.count == ServiceName.allCases.count else { throw TrustListParseError.wrongShape }
        self.keys = keys
    }

    public func key(_ name: ServiceName) -> P256PublicKeySPKI? {
        keys[name] ?? nil
    }

    /// A close or reopen may only keep or remove a service key; a normal change
    /// keeps this check for the two server keys (spec section 8).
    func serviceChanged(since previous: TrustListServices) -> Bool {
        for name in ServiceName.allCases {
            let previousKey = previous.key(name)
            let newKey = key(name)
            if let newKey {
                if newKey != previousKey { return true }
            }
        }
        return false
    }

    func toCanonicalValue() -> CanonicalValue {
        var members = [CanonicalMember]()
        for name in ServiceName.allCases.sorted(by: { $0.rawValue < $1.rawValue }) {
            let value: CanonicalValue = key(name).map { .string($0.base64url) } ?? .null
            members.append(.init(key: name.rawValue, value: value))
        }
        return .object(members)
    }

    static func parse(_ value: CanonicalValue) throws -> TrustListServices {
        let members = try value.objectWithExactKeys(Set(ServiceName.allCases.map(\.rawValue)))
        var keys = [ServiceName: P256PublicKeySPKI?]()
        for member in members {
            let name = ServiceName(rawValue: member.key)!
            if member.value.isNull() {
                // Store an entry whose value is nil; assigning plain nil would
                // remove the key, and every services key is always present.
                keys[name] = .some(nil)
            } else {
                keys[name] = .some(try TrustListDevice.parseKey(member.value, field: "services.\(member.key)"))
            }
        }
        return try TrustListServices(keys: keys)
    }
}

/// The body of a trust list (spec section 8).
public struct TrustListBody: Equatable, Sendable {

    public static let contract = "muster-trust-list/1"

    public let version: Int64
    public let previousSHA256: String?
    public let issuedAt: SpecTime
    public let ownerKey: P256PublicKeySPKI
    public let closed: Bool
    public let devices: [TrustListDevice]
    public let services: TrustListServices
    public let reopenTag: String?

    public init(
        version: Int64,
        previousSHA256: String?,
        issuedAt: SpecTime,
        ownerKey: P256PublicKeySPKI,
        closed: Bool,
        devices: [TrustListDevice],
        services: TrustListServices,
        reopenTag: String?
    ) throws {
        guard version >= 1 else { throw TrustListParseError.badVersion }
        if let hash = previousSHA256 {
            guard Self.isSixtyFourLowercaseHex(hash) else { throw TrustListParseError.badHash("previousSHA256") }
        }
        if let tag = reopenTag {
            guard Self.isSixtyFourLowercaseHex(tag) else { throw TrustListParseError.badHash("reopenTag") }
        }
        guard devices.count <= TrustListDevice.maximumDevices else { throw TrustListParseError.tooManyDevices }
        self.version = version
        self.previousSHA256 = previousSHA256
        self.issuedAt = issuedAt
        self.ownerKey = ownerKey
        self.closed = closed
        self.devices = devices
        self.services = services
        self.reopenTag = reopenTag
    }

    static func isSixtyFourLowercaseHex(_ text: String) -> Bool {
        let bytes = Array(text.utf8)
        guard bytes.count == 64 else { return false }
        return bytes.allSatisfy { byte in
            (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                || (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "f"))
        }
    }

    /// Bytes the owner signs before a trust list can be submitted.
    public func ownerSigningBytes() throws -> [UInt8] {
        try MusterMessagePrefix.trustList + toCanonicalValue().canonicalBytes()
    }

    func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "closed", value: .bool(closed)),
            .init(key: "contract", value: .string(Self.contract)),
            .init(key: "devices", value: .array(devices.map { $0.toCanonicalValue() })),
            .init(key: "issuedAt", value: .string(issuedAt.text)),
            .init(key: "ownerKey", value: .string(ownerKey.base64url)),
            .init(
                key: "previousSHA256",
                value: previousSHA256.map { .string($0) } ?? .null
            ),
            .init(key: "reopenTag", value: reopenTag.map { .string($0) } ?? .null),
            .init(key: "services", value: services.toCanonicalValue()),
            .init(key: "version", value: .int(version)),
        ])
    }

    static func parse(_ value: CanonicalValue) throws -> TrustListBody {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys([
                "contract", "version", "previousSHA256", "issuedAt", "ownerKey",
                "closed", "devices", "services", "reopenTag",
            ]).map { ($0.key, $0.value) }
        )
        let contract = try members["contract"]!.requireString()
        guard contract == Self.contract else { throw TrustListParseError.badContract }
        let version = try members["version"]!.requireInt()
        let previousSHA256: String?
        if members["previousSHA256"]!.isNull() {
            previousSHA256 = nil
        } else {
            let text = try members["previousSHA256"]!.requireString()
            guard isSixtyFourLowercaseHex(text) else { throw TrustListParseError.badHash("previousSHA256") }
            previousSHA256 = text
        }
        let issuedAtText = try members["issuedAt"]!.requireString()
        guard let issuedAt = SpecTime(text: issuedAtText) else { throw TrustListParseError.badIssuedAt }
        let ownerKey = try TrustListDevice.parseKey(members["ownerKey"]!, field: "ownerKey")
        let closed = try members["closed"]!.requireBool()
        let deviceValues = try members["devices"]!.requireArray()
        guard deviceValues.count <= TrustListDevice.maximumDevices else { throw TrustListParseError.tooManyDevices }
        let devices = try deviceValues.map { try TrustListDevice.parse($0) }
        let services = try TrustListServices.parse(members["services"]!)
        let reopenTag: String?
        if members["reopenTag"]!.isNull() {
            reopenTag = nil
        } else {
            let text = try members["reopenTag"]!.requireString()
            guard isSixtyFourLowercaseHex(text) else { throw TrustListParseError.badHash("reopenTag") }
            reopenTag = text
        }
        return try TrustListBody(
            version: version,
            previousSHA256: previousSHA256,
            issuedAt: issuedAt,
            ownerKey: ownerKey,
            closed: closed,
            devices: devices,
            services: services,
            reopenTag: reopenTag
        )
    }
}

/// One countersignature over a list body, by a device's approval key.
public struct TrustListCountersignature: Equatable, Sendable {
    public let deviceId: String
    /// Held to the section 6 pattern at parse time; its base64url and DER are judged
    /// when it is verified.
    public let signature: String

    public init(deviceId: String, signature: String) throws {
        try TrustListDevice.validateDeviceId(deviceId)
        try Self.validateSignatureForm(signature)
        self.deviceId = deviceId
        self.signature = signature
    }

    static func validateSignatureForm(_ signature: String) throws {
        let bytes = Array(signature.utf8)
        guard bytes.count >= 1, bytes.count <= 100 else { throw TrustListParseError.badSignatureForm("countersignatures") }
        guard bytes.allSatisfy({ byte in
            (byte >= UInt8(ascii: "A") && byte <= UInt8(ascii: "Z"))
                || (byte >= UInt8(ascii: "a") && byte <= UInt8(ascii: "z"))
                || (byte >= UInt8(ascii: "0") && byte <= UInt8(ascii: "9"))
                || byte == UInt8(ascii: "-") || byte == UInt8(ascii: "_")
        }) else {
            throw TrustListParseError.badSignatureForm("countersignatures")
        }
    }

    func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "signature", value: .string(signature)),
        ])
    }

    static func parse(_ value: CanonicalValue) throws -> TrustListCountersignature {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys(["deviceId", "signature"]).map { ($0.key, $0.value) }
        )
        let deviceId = try members["deviceId"]!.requireString()
        let signature = try members["signature"]!.requireString()
        return try TrustListCountersignature(deviceId: deviceId, signature: signature)
    }
}

/// A signed trust list entry: the whole signed object (`body`, `ownerSignature` and
/// `countersignatures`). Every structural rule of spec sections 5 and 8 is checked
/// here, at the parse the spec names P3; the chain checks of section 8 live in
/// `TrustChainVerifier`.
public struct SignedTrustList: Equatable, Sendable {

    public let body: TrustListBody
    public let ownerSignature: String
    public let countersignatures: [TrustListCountersignature]

    /// SHA-256 of the canonical body bytes.
    public let bodyHashHex: String
    /// `entrySHA256`: SHA-256 of the canonical bytes of the whole signed object.
    public let entryHashHex: String

    public static let maximumCountersignatures = 64
    /// The most the stored file may hold (spec section 5, v5.5): an entry whose
    /// canonical bytes exceed this is refused at parse.
    public static let maximumEntryBytes = 65_536

    public init(
        body: TrustListBody,
        ownerSignature: String,
        countersignatures: [TrustListCountersignature]
    ) throws {
        try TrustListCountersignature.validateSignatureForm(ownerSignature)
        guard countersignatures.count <= Self.maximumCountersignatures else {
            throw TrustListParseError.tooManyCountersignatures
        }
        self.body = body
        self.ownerSignature = ownerSignature
        self.countersignatures = countersignatures
        let entryValue = CanonicalValue.object([
            .init(key: "body", value: body.toCanonicalValue()),
            .init(
                key: "countersignatures",
                value: .array(countersignatures.map { $0.toCanonicalValue() })
            ),
            .init(key: "ownerSignature", value: .string(ownerSignature)),
        ])
        let bodyBytes = try body.toCanonicalValue().canonicalBytes()
        let entryBytes = try entryValue.canonicalBytes()
        guard entryBytes.count <= Self.maximumEntryBytes else { throw TrustListParseError.entryTooLarge }
        self.bodyHashHex = Hex.encode(Array(SHA256.hash(data: Data(bodyBytes))))
        self.entryHashHex = Hex.encode(Array(SHA256.hash(data: Data(entryBytes))))
    }

    public func toCanonicalValue() -> CanonicalValue {
        .object([
            .init(key: "body", value: body.toCanonicalValue()),
            .init(key: "countersignatures", value: .array(countersignatures.map { $0.toCanonicalValue() })),
            .init(key: "ownerSignature", value: .string(ownerSignature)),
        ])
    }

    /// The canonical bytes of the whole signed object. The file the helper stores is
    /// exactly these bytes, with no trailing line feed, so its SHA-256 is the entry
    /// hash (spec section 8, Storage).
    public func canonicalEntryBytes() throws -> [UInt8] {
        try toCanonicalValue().canonicalBytes()
    }

    /// The canonical body bytes; what the owner signature and every countersignature
    /// cover.
    public func canonicalBodyBytes() throws -> [UInt8] {
        try body.toCanonicalValue().canonicalBytes()
    }

    /// Strictly parses one entry under spec sections 5 and 8: exact keys everywhere,
    /// every key the 91-byte uncompressed form in canonical base64url, every time a
    /// real calendar time, the exact contract, and the size guard.
    public static func parse(_ value: CanonicalValue) throws -> SignedTrustList {
        let members = Dictionary(
            uniqueKeysWithValues: try value.objectWithExactKeys(["body", "ownerSignature", "countersignatures"])
                .map { ($0.key, $0.value) }
        )
        let body = try TrustListBody.parse(members["body"]!)
        let ownerSignature = try members["ownerSignature"]!.requireString()
        try TrustListCountersignature.validateSignatureForm(ownerSignature)
        let countersignatureValues = try members["countersignatures"]!.requireArray()
        guard countersignatureValues.count <= maximumCountersignatures else {
            throw TrustListParseError.tooManyCountersignatures
        }
        let countersignatures = try countersignatureValues.map { try TrustListCountersignature.parse($0) }
        return try SignedTrustList(
            body: body,
            ownerSignature: ownerSignature,
            countersignatures: countersignatures
        )
    }

    public static func parse(_ bytes: [UInt8]) throws -> SignedTrustList {
        try parse(try CanonicalParser.parse(bytes))
    }
}
