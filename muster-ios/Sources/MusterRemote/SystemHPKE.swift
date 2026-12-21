#if canImport(CryptoKit)
import CryptoKit
import Foundation

/// The iOS app uses CryptoKit for the complete RFC 9180 operation.  macOS
/// also builds this adapter so tests can check both directions of the wire format.
public enum SystemHPKE {
    public static let musterSuite: HPKEAEAD = .aes256GCM

    public static func seal(
        plaintext: [UInt8],
        aad: [UInt8] = [],
        info: [UInt8] = [],
        recipientPublicKeyX963: [UInt8],
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil,
        aead: HPKEAEAD = musterSuite
    ) throws -> HPKECiphertext {
        // CryptoKit creates fresh encapsulation keys.  Reject deterministic test
        // inputs here instead of silently ignoring them or using another engine.
        guard ephemeralPrivateKey == nil, aead == musterSuite else {
            throw HPKEError.unsupportedConfiguration
        }
        let key = try P256.KeyAgreement.PublicKey(x963Representation: Data(recipientPublicKeyX963))
        var sender = try CryptoKit.HPKE.Sender(
            recipientKey: key, ciphersuite: .P256_SHA256_AES_GCM_256, info: Data(info)
        )
        let sealed = try sender.seal(Data(plaintext), authenticating: Data(aad))
        return HPKECiphertext(encapsulatedKey: Array(sender.encapsulatedKey), ciphertext: Array(sealed))
    }

    public static func open(
        _ ciphertext: HPKECiphertext,
        aad: [UInt8] = [],
        info: [UInt8] = [],
        recipientPrivateKey: P256.KeyAgreement.PrivateKey,
        aead: HPKEAEAD = musterSuite
    ) throws -> [UInt8] {
        guard aead == musterSuite else { throw HPKEError.unsupportedConfiguration }
        var recipient = try CryptoKit.HPKE.Recipient(
            privateKey: recipientPrivateKey, ciphersuite: .P256_SHA256_AES_GCM_256,
            info: Data(info), encapsulatedKey: Data(ciphertext.encapsulatedKey)
        )
        return Array(try recipient.open(Data(ciphertext.ciphertext), authenticating: Data(aad)))
    }
}
#endif
