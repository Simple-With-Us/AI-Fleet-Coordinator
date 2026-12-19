import CryptoKit
import Foundation
import MusterRemote
import Security
import UserNotifications

/// Fixed fallback alert text enforced whenever an incoming push cannot be decrypted,
/// verified against the pinned trust list, or checked for expiry before the NSE deadline.
enum MusterAlertFallback {
    static let title = "Muster"
    static let body = "Muster has an update"
    static let payloadKey = "muster_event"
    static let maxSealedEventBytes = 4_096
    static let contract = "muster-attention-event/1"
    static let signaturePrefix = Array("muster-attention-event/1\n".utf8)
    static let hpkeInfo = Array("muster-attention-event/1".utf8)
}

/// Verified alert copy returned only after HPKE decryption, pinned publisher signature
/// verification, and timestamp bounds all pass.
struct VerifiedAlertContent: Equatable {
    let title: String
    let body: String
    let eventId: String
}

/// Pure decoder/verifier used by `NotificationService` so verification logic is strictly
/// bounded and never displays unverified push text.
enum SealedPushAlertDecoder {

    static func decodeVerifiedAlert(
        fromBase64 encodedBlob: String,
        deviceId: String,
        notificationPrivateKey: P256.KeyAgreement.PrivateKey,
        appliedTrustList: SignedTrustList,
        now: Date
    ) -> VerifiedAlertContent? {
        guard !appliedTrustList.body.closed,
              appliedTrustList.body.devices.contains(where: { $0.deviceId == deviceId }),
              encodedBlob.utf8.count <= 5_464,
              let rawData = Data(base64Encoded: encodedBlob),
              !rawData.isEmpty,
              rawData.count <= MusterAlertFallback.maxSealedEventBytes else {
            return nil
        }

        let rawBytes = Array(rawData)
        guard let root = try? CanonicalParser.parse(rawBytes),
              let members = try? root.objectWithExactKeys(["contract", "ct", "deviceId", "enc", "eventId"]) else {
            return nil
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]?.requireString(),
              wireContract == MusterAlertFallback.contract,
              let wireDeviceId = try? map["deviceId"]?.requireString(),
              wireDeviceId == deviceId,
              let outerEventId = try? map["eventId"]?.requireString(),
              isLowercaseHex(outerEventId, length: 32),
              let encText = try? map["enc"]?.requireString(),
              let ctText = try? map["ct"]?.requireString(),
              let enc = try? Base64URL.decode(encText),
              let ct = try? Base64URL.decode(ctText),
              enc.count == 65,
              enc[0] == 0x04,
              ct.count >= 16 else {
            return nil
        }

        let aad = Array("\(MusterAlertFallback.contract)\n\(deviceId)".utf8)
        guard let plaintext = try? HPKE.open(
            HPKECiphertext(encapsulatedKey: enc, ciphertext: ct),
            aad: aad,
            info: MusterAlertFallback.hpkeInfo,
            recipientPrivateKey: notificationPrivateKey,
            aead: HPKE.musterSuite
        ) else {
            return nil
        }

        guard let innerRoot = try? CanonicalParser.parse(plaintext),
              let innerMembers = try? innerRoot.objectWithExactKeys(["body", "keyId", "signature"]) else {
            return nil
        }
        let innerMap = Dictionary(uniqueKeysWithValues: innerMembers.map { ($0.key, $0.value) })
        guard let bodyValue = innerMap["body"],
              let bodyMembers = try? bodyValue.objectWithExactKeys([
                  "contract", "createdAt", "eventId", "expiresAt", "host",
                  "ruleId", "severity", "subject", "summary", "trustListVersion",
              ]) else {
            return nil
        }
        let bodyMap = Dictionary(uniqueKeysWithValues: bodyMembers.map { ($0.key, $0.value) })
        guard let bodyContract = try? bodyMap["contract"]?.requireString(),
              bodyContract == MusterAlertFallback.contract,
              let eventId = try? bodyMap["eventId"]?.requireString(),
              eventId == outerEventId,
              let hostText = try? bodyMap["host"]?.requireString(),
              let host = ReadingHost(rawValue: hostText),
              let severity = try? bodyMap["severity"]?.requireString(),
              severity == "warning" || severity == "critical",
              let subject = try? bodyMap["subject"]?.requireString(),
              let summary = try? bodyMap["summary"]?.requireString(),
              isSafeAlertText(subject, maxBytes: 80),
              isSafeAlertText(summary, maxBytes: 160),
              let createdAtText = try? bodyMap["createdAt"]?.requireString(),
              let createdAt = ReportTimestamp(text: createdAtText),
              let expiresAtText = try? bodyMap["expiresAt"]?.requireString(),
              let expiresAt = ReportTimestamp(text: expiresAtText),
              let version = try? bodyMap["trustListVersion"]?.requireInt(),
              version >= 1,
              version <= appliedTrustList.body.version,
              let keyId = try? innerMap["keyId"]?.requireString(),
              isLowercaseHex(keyId, length: 16),
              let signature = try? innerMap["signature"]?.requireString() else {
            return nil
        }

        guard let publisherKey = appliedTrustList.body.services.key(host.publisherServiceName),
              keyId == publisherKey.keyIdHex,
              let canonicalBody = try? bodyValue.canonicalBytes(),
              P256Verifier.verify(
                  signatureBase64url: signature,
                  key: publisherKey,
                  over: MusterAlertFallback.signaturePrefix + canonicalBody
              ) else {
            return nil
        }

        let nowSeconds = now.timeIntervalSince1970
        guard nowSeconds.isFinite else { return nil }
        let nowMicros = Int64(nowSeconds * 1_000_000.0)
        guard expiresAt.epochMicroseconds > createdAt.epochMicroseconds,
              createdAt.epochMicroseconds <= nowMicros + 60_000_000,
              nowMicros < expiresAt.epochMicroseconds else {
            return nil
        }

        let placeLabel = host == .mac ? "Mac" : "Server"
        return VerifiedAlertContent(
            title: "Muster · \(placeLabel)",
            body: "\(subject): \(summary)",
            eventId: eventId
        )
    }

    private static func isLowercaseHex(_ text: String, length: Int) -> Bool {
        let bytes = Array(text.utf8)
        guard bytes.count == length else { return false }
        return bytes.allSatisfy { b in
            (b >= UInt8(ascii: "0") && b <= UInt8(ascii: "9"))
                || (b >= UInt8(ascii: "a") && b <= UInt8(ascii: "f"))
        }
    }

    private static func isSafeAlertText(_ text: String, maxBytes: Int) -> Bool {
        let bytes = Array(text.utf8)
        guard !bytes.isEmpty, bytes.count <= maxBytes else { return false }
        guard !text.trimmingCharacters(in: .whitespaces).isEmpty else { return false }
        guard bytes.allSatisfy({ $0 >= 0x20 && $0 <= 0x7E }) else { return false }
        if text.contains("://") || text.contains("/") || text.contains("\\") {
            return false
        }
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

/// Notification Service Extension for Muster iOS (design section 2, Push Notifications).
/// Always fails closed to the generic fallback alert text unless the sealed event decrypts
/// with the shared notification key and verifies against the pinned trust list.
final class NotificationService: UNNotificationServiceExtension {

    private var contentHandler: ((UNNotificationContent) -> Void)?
    private var bestAttemptContent: UNMutableNotificationContent?

    override func didReceive(
        _ request: UNNotificationRequest,
        withContentHandler contentHandler: @escaping (UNNotificationContent) -> Void
    ) {
        self.contentHandler = contentHandler
        let content = (request.content.mutableCopy() as? UNMutableNotificationContent)
            ?? UNMutableNotificationContent()
        // Enforce generic fallback immediately before inspecting any remote payload.
        content.title = MusterAlertFallback.title
        content.body = MusterAlertFallback.body
        self.bestAttemptContent = content

        // Default-off until pairing populates the shared App Group trust list and notification
        // key; unconfigured or locked devices always deliver the generic fallback cleanly.
        guard let encodedBlob = request.content.userInfo[MusterAlertFallback.payloadKey] as? String,
              let sharedState = loadSharedExtensionState(),
              let verified = SealedPushAlertDecoder.decodeVerifiedAlert(
                  fromBase64: encodedBlob,
                  deviceId: sharedState.deviceId,
                  notificationPrivateKey: sharedState.notificationKey,
                  appliedTrustList: sharedState.trustList,
                  now: Date()
              ) else {
            contentHandler(content)
            return
        }

        content.title = verified.title
        content.body = verified.body
        contentHandler(content)
    }

    override func serviceExtensionTimeWillExpire() {
        guard let contentHandler else { return }
        let fallback = bestAttemptContent ?? UNMutableNotificationContent()
        fallback.title = MusterAlertFallback.title
        fallback.body = MusterAlertFallback.body
        contentHandler(fallback)
    }

    private typealias AgreementPrivate = P256.KeyAgreement.PrivateKey

    private struct SharedExtensionState {
        let deviceId: String
        let notificationKey: AgreementPrivate
        let trustList: SignedTrustList
    }

    private static let sharedGroupID = "group.com.simplewithus.muster"
    private static let keychainAccessGroupInfoKey = "MusterKeychainAccessGroup"
    private static let trustListFileName = "muster-applied-trust-list-v1.json"
    private static let deviceIdFileName = "muster-device-id-v1.txt"
    private static let keychainService = "com.simplewithus.muster.notification"

    /// Reads the paired trust list, device ID, and shared Keychain notification private key.
    /// Fails closed (`nil` -> generic fallback) whenever the device is unpaired, locked before
    /// first unlock, missing any provisioned artifact, or mismatched against the trust list.
    private func loadSharedExtensionState() -> SharedExtensionState? {
        guard let containerURL = FileManager.default.containerURL(
            forSecurityApplicationGroupIdentifier: Self.sharedGroupID
        ) else {
            return nil
        }
        let trustURL = containerURL.appendingPathComponent(Self.trustListFileName)
        guard let trustData = try? Data(contentsOf: trustURL),
              trustData.count <= MusterRequestLimits.chainBytes,
              let canonical = try? CanonicalParser.parse(Array(trustData)),
              let trustList = try? SignedTrustList.parse(canonical),
              !trustList.body.closed else {
            return nil
        }
        let deviceIdURL = containerURL.appendingPathComponent(Self.deviceIdFileName)
        guard let idData = try? Data(contentsOf: deviceIdURL),
              idData.count <= 64,
              let rawId = String(data: idData, encoding: .utf8)?
                .trimmingCharacters(in: .whitespacesAndNewlines),
              let device = trustList.body.devices.first(where: { $0.deviceId == rawId }) else {
            return nil
        }
        guard let keyData = loadNotificationKeyBytes(forDeviceId: rawId),
              keyData.count == 32,
              let privateMaterial = try? AgreementPrivate(rawRepresentation: keyData),
              Array(privateMaterial.publicKey.x963Representation) == device.notificationKey.x963Bytes else {
            return nil
        }
        return SharedExtensionState(
            deviceId: rawId,
            notificationKey: privateMaterial,
            trustList: trustList
        )
    }

    private func loadNotificationKeyBytes(forDeviceId deviceId: String) -> Data? {
        let configuredGroup = (Bundle.main.object(forInfoDictionaryKey: Self.keychainAccessGroupInfoKey) as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines)
        let accessGroup = (configuredGroup?.isEmpty == false) ? configuredGroup! : Self.sharedGroupID
        let query: [CFString: Any] = [
            kSecClass: kSecClassGenericPassword,
            kSecAttrService: Self.keychainService,
            kSecAttrAccount: deviceId,
            kSecAttrAccessGroup: accessGroup,
            kSecReturnData: true,
            kSecMatchLimit: kSecMatchLimitOne,
        ]
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query as CFDictionary, &result)
        guard status == errSecSuccess, let data = result as? Data else {
            return nil
        }
        return data
    }
}
