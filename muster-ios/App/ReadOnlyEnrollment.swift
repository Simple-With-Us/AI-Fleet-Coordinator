import CryptoKit
import Foundation
import MusterPairing
import MusterRemote
import Security

enum EnrollmentError: Error {
    case invalidHub, unavailable, invalidReply, replaced, scope, revoked
}

/// Keychain custody for this install.  The application has no signing operation for
/// either Secure Enclave key.  Private key references never leave this device.
struct ReadOnlyEnrollment: Codable {
    struct PublicDevice: Codable, Equatable {
        let deviceId, name, approvalKey, requestKey, readingKey, notificationKey: String

        var comparisonFingerprint: String {
            let fields = ["muster-pairing-keys/1", approvalKey, requestKey, readingKey, notificationKey, ""]
            let digest = Hex.encode(Array(SHA256.hash(data: Data(fields.joined(separator: "\n").utf8))))
            return (try? DeviceKeyBundle.formatFingerprintForComparison(digest)) ?? digest
        }

        func matches(_ device: TrustListDevice) -> Bool {
            device.deviceId == deviceId && device.approvalKey.base64url == approvalKey &&
                device.requestKey.base64url == requestKey && device.readingKey.base64url == readingKey &&
                device.notificationKey.base64url == notificationKey
        }
    }

    let hub: URL
    let owner: String
    let device: PublicDevice
    let approvalReference, requestReference, readingScalar, notificationScalar: Data
    let readBearer: String
    var pendingInvite: String?
    var hasCheckpoint = false
    var heldTrust: Data?
    var wasAdmitted = false

    static func prepare(_ code: PairingPayload, name: String) throws -> Self {
        guard TLSReadingTransport.validHub(code.hubURL), SecureEnclave.isAvailable else {
            throw EnrollmentError.unavailable
        }
        var error: Unmanaged<CFError>?
        guard let approvalAccess = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                    [.privateKeyUsage, .biometryCurrentSet], &error),
              let requestAccess = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                    .privateKeyUsage, &error) else { throw EnrollmentError.unavailable }
        let approval = try SecureEnclave.P256.Signing.PrivateKey(accessControl: approvalAccess)
        let request = try SecureEnclave.P256.Signing.PrivateKey(accessControl: requestAccess)
        let reading = P256.KeyAgreement.PrivateKey()
        let notification = P256.KeyAgreement.PrivateKey()
        let approvalKey = try P256PublicKeySPKI(x963: Array(approval.publicKey.x963Representation))
        let device = try PublicDevice(
            deviceId: "d-" + String(approvalKey.fingerprintHex.prefix(24)), name: name,
            approvalKey: approvalKey.base64url, requestKey: P256PublicKeySPKI(x963: Array(request.publicKey.x963Representation)).base64url,
            readingKey: P256PublicKeySPKI(x963: Array(reading.publicKey.x963Representation)).base64url,
            notificationKey: P256PublicKeySPKI(x963: Array(notification.publicKey.x963Representation)).base64url
        )
        let bearer = SymmetricKey(size: .bits256).withUnsafeBytes { Base64URL.encode(Array($0)) }
        return Self(hub: code.hubURL, owner: code.ownerKeyBase64URL, device: device,
                    approvalReference: approval.dataRepresentation, requestReference: request.dataRepresentation,
                    readingScalar: reading.rawRepresentation, notificationScalar: notification.rawRepresentation,
                    readBearer: bearer, pendingInvite: code.pairingToken)
    }

    private static let query: [String: Any] = [
        kSecClass as String: kSecClassGenericPassword,
        kSecAttrService as String: "services.jays.Muster.ios.read-only",
        kSecAttrAccount as String: "enrollment-v1",
        kSecAttrSynchronizable as String: false
    ]

    static func load() throws -> Self? {
        var query = Self.query
        query[kSecReturnData as String] = true
        var value: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &value)
        if status == errSecItemNotFound { return nil }
        guard status == errSecSuccess, let bytes = value as? Data else { throw EnrollmentError.unavailable }
        return try JSONDecoder().decode(Self.self, from: bytes)
    }

    func save(new: Bool = false) throws {
        let bytes = try JSONEncoder().encode(self)
        let status: OSStatus
        if new {
            var item = Self.query
            item[kSecValueData as String] = bytes
            item[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
            status = SecItemAdd(item as CFDictionary, nil)
        } else {
            status = SecItemUpdate(Self.query as CFDictionary, [kSecValueData as String: bytes] as CFDictionary)
        }
        guard status == errSecSuccess else { throw EnrollmentError.unavailable }
    }

    static func remove() throws {
        let status = SecItemDelete(query as CFDictionary)
        guard status == errSecSuccess || status == errSecItemNotFound else { throw EnrollmentError.unavailable }
    }
}

/// Only redemption and the two read endpoints ever receive a credential.  Redirects,
/// cookies, cached responses and URL credentials are disabled on this session.
struct TLSReadingTransport: HubHTTPTransport {
    let base: URL
    let deviceID: String

    static func validHub(_ url: URL) -> Bool {
        guard let parts = URLComponents(url: url, resolvingAgainstBaseURL: false) else { return false }
        return parts.scheme?.lowercased() == "https" && parts.host?.isEmpty == false &&
            parts.user == nil && parts.password == nil && parts.query == nil && parts.fragment == nil &&
            (parts.path.isEmpty || parts.path == "/")
    }

    private final class NoRedirect: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
        func urlSession(_ session: URLSession, task: URLSessionTask,
                        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                        completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
    }

    func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
        let url = request.url
        guard Self.validHub(base), url.scheme == base.scheme, url.host == base.host, url.port == base.port,
              url.user == nil, url.password == nil, url.fragment == nil else { throw EnrollmentError.invalidHub }
        switch (request.method, url.path) {
        case ("POST", "/v1/pairings/redeem"), ("GET", "/v1/trust-chains/latest"): break
        case ("GET", "/v1/envelopes/" + deviceID): break
        default: throw EnrollmentError.scope
        }
        let config = URLSessionConfiguration.ephemeral
        config.urlCredentialStorage = nil
        config.httpCookieStorage = nil
        config.urlCache = nil
        config.timeoutIntervalForRequest = 20
        config.timeoutIntervalForResource = 35
        let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        var outgoing = URLRequest(url: url)
        outgoing.httpMethod = request.method
        outgoing.httpBody = request.body
        outgoing.allHTTPHeaderFields = request.headers
        let (bytes, result) = try await session.bytes(for: outgoing)
        let limit: Int64 = 16 * 1024 * 1024
        guard let http = result as? HTTPURLResponse, http.expectedContentLength <= limit else {
            throw EnrollmentError.invalidReply
        }
        var body = Data()
        for try await byte in bytes {
            guard body.count < limit else { throw EnrollmentError.invalidReply }
            body.append(byte)
        }
        var headers = [String: String]()
        if let etag = http.value(forHTTPHeaderField: "ETag") { headers["ETag"] = etag }
        return HubHTTPResponse(statusCode: http.statusCode, headers: headers, body: body)
    }
}
