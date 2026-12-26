import CryptoKit
import Foundation
import LocalAuthentication
import MusterRemote
import Security

enum PairingFailure: Error {
    case unavailable, unexpected, trustConflict, configuration, notEnrolled
}

struct CompanionCandidate: Identifiable, Decodable, Equatable, Sendable {
    let deviceId, name, approvalKey, requestKey, readingKey, notificationKey: String
    var id: String { deviceId }

    var fingerprint: String {
        let fields = ["muster-pairing-keys/1", approvalKey, requestKey, readingKey, notificationKey, ""]
        let bytes = Data(fields.joined(separator: "\n").utf8)
        let digest = Hex.encode(Array(SHA256.hash(data: bytes)))
        return (try? DeviceKeyBundle.formatFingerprintForComparison(digest)) ?? digest
    }

    func validated() throws -> TrustListDevice {
        let approval = try P256PublicKeySPKI(base64url: approvalKey)
        guard deviceId == "d-" + approval.fingerprintHex.prefix(24),
              Set([approvalKey, requestKey, readingKey, notificationKey]).count == 4,
              !name.unicodeScalars.contains(where: { $0.properties.isBidiControl }) else {
            throw PairingFailure.unexpected
        }
        return try TrustListDevice(
            deviceId: deviceId, name: name, approvalKey: approval,
            requestKey: P256PublicKeySPKI(base64url: requestKey),
            readingKey: P256PublicKeySPKI(base64url: readingKey),
            notificationKey: P256PublicKeySPKI(base64url: notificationKey)
        )
    }
}

protocol CompanionEnrollment: Sendable {
    var ownerKey: P256PublicKeySPKI { get throws }
    var publisher: P256SigningKey { get throws }
    var firstEntry: Data? { get }
    var serverPublisher: String { get }
    func approving(_ device: CompanionCandidate) throws -> Self
}

/// A first list can enroll one device.  A second enrollment requires the existing
/// device's countersignature and must never manufacture a second version one.
struct CompanionOwner: Codable, CompanionEnrollment {
    let origin: URL
    let ownerReference: Data
    let publisherScalar: Data
    let serverPublisher: String
    var firstEntry: Data?

    private static let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "com.simplewithus.muster.pairing",
        kSecAttrAccount as String: "read-only-v1",
        kSecUseDataProtectionKeychain as String: true,
        kSecAttrSynchronizable as String: false
    ]

    static func load() throws -> Self? {
        var request = query
        request[kSecReturnData as String] = true
        var item: CFTypeRef?
        let status = SecItemCopyMatching(request as CFDictionary, &item)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let bytes = item as? Data else { throw PairingFailure.unavailable }
        var saved = try JSONDecoder().decode(Self.self, from: bytes)
        request[kSecAttrAccount as String] = "first-" + (try saved.ownerKey.fingerprintHex)
        var entry: CFTypeRef?
        let lookup = SecItemCopyMatching(request as CFDictionary, &entry)
        if lookup == errSecItemNotFound { return saved }
        guard lookup == errSecSuccess, let enrolled = entry as? Data else { throw PairingFailure.unavailable }
        saved.firstEntry = enrolled
        _ = try saved.verifiedEntry()
        return saved
    }

    static func create(origin: URL, serverPublisher: String) throws -> Self {
        guard SecureEnclave.isAvailable,
              let access = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                [.privateKeyUsage, .biometryCurrentSet], nil) else { throw PairingFailure.unavailable }
        let owner = try SecureEnclave.P256.Signing.PrivateKey(accessControl: access)
        let record = Self(origin: origin, ownerReference: owner.dataRepresentation,
                          publisherScalar: P256.Signing.PrivateKey().rawRepresentation,
                          serverPublisher: serverPublisher)
        var item = query
        item[kSecValueData as String] = try JSONEncoder().encode(record)
        item[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        guard SecItemAdd(item as CFDictionary, nil) == errSecSuccess else { throw PairingFailure.unavailable }
        return record
    }

    var ownerKey: P256PublicKeySPKI {
        get throws {
            let key = try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: ownerReference)
            return try P256PublicKeySPKI(x963: Array(key.publicKey.x963Representation))
        }
    }

    var publisher: P256SigningKey {
        get throws { try P256SigningKey(rawScalar: Array(publisherScalar)) }
    }

    static func initialBody(device: CompanionCandidate, owner: P256PublicKeySPKI,
                            mac: P256PublicKeySPKI, server: P256PublicKeySPKI, now: Date) throws -> TrustListBody {
        let services = try TrustListServices(keys: [
            .macPublisher: mac, .macExecutor: nil, .macAgreement: nil, .serverPublisher: server,
            .serverExecutor: nil, .serverExecutorAgreement: nil, .serverHelper: nil
        ])
        guard let time = SpecTime(text: SpecTime.format(Int64(now.timeIntervalSince1970))) else {
            throw PairingFailure.unexpected
        }
        return try TrustListBody(version: 1, previousSHA256: nil, issuedAt: time,
                                 ownerKey: owner, closed: false, devices: [device.validated()],
                                 services: services, reopenTag: nil)
    }
}

extension CompanionEnrollment {
    func verifiedEntry() throws -> SignedTrustList {
        guard let firstEntry else { throw PairingFailure.notEnrolled }
        let list = try SignedTrustList.parse(Array(firstEntry))
        let key = try ownerKey
        let history = try OwnerHistory(lines: [
            OwnerHistoryLine(fromVersion: 1, ownerKey: key, toSHA256: nil, toVersion: nil)
        ])
        let context = try OwnerTrustContext(pin: OwnerPin(ownerKey: key), history: history)
        guard TrustChainVerifier(context: context).verifyChain([list], held: nil) == .accepted,
              list.body.devices.count == 1, list.body.services.key(.macPublisher) == (try publisher.publicKey),
              list.body.services.key(.serverPublisher)?.base64url == serverPublisher else {
            throw PairingFailure.trustConflict
        }
        return list
    }
}

extension CompanionOwner {
    func approving(_ device: CompanionCandidate) throws -> Self {
        guard firstEntry == nil, try Self.load()?.ownerReference == ownerReference else {
            throw PairingFailure.trustConflict
        }
        let body = try Self.initialBody(device: device, owner: ownerKey, mac: publisher.publicKey,
                                        server: P256PublicKeySPKI(base64url: serverPublisher), now: Date())
        let authentication = LAContext()
        authentication.localizedReason = "Approve the read-only device whose fingerprint you compared."
        let key = try SecureEnclave.P256.Signing.PrivateKey(dataRepresentation: ownerReference,
                                                           authenticationContext: authentication)
        let message = try body.ownerSigningBytes()
        let signature = try key.signature(for: Data(message))
        let list = try SignedTrustList(body: body, ownerSignature: Base64URL.encode(Array(signature.derRepresentation)),
                                       countersignatures: [])
        var signed = self
        signed.firstEntry = try Data(list.canonicalEntryBytes())
        _ = try signed.verifiedEntry()
        // Reserve the first grant atomically before uploading.  A failed response
        // can only retry the same exact bytes, never enroll a second phone.
        var grant = Self.query
        grant[kSecAttrAccount as String] = "first-" + (try ownerKey.fingerprintHex)
        grant[kSecValueData as String] = signed.firstEntry
        grant[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        guard SecItemAdd(grant as CFDictionary, nil) == errSecSuccess else { throw PairingFailure.trustConflict }
        return signed
    }
}
