import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - HPKE sealing (RFC 9180)

/// Sealing is HPKE (spec design section 2): DHKEM(P-256, HKDF-SHA256) with
/// HKDF-SHA256.  iOS uses the system HPKE implementation for the whole operation.
/// The portable implementation is used only on non-iOS hosts.  The suite the design
/// names is `P256_SHA256_AES_GCM_256` (kem 0x0010, kdf 0x0001, aead 0x0002); the
/// engine also carries AES-128-GCM, which is the RFC 9180 A.3.1 suite this package's
/// tests check against. No vector in the server route spec exercises sealing bytes,
/// so the RFC's procedures are followed exactly.
public enum HPKEAEAD: Equatable, Sendable {
    case aes128GCM
    case aes256GCM

    var identifier: UInt16 {
        switch self {
        case .aes128GCM: return 0x0001
        case .aes256GCM: return 0x0002
        }
    }

    var keyLength: Int {
        switch self {
        case .aes128GCM: return 16
        case .aes256GCM: return 32
        }
    }
}

public enum HPKEError: Error, Equatable {
    case unsupportedConfiguration
    case invalidPublicKey
    case invalidEncapsulatedKey
    case openFailure
    case sequenceOverflow
    case exportLengthOutOfRange
}

enum HPKEConstants {
    static let kemIdentifier: UInt16 = 0x0010 // DHKEM(P-256, HKDF-SHA256)
    static let kdfIdentifier: UInt16 = 0x0001 // HKDF-SHA256
    static let sharedSecretLength = 32 // Nsecret for this KEM
    static let encapsulatedKeyLength = 65 // Nenc = Npk, the uncompressed point
    static let nonceLength = 12 // Nn for AES-GCM
    static let hashLength = 32 // Nh for SHA-256
    static let maximumExportLength = 255 * 32 // 255 * Nh
}

#if !os(iOS)
private func u16(_ value: UInt16) -> [UInt8] {
    [UInt8(value >> 8), UInt8(value & 0xFF)]
}

// MARK: - HKDF (RFC 5869) with HMAC-SHA256

enum HKDFSHA256 {

    static func extract(salt: [UInt8], ikm: [UInt8]) -> [UInt8] {
        // RFC 5869: an absent salt is HashLen zeros, and HMAC keys are zero-padded
        // to the block size, so an empty salt and 32 zero bytes give the same PRK.
        hmac(key: salt.isEmpty ? [UInt8](repeating: 0, count: 32) : salt, data: ikm)
    }

    static func expand(prk: [UInt8], info: [UInt8], length: Int) throws -> [UInt8] {
        guard length > 0, length <= 255 * SHA256.byteCount else { throw HPKEError.exportLengthOutOfRange }
        var out = [UInt8]()
        var previous = [UInt8]()
        var counter: UInt8 = 1
        while out.count < length {
            var block = previous
            block.append(contentsOf: info)
            block.append(counter)
            let mac = hmac(key: prk, data: block)
            out.append(contentsOf: mac)
            previous = mac
            // Increment only when another block is still needed: at the maximum
            // length (255 blocks) the final block leaves counter at 255 with the
            // output complete, and incrementing there would overflow the UInt8.
            if out.count < length {
                if counter == 255 { throw HPKEError.exportLengthOutOfRange }
                counter += 1
            }
        }
        return Array(out[0..<length])
    }

    static func hmac(key: [UInt8], data: [UInt8]) -> [UInt8] {
        let mac = HMAC<SHA256>.authenticationCode(for: Data(data), using: SymmetricKey(data: Data(key)))
        return Array(mac.withUnsafeBytes { Data($0) })
    }
}

// MARK: - Labeled extract and expand (RFC 9180 section 4)

enum HPKELabels {

    static func kemSuiteID() -> [UInt8] {
        Array("KEM".utf8) + u16(HPKEConstants.kemIdentifier)
    }

    static func suiteID(aead: HPKEAEAD) -> [UInt8] {
        Array("HPKE".utf8)
            + u16(HPKEConstants.kemIdentifier)
            + u16(HPKEConstants.kdfIdentifier)
            + u16(aead.identifier)
    }

    /// `LabeledExtract(salt, label, ikm)` of the DHKEM's own KDF.
    static func kemLabeledExtract(salt: [UInt8], label: String, ikm: [UInt8]) -> [UInt8] {
        let labeledIKM = Array("HPKE-v1".utf8) + kemSuiteID() + Array(label.utf8) + ikm
        return HKDFSHA256.extract(salt: salt, ikm: labeledIKM)
    }

    /// `LabeledExpand(prk, label, info, L)` of the DHKEM's own KDF.
    static func kemLabeledExpand(prk: [UInt8], label: String, info: [UInt8], length: Int) throws -> [UInt8] {
        let labeledInfo = u16(UInt16(length)) + Array("HPKE-v1".utf8) + kemSuiteID() + Array(label.utf8) + info
        return try HKDFSHA256.expand(prk: prk, info: labeledInfo, length: length)
    }

    static func labeledExtract(salt: [UInt8], label: String, ikm: [UInt8], aead: HPKEAEAD) -> [UInt8] {
        let labeledIKM = Array("HPKE-v1".utf8) + suiteID(aead: aead) + Array(label.utf8) + ikm
        return HKDFSHA256.extract(salt: salt, ikm: labeledIKM)
    }

    static func labeledExpand(
        prk: [UInt8],
        label: String,
        info: [UInt8],
        length: Int,
        aead: HPKEAEAD
    ) throws -> [UInt8] {
        let labeledInfo =
            u16(UInt16(length)) + Array("HPKE-v1".utf8) + suiteID(aead: aead) + Array(label.utf8) + info
        return try HKDFSHA256.expand(prk: prk, info: labeledInfo, length: length)
    }
}

// MARK: - The key schedule and contexts (RFC 9180 sections 4.1 and 5.1, mode_base)

struct HPKEKeySchedule {
    let secret: [UInt8]
    let key: [UInt8]
    let baseNonce: [UInt8]
    let exporterSecret: [UInt8]

    /// `KeySchedule` for mode_base with no PSK.
    static func base(sharedSecret: [UInt8], info: [UInt8], aead: HPKEAEAD) throws -> HPKEKeySchedule {
        let zeros = [UInt8](repeating: 0, count: HPKEConstants.hashLength)
        let pskIDHash = HPKELabels.labeledExtract(salt: zeros, label: "psk_id_hash", ikm: [], aead: aead)
        let infoHash = HPKELabels.labeledExtract(salt: zeros, label: "info_hash", ikm: info, aead: aead)
        let keyScheduleContext: [UInt8] = [0x00] + pskIDHash + infoHash
        let secret = HPKELabels.labeledExtract(salt: sharedSecret, label: "secret", ikm: [], aead: aead)
        let key = try HPKELabels.labeledExpand(
            prk: secret, label: "key", info: keyScheduleContext, length: aead.keyLength, aead: aead
        )
        let baseNonce = try HPKELabels.labeledExpand(
            prk: secret, label: "base_nonce", info: keyScheduleContext, length: HPKEConstants.nonceLength, aead: aead
        )
        let exporterSecret = try HPKELabels.labeledExpand(
            prk: secret, label: "exp", info: keyScheduleContext, length: HPKEConstants.hashLength, aead: aead
        )
        return HPKEKeySchedule(secret: secret, key: key, baseNonce: baseNonce, exporterSecret: exporterSecret)
    }
}

enum HPKECore {

    /// `ExtractAndExpand(dh, kem_context)` of the DHKEM.
    static func extractAndExpand(dh: [UInt8], kemContext: [UInt8]) throws -> [UInt8] {
        let eaePRK = HPKELabels.kemLabeledExtract(salt: [], label: "eae_prk", ikm: dh)
        return try HPKELabels.kemLabeledExpand(
            prk: eaePRK, label: "shared_secret", info: kemContext, length: HPKEConstants.sharedSecretLength
        )
    }

    /// `DH(sk, pk)` for P-256: the 32-byte x-coordinate of the shared point.
    static func dh(_ privateKey: P256.KeyAgreement.PrivateKey, _ publicKey: P256.KeyAgreement.PublicKey) throws -> [UInt8] {
        let shared = try privateKey.sharedSecretFromKeyAgreement(with: publicKey)
        var bytes = [UInt8]()
        bytes.reserveCapacity(32)
        shared.withUnsafeBytes { buffer in
            bytes.append(contentsOf: Array(buffer))
        }
        guard bytes.count == 32 else { throw HPKEError.invalidPublicKey }
        return bytes
    }

    /// `Encap(pkR)` with a caller-chosen ephemeral key, so tests can reproduce the
    /// RFC vectors exactly.
    static func encap(
        recipientPublicKey: P256.KeyAgreement.PublicKey,
        ephemeral: P256.KeyAgreement.PrivateKey
    ) throws -> (sharedSecret: [UInt8], encapsulatedKey: [UInt8]) {
        let dh = try HPKECore.dh(ephemeral, recipientPublicKey)
        let encapsulatedKey = Array(ephemeral.publicKey.x963Representation)
        let recipientSerialized = Array(recipientPublicKey.x963Representation)
        let kemContext = encapsulatedKey + recipientSerialized
        let sharedSecret = try extractAndExpand(dh: dh, kemContext: kemContext)
        return (sharedSecret, encapsulatedKey)
    }

    /// `Decap(enc, skR)`.
    static func decap(
        encapsulatedKey: [UInt8],
        recipientPrivateKey: P256.KeyAgreement.PrivateKey
    ) throws -> [UInt8] {
        guard encapsulatedKey.count == HPKEConstants.encapsulatedKeyLength, encapsulatedKey[0] == 0x04 else {
            throw HPKEError.invalidEncapsulatedKey
        }
        let ephemeralPublicKey: P256.KeyAgreement.PublicKey
        do {
            ephemeralPublicKey = try P256.KeyAgreement.PublicKey(x963Representation: Data(encapsulatedKey))
        } catch {
            throw HPKEError.invalidEncapsulatedKey
        }
        let dh = try HPKECore.dh(recipientPrivateKey, ephemeralPublicKey)
        let recipientSerialized = Array(recipientPrivateKey.publicKey.x963Representation)
        let kemContext = encapsulatedKey + recipientSerialized
        return try extractAndExpand(dh: dh, kemContext: kemContext)
    }
}

// MARK: - Contexts

enum HPKEAESGCM {

    static func seal(key: [UInt8], nonce: [UInt8], aad: [UInt8], plaintext: [UInt8]) throws -> [UInt8] {
        let box = try AES.GCM.seal(
            Data(plaintext),
            using: SymmetricKey(data: Data(key)),
            nonce: try AES.GCM.Nonce(data: Data(nonce)),
            authenticating: Data(aad)
        )
        // The RFC's `ct` is ciphertext || tag.
        return Array(box.ciphertext) + Array(box.tag)
    }

    static func open(key: [UInt8], nonce: [UInt8], aad: [UInt8], ciphertext: [UInt8]) throws -> [UInt8] {
        guard ciphertext.count >= 16 else { throw HPKEError.openFailure }
        let body = ciphertext[0..<(ciphertext.count - 16)]
        let tag = ciphertext[(ciphertext.count - 16)...]
        let box = try AES.GCM.SealedBox(
            nonce: try AES.GCM.Nonce(data: Data(nonce)),
            ciphertext: Data(body),
            tag: Data(tag)
        )
        let plaintext = try AES.GCM.open(box, using: SymmetricKey(data: Data(key)), authenticating: Data(aad))
        return Array(plaintext)
    }
}

func computeNonce(baseNonce: [UInt8], sequence: [UInt8]) -> [UInt8] {
    precondition(baseNonce.count == 12 && sequence.count == 12)
    var nonce = [UInt8]()
    nonce.reserveCapacity(12)
    for index in 0..<12 {
        nonce.append(baseNonce[index] ^ sequence[index])
    }
    return nonce
}

/// A sequence is exhausted when every byte is 0xFF: it has no successor, so no
/// further message may be sealed or opened with it.
func sequenceIsExhausted(_ sequence: [UInt8]) -> Bool {
    sequence.allSatisfy { $0 == 0xFF }
}

func incrementSequence(_ sequence: inout [UInt8]) throws {
    // Exhaustion is refused before any byte changes. The earlier shape walked
    // the bytes wrapping each 0xFF to 0x00 and threw only when the carry ran
    // off the front, so an exhausted sequence was left at all zeros — not
    // exhausted at all — and a later seal would have reused sequence zero's
    // nonce under the same key. The exhausted state is now left exactly as it
    // was, and a repeated call throws the same error against the same state.
    if sequenceIsExhausted(sequence) {
        throw HPKEError.sequenceOverflow
    }
    for index in stride(from: sequence.count - 1, through: 0, by: -1) {
        let incremented = sequence[index] &+ 1
        sequence[index] = incremented
        if incremented != 0 {
            return
        }
    }
    throw HPKEError.sequenceOverflow
}

/// The sender's context (RFC 9180 `ContextS`): seals plaintexts in order, one nonce
/// per message. The context is a reference type with a single serialized owner of
/// the sequence state. As a value type, a plain copy duplicated the key schedule
/// and the sequence number, and the original and the copy could each have sealed
/// different plaintexts with the same sequence — the same (key, nonce) pair twice,
/// which breaks AES-GCM. Every handle on a context now drives the same state,
/// serialized by a lock, so a sequence number is spent exactly once however many
/// handles exist.
public final class HPKESenderContext: @unchecked Sendable {

    let schedule: HPKEKeySchedule
    let aead: HPKEAEAD
    private let sequenceLock = NSLock()
    private var storedSequenceNumber: [UInt8]

    init(schedule: HPKEKeySchedule, aead: HPKEAEAD, sequenceNumber: [UInt8]) {
        self.schedule = schedule
        self.aead = aead
        self.storedSequenceNumber = sequenceNumber
    }

    /// The sequence number as a 12-byte big-endian string, starting at zero. It is
    /// exposed so an application can resume a context, and so tests can reproduce
    /// vectors that skip sequence numbers.
    public var sequenceNumber: [UInt8] {
        sequenceLock.lock()
        defer { sequenceLock.unlock() }
        return storedSequenceNumber
    }

    /// Seals one plaintext with the current sequence number and increments it. An
    /// exhausted context is refused before anything is sealed, and its state is
    /// left exhausted.
    public func seal(aad: [UInt8] = [], plaintext: [UInt8]) throws -> [UInt8] {
        sequenceLock.lock()
        defer { sequenceLock.unlock() }
        guard !sequenceIsExhausted(storedSequenceNumber) else { throw HPKEError.sequenceOverflow }
        let nonce = computeNonce(baseNonce: schedule.baseNonce, sequence: storedSequenceNumber)
        let ciphertext = try HPKEAESGCM.seal(
            key: schedule.key, nonce: nonce, aad: aad, plaintext: plaintext
        )
        try incrementSequence(&storedSequenceNumber)
        return ciphertext
    }

    /// Sets the sequence number to an exact value. The RFC vectors exercise later
    /// sequence numbers (0, 1, 2, 4, 255, 256) from one context; production sealing
    /// never needs this. The move is forward-only: setting the sequence back to a
    /// value this context has already sealed with would reuse that sequence's
    /// AES-GCM nonce under the same key, so any value earlier than the current
    /// (next-unused) sequence is refused. Setting the current value itself is a
    /// no-op and stays allowed, so a fresh context can still be set to zero.
    public func advanceSequence(to sequence: [UInt8]) throws {
        sequenceLock.lock()
        defer { sequenceLock.unlock() }
        guard sequence.count == 12, !sequence.lexicographicallyPrecedes(storedSequenceNumber) else {
            throw HPKEError.sequenceOverflow
        }
        storedSequenceNumber = sequence
    }

    /// `Context.Export`: `LabeledExpand(exporter_secret, "sec", exporter_context, L)`.
    public func export(exporterContext: [UInt8], length: Int) throws -> [UInt8] {
        try HPKELabels.labeledExpand(
            prk: schedule.exporterSecret,
            label: "sec",
            info: exporterContext,
            length: length,
            aead: aead
        )
    }
}

/// The recipient's context (RFC 9180 `ContextR`). Like the sender's context, it
/// is a reference type with a single serialized owner of the sequence state, so
/// a second handle cannot replay or skip a sequence slot independently.
public final class HPKERecipientContext: @unchecked Sendable {

    let schedule: HPKEKeySchedule
    let aead: HPKEAEAD
    private let sequenceLock = NSLock()
    private var storedSequenceNumber: [UInt8]

    init(schedule: HPKEKeySchedule, aead: HPKEAEAD, sequenceNumber: [UInt8]) {
        self.schedule = schedule
        self.aead = aead
        self.storedSequenceNumber = sequenceNumber
    }

    public var sequenceNumber: [UInt8] {
        sequenceLock.lock()
        defer { sequenceLock.unlock() }
        return storedSequenceNumber
    }

    /// Opens one ciphertext with the current sequence number and increments it.
    /// An exhausted context is refused before any open is attempted, and its
    /// state is left exhausted.
    public func open(aad: [UInt8] = [], ciphertext: [UInt8]) throws -> [UInt8] {
        sequenceLock.lock()
        defer { sequenceLock.unlock() }
        guard !sequenceIsExhausted(storedSequenceNumber) else { throw HPKEError.sequenceOverflow }
        let nonce = computeNonce(baseNonce: schedule.baseNonce, sequence: storedSequenceNumber)
        let plaintext = try HPKEAESGCM.open(
            key: schedule.key, nonce: nonce, aad: aad, ciphertext: ciphertext
        )
        try incrementSequence(&storedSequenceNumber)
        return plaintext
    }

    /// Sets the sequence number to an exact value, forward-only like the sender's:
    /// a value earlier than the current (next-unused) sequence is refused, and
    /// setting the current value itself stays allowed, so a fresh context can
    /// still be set to zero.
    public func advanceSequence(to sequence: [UInt8]) throws {
        sequenceLock.lock()
        defer { sequenceLock.unlock() }
        guard sequence.count == 12, !sequence.lexicographicallyPrecedes(storedSequenceNumber) else {
            throw HPKEError.sequenceOverflow
        }
        storedSequenceNumber = sequence
    }

    public func export(exporterContext: [UInt8], length: Int) throws -> [UInt8] {
        try HPKELabels.labeledExpand(
            prk: schedule.exporterSecret,
            label: "sec",
            info: exporterContext,
            length: length,
            aead: aead
        )
    }
}

// MARK: - Setup and single-shot API

public enum HPKESetup {

    /// `SetupBaseS(pkR, info)`: creates the sender's context and returns the
    /// encapsulated key. The ephemeral key is random unless given, so vectors can be
    /// reproduced exactly.
    public static func senderContext(
        recipientPublicKeyX963: [UInt8],
        info: [UInt8] = [],
        aead: HPKEAEAD = .aes256GCM,
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil
    ) throws -> (context: HPKESenderContext, encapsulatedKey: [UInt8]) {
        let recipientPublicKey: P256.KeyAgreement.PublicKey
        do {
            recipientPublicKey = try P256.KeyAgreement.PublicKey(x963Representation: Data(recipientPublicKeyX963))
        } catch {
            throw HPKEError.invalidPublicKey
        }
        let ephemeral = ephemeralPrivateKey ?? P256.KeyAgreement.PrivateKey()
        let (sharedSecret, encapsulatedKey) = try HPKECore.encap(
            recipientPublicKey: recipientPublicKey, ephemeral: ephemeral
        )
        let schedule = try HPKEKeySchedule.base(sharedSecret: sharedSecret, info: info, aead: aead)
        let context = HPKESenderContext(
            schedule: schedule, aead: aead, sequenceNumber: [UInt8](repeating: 0, count: 12)
        )
        return (context, encapsulatedKey)
    }

    /// `SetupBaseR(enc, skR, info)`.
    public static func recipientContext(
        encapsulatedKey: [UInt8],
        recipientPrivateKey: P256.KeyAgreement.PrivateKey,
        info: [UInt8] = [],
        aead: HPKEAEAD = .aes256GCM
    ) throws -> HPKERecipientContext {
        let sharedSecret = try HPKECore.decap(
            encapsulatedKey: encapsulatedKey, recipientPrivateKey: recipientPrivateKey
        )
        let schedule = try HPKEKeySchedule.base(sharedSecret: sharedSecret, info: info, aead: aead)
        return HPKERecipientContext(
            schedule: schedule, aead: aead, sequenceNumber: [UInt8](repeating: 0, count: 12)
        )
    }
}

#endif

/// A sealed message: the encapsulated key plus one ciphertext.
public struct HPKECiphertext: Equatable, Sendable {
    public let encapsulatedKey: [UInt8]
    public let ciphertext: [UInt8]

    public init(encapsulatedKey: [UInt8], ciphertext: [UInt8]) {
        self.encapsulatedKey = encapsulatedKey
        self.ciphertext = ciphertext
    }
}

#if os(iOS)
public typealias HPKE = SystemHPKE
#else
public enum HPKE {

    /// The suite the design names: DHKEM(P-256, HKDF-SHA256), HKDF-SHA256,
    /// AES-256-GCM (`P256_SHA256_AES_GCM_256`).
    public static let musterSuite: HPKEAEAD = .aes256GCM

    /// Single-shot `Seal(mode_base)`.
    public static func seal(
        plaintext: [UInt8],
        aad: [UInt8] = [],
        info: [UInt8] = [],
        recipientPublicKeyX963: [UInt8],
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil,
        aead: HPKEAEAD = musterSuite
    ) throws -> HPKECiphertext {
        let (setupContext, encapsulatedKey) = try HPKESetup.senderContext(
            recipientPublicKeyX963: recipientPublicKeyX963,
            info: info,
            aead: aead,
            ephemeralPrivateKey: ephemeralPrivateKey
        )
        let senderContext = setupContext
        let ciphertext = try senderContext.seal(aad: aad, plaintext: plaintext)
        return HPKECiphertext(encapsulatedKey: encapsulatedKey, ciphertext: ciphertext)
    }

    /// Single-shot `Open(mode_base)`.
    public static func open(
        _ ciphertext: HPKECiphertext,
        aad: [UInt8] = [],
        info: [UInt8] = [],
        recipientPrivateKey: P256.KeyAgreement.PrivateKey,
        aead: HPKEAEAD = musterSuite
    ) throws -> [UInt8] {
        let context = try HPKESetup.recipientContext(
            encapsulatedKey: ciphertext.encapsulatedKey,
            recipientPrivateKey: recipientPrivateKey,
            info: info,
            aead: aead
        )
        return try context.open(aad: aad, ciphertext: ciphertext.ciphertext)
    }

    /// Single-shot secret export, sender side (`SendExport`).
    public static func sendExport(
        recipientPublicKeyX963: [UInt8],
        info: [UInt8] = [],
        exporterContext: [UInt8],
        length: Int,
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil,
        aead: HPKEAEAD = musterSuite
    ) throws -> (exportedValue: [UInt8], encapsulatedKey: [UInt8]) {
        let (context, encapsulatedKey) = try HPKESetup.senderContext(
            recipientPublicKeyX963: recipientPublicKeyX963,
            info: info,
            aead: aead,
            ephemeralPrivateKey: ephemeralPrivateKey
        )
        return (try context.export(exporterContext: exporterContext, length: length), encapsulatedKey)
    }

    /// Single-shot secret export, recipient side (`ReceiveExport`).
    public static func receiveExport(
        encapsulatedKey: [UInt8],
        recipientPrivateKey: P256.KeyAgreement.PrivateKey,
        info: [UInt8] = [],
        exporterContext: [UInt8],
        length: Int,
        aead: HPKEAEAD = musterSuite
    ) throws -> [UInt8] {
        let context = try HPKESetup.recipientContext(
            encapsulatedKey: encapsulatedKey,
            recipientPrivateKey: recipientPrivateKey,
            info: info,
            aead: aead
        )
        return try context.export(exporterContext: exporterContext, length: length)
    }
}
#endif
