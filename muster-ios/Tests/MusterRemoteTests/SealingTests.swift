import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

/// The HPKE engine against RFC 9180's A.3.1 test vector: DHKEM(P-256, HKDF-SHA256),
/// HKDF-SHA256, AES-128-GCM, base mode. This is the one P-256/HKDF-SHA256 GCM suite
/// the RFC prints; the suite the design names for Muster (`P256_SHA256_AES_GCM_256`)
/// runs the same engine with AES-256-GCM, exercised by round trips below. No vector
/// in the server route spec exercises sealing bytes.
#if !os(iOS)
final class SealingTests: XCTestCase {

    // RFC 9180 A.3.1 Base Setup Information
    static let info = "4f6465206f6e2061204772656369616e2055726e" // "Ode on a Grecian Urn"
    static let skEm = "4995788ef4b9d6132b249ce59a77281493eb39af373d236a1fe415cb0c2d7beb"
    static let pkEm = "04a92719c6195d5085104f469a8b9814d5838ff72b60501e2c4466e5e67b325ac98536d7b61a1af4b78e5b7f951c0900be863c403ce65c9bfcb9382657222d18c4"
    static let skRm = "f3ce7fdae57e1a310d87f1ebbde6f328be0a99cdbcadf4d6589cf29de4b8ffd2"
    static let pkRm = "04fe8c19ce0905191ebc298a9245792531f26f0cece2460639e8bc39cb7f706a826a779b4cf969b8a0e539c7f62fb3d30ad6aa8f80e30f1d128aafd68a2ce72ea0"
    static let sharedSecret = "c0d26aeab536609a572b07695d933b589dcf363ff9d93c93adea537aeabb8cb8"
    static let keyScheduleContext = "00b88d4e6d91759e65e87c470e8b9141113e9ad5f0c8ceefc1e088c82e6980500798e486f9c9c09c9b5c753ac72d6005de254c607d1b534ed11d493ae1c1d9ac85"
    static let secret = "2eb7b6bf138f6b5aff857414a058a3f1750054a9ba1f72c2cf0684a6f20b10e1"
    static let key = "868c066ef58aae6dc589b6cfdd18f97e"
    static let baseNonce = "4e0bc5018beba4bf004cca59"
    static let exporterSecret = "14ad94af484a7ad3ef40e9f3be99ecc6fa9036df9d4920548424df127ee0d99f"

    // Encryptions: sequence number, aad, nonce, ct
    static let plaintext = "4265617574792069732074727574682c20747275746820626561757479"
    static let encryptions: [(String, String, String, String)] = [
        ("0", "436f756e742d30", "4e0bc5018beba4bf004cca59", "5ad590bb8baa577f8619db35a36311226a896e7342a6d836d8b7bcd2f20b6c7f9076ac232e3ab2523f39513434"),
        ("1", "436f756e742d31", "4e0bc5018beba4bf004cca58", "fa6f037b47fc21826b610172ca9637e82d6e5801eb31cbd3748271affd4ecb06646e0329cbdf3c3cd655b28e82"),
        ("2", "436f756e742d32", "4e0bc5018beba4bf004cca5b", "895cabfac50ce6c6eb02ffe6c048bf53b7f7be9a91fc559402cbc5b8dcaeb52b2ccc93e466c28fb55fed7a7fec"),
        ("4", "436f756e742d34", "4e0bc5018beba4bf004cca5d", "8787491ee8df99bc99a246c4b3216d3d57ab5076e18fa27133f520703bc70ec999dd36ce042e44f0c3169a6a8f"),
        ("255", "436f756e742d323535", "4e0bc5018beba4bf004ccaa6", "2ad71c85bf3f45c6eca301426289854b31448bcf8a8ccb1deef3ebd87f60848aa53c538c30a4dac71d619ee2cd"),
        ("256", "436f756e742d323536", "4e0bc5018beba4bf004ccb59", "10f179686aa2caec1758c8e554513f16472bd0a11e2a907dde0b212cbe87d74f367f8ffe5e41cd3e9962a6afb2"),
    ]

    static let exportedValues: [(String, String, String)] = [
        ("", "5e9bc3d236e1911d95e65b576a8a86d478fb827e8bdfe77b741b289890490d4d", ""),
        ("00", "6cff87658931bda83dc857e6353efe4987a201b849658d9b047aab4cf216e796", "00"),
        ("54657374436f6e74657874", "d8f1ea7942adbba7412c6d431c62d01371ea476b823eb697e1f6e6cae1dab85a", "54657374436f6e74657874"),
    ]

    private func bytes(_ hex: String) -> [UInt8] {
        Hex.decodeLowercase(hex)!
    }

    func makeContexts() throws -> (HPKESenderContext, HPKERecipientContext, [UInt8]) {
        let ephemeral = try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(bytes(Self.skEm)))
        let recipient = try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(bytes(Self.skRm)))
        let (sender, encapsulated) = try HPKESetup.senderContext(
            recipientPublicKeyX963: bytes(Self.pkRm),
            info: bytes(Self.info),
            aead: .aes128GCM,
            ephemeralPrivateKey: ephemeral
        )
        let recipientContext = try HPKESetup.recipientContext(
            encapsulatedKey: encapsulated,
            recipientPrivateKey: recipient,
            info: bytes(Self.info),
            aead: .aes128GCM
        )
        return (sender, recipientContext, encapsulated)
    }

    func testKEMEncapMatchesTheRFCSharedSecret() throws {
        let ephemeral = try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(bytes(Self.skEm)))
        let recipient = try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(bytes(Self.skRm)))
        let (sharedSecret, encapsulatedKey) = try HPKECore.encap(recipientPublicKey: recipient.publicKey, ephemeral: ephemeral)
        XCTAssertEqual(Hex.encode(sharedSecret), Self.sharedSecret)
        XCTAssertEqual(Hex.encode(encapsulatedKey), Self.pkEm)
    }

    func testKeyScheduleMatchesTheRFCValues() throws {
        let (sender, _, _) = try makeContexts()
        XCTAssertEqual(Hex.encode(sender.schedule.key), Self.key)
        XCTAssertEqual(Hex.encode(sender.schedule.baseNonce), Self.baseNonce)
        XCTAssertEqual(Hex.encode(sender.schedule.exporterSecret), Self.exporterSecret)
        XCTAssertEqual(Hex.encode(sender.schedule.secret), Self.secret)

        // key_schedule_context = mode || psk_id_hash || info_hash
        let zeros = [UInt8](repeating: 0, count: 32)
        let pskIDHash = HPKELabels.labeledExtract(salt: zeros, label: "psk_id_hash", ikm: [], aead: .aes128GCM)
        let infoHash = HPKELabels.labeledExtract(salt: zeros, label: "info_hash", ikm: bytes(Self.info), aead: .aes128GCM)
        XCTAssertEqual(Hex.encode([0x00] + pskIDHash + infoHash), Self.keyScheduleContext)
    }

    func testRFCSequencesAndCiphertexts() throws {
        let (initialSender, initialRecipient, _) = try makeContexts()
        var sender = initialSender
        var recipient = initialRecipient
        let plaintextBytes = bytes(Self.plaintext)

        var previousSequence: Int = -1
        for (sequenceHex, aadHex, nonceHex, ctHex) in Self.encryptions {
            let sequence = Int(sequenceHex)!
            if sequence != previousSequence + 1 {
                // The RFC vector skips sequence numbers; advance to it exactly.
                var seq = [UInt8](repeating: 0, count: 12)
                seq[11] = UInt8(sequence & 0xFF)
                seq[10] = UInt8((sequence >> 8) & 0xFF)
                try sender.advanceSequence(to: seq)
                try recipient.advanceSequence(to: seq)
            }
            previousSequence = sequence

            let ct = try sender.seal(aad: bytes(aadHex), plaintext: plaintextBytes)
            XCTAssertEqual(Hex.encode(ct), ctHex, "sequence \(sequence)")
            let opened = try recipient.open(aad: bytes(aadHex), ciphertext: ct)
            XCTAssertEqual(opened, plaintextBytes, "sequence \(sequence)")
            _ = nonceHex // covered by testRFCNoncesMatchPerSequence
        }
    }

    func testAdvanceSequenceToZeroMatchesRecipient() throws {
        let (initialSender, initialRecipient, _) = try makeContexts()
        var sender = initialSender
        var recipient = initialRecipient
        let zero = [UInt8](repeating: 0, count: 12)
        try sender.advanceSequence(to: zero)
        try recipient.advanceSequence(to: zero)
        XCTAssertEqual(sender.sequenceNumber, zero)
        XCTAssertEqual(recipient.sequenceNumber, zero)
        let plaintextBytes = bytes(Self.plaintext)
        let ct = try sender.seal(aad: [], plaintext: plaintextBytes)
        let opened = try recipient.open(aad: [], ciphertext: ct)
        XCTAssertEqual(opened, plaintextBytes)
    }

    func testAdvanceSequenceRefusesRegressionAfterUse() throws {
        let (initialSender, initialRecipient, _) = try makeContexts()
        var sender = initialSender
        var recipient = initialRecipient
        let zero = [UInt8](repeating: 0, count: 12)
        // Sealing and opening each consume sequence zero; both contexts now sit
        // at sequence one, the next unused value.
        let plaintextBytes = bytes(Self.plaintext)
        let ct = try sender.seal(aad: [], plaintext: plaintextBytes)
        let opened = try recipient.open(aad: [], ciphertext: ct)
        XCTAssertEqual(opened, plaintextBytes)
        // Resetting either context to the already-used zero would reuse its
        // nonce (sender) or replay its slot (recipient), so both refuse and
        // keep their current sequence.
        XCTAssertThrowsError(try sender.advanceSequence(to: zero)) { error in
            XCTAssertEqual(error as? HPKEError, .sequenceOverflow)
        }
        XCTAssertThrowsError(try recipient.advanceSequence(to: zero)) { error in
            XCTAssertEqual(error as? HPKEError, .sequenceOverflow)
        }
        XCTAssertEqual(sender.sequenceNumber, [UInt8](repeating: 0, count: 11) + [1])
        XCTAssertEqual(recipient.sequenceNumber, [UInt8](repeating: 0, count: 11) + [1])
        // A forward jump from the current value still works.
        var later = [UInt8](repeating: 0, count: 12)
        later[11] = 4
        try sender.advanceSequence(to: later)
        XCTAssertEqual(sender.sequenceNumber, later)
    }

    func testRFCNoncesMatchPerSequence() throws {
        // base_nonce XOR the big-endian sequence, exactly as the RFC prints.
        let base = bytes(Self.baseNonce)
        let expectations: [(Int, String)] = [
            (0, "4e0bc5018beba4bf004cca59"),
            (1, "4e0bc5018beba4bf004cca58"),
            (2, "4e0bc5018beba4bf004cca5b"),
            (4, "4e0bc5018beba4bf004cca5d"),
            (255, "4e0bc5018beba4bf004ccaa6"),
            (256, "4e0bc5018beba4bf004ccb59"),
        ]
        for (sequence, expected) in expectations {
            var seq = [UInt8](repeating: 0, count: 12)
            seq[11] = UInt8(sequence & 0xFF)
            seq[10] = UInt8((sequence >> 8) & 0xFF)
            XCTAssertEqual(Hex.encode(computeNonce(baseNonce: base, sequence: seq)), expected)
        }
    }

    func testRFCExportedValues() throws {
        let (sender, recipient, _) = try makeContexts()
        for (contextHex, expected, _) in Self.exportedValues {
            XCTAssertEqual(Hex.encode(try sender.export(exporterContext: bytes(contextHex), length: 32)), expected)
            XCTAssertEqual(Hex.encode(try recipient.export(exporterContext: bytes(contextHex), length: 32)), expected)
        }
        XCTAssertThrowsError(try sender.export(exporterContext: [], length: 255 * 32 + 1))
    }

    func testSingleShotSealOpenWithTheMusterSuite() throws {
        let recipient = P256.KeyAgreement.PrivateKey()
        let recipientX963 = Array(recipient.publicKey.x963Representation)
        let plaintext = Array("sealed to the reading key".utf8)
        let aad = Array("muster-reading/1".utf8)

        let sealed = try HPKE.seal(
            plaintext: plaintext, aad: aad, info: aad,
            recipientPublicKeyX963: recipientX963,
            ephemeralPrivateKey: nil,
            aead: .aes256GCM
        )
        let opened = try HPKE.open(
            sealed, aad: aad, info: aad, recipientPrivateKey: recipient, aead: .aes256GCM
        )
        XCTAssertEqual(opened, plaintext)
        XCTAssertEqual(sealed.encapsulatedKey.count, 65)
        XCTAssertEqual(sealed.encapsulatedKey[0], 0x04)

        // A different key cannot open it; a flipped ciphertext bit fails closed.
        let stranger = P256.KeyAgreement.PrivateKey()
        XCTAssertThrowsError(try HPKE.open(sealed, aad: aad, info: aad, recipientPrivateKey: stranger, aead: .aes256GCM))
        var flippedBytes = sealed.ciphertext
        flippedBytes[0] ^= 0x01
        let flipped = HPKECiphertext(encapsulatedKey: sealed.encapsulatedKey, ciphertext: flippedBytes)
        XCTAssertThrowsError(try HPKE.open(flipped, aad: aad, info: aad, recipientPrivateKey: recipient, aead: .aes256GCM))
        // A different aad fails the tag.
        XCTAssertThrowsError(try HPKE.open(sealed, aad: [], info: aad, recipientPrivateKey: recipient, aead: .aes256GCM))
    }

    func testDeterministicEphemeralReproducesCiphertext() throws {
        let recipient = P256.KeyAgreement.PrivateKey()
        let recipientX963 = Array(recipient.publicKey.x963Representation)
        let ephemeral = P256.KeyAgreement.PrivateKey()
        let plaintext = Array("twice".utf8)
        let first = try HPKE.seal(
            plaintext: plaintext, recipientPublicKeyX963: recipientX963,
            ephemeralPrivateKey: ephemeral, aead: .aes256GCM
        )
        let second = try HPKE.seal(
            plaintext: plaintext, recipientPublicKeyX963: recipientX963,
            ephemeralPrivateKey: ephemeral, aead: .aes256GCM
        )
        XCTAssertEqual(first, second)
        let third = try HPKE.seal(
            plaintext: plaintext, recipientPublicKeyX963: recipientX963,
            ephemeralPrivateKey: P256.KeyAgreement.PrivateKey(), aead: .aes256GCM
        )
        XCTAssertNotEqual(first.encapsulatedKey, third.encapsulatedKey)
    }

    func testExportedSecretAgreesBetweenSides() throws {
        let recipient = P256.KeyAgreement.PrivateKey()
        let recipientX963 = Array(recipient.publicKey.x963Representation)
        let (sent, encapsulated) = try HPKE.sendExport(
            recipientPublicKeyX963: recipientX963,
            info: [],
            exporterContext: Array("muster-seal/1".utf8),
            length: 32
        )
        let received = try HPKE.receiveExport(
            encapsulatedKey: encapsulated,
            recipientPrivateKey: recipient,
            info: [],
            exporterContext: Array("muster-seal/1".utf8),
            length: 32
        )
        XCTAssertEqual(sent, received)
        XCTAssertEqual(sent.count, 32)
    }

    func testIncrementSequenceRejectsExhaustionBeforeMutating() throws {
        let exhausted = [UInt8](repeating: 0xFF, count: 12)
        var sequence = exhausted
        // Repeated calls throw the same error against the same state: the
        // bytes are never wrapped to zero on the way to the throw.
        for _ in 0..<3 {
            XCTAssertThrowsError(try incrementSequence(&sequence)) { error in
                XCTAssertEqual(error as? HPKEError, .sequenceOverflow)
            }
            XCTAssertEqual(sequence, exhausted)
        }
        // The last usable value increments into the exhausted state, and from
        // there the same refusal holds.
        var last = [UInt8](repeating: 0xFF, count: 12)
        last[11] = 0xFE
        try incrementSequence(&last)
        XCTAssertEqual(last, exhausted)
        XCTAssertThrowsError(try incrementSequence(&last)) { error in
            XCTAssertEqual(error as? HPKEError, .sequenceOverflow)
        }
        XCTAssertEqual(last, exhausted)
    }

    func testExhaustedContextsRejectBeforeSealingOrOpening() throws {
        let (sender, recipient, _) = try makeContexts()
        let exhausted = [UInt8](repeating: 0xFF, count: 12)
        try sender.advanceSequence(to: exhausted)
        try recipient.advanceSequence(to: exhausted)
        let plaintextBytes = bytes(Self.plaintext)
        // Sealing is refused before anything is sealed, and repeated calls
        // keep refusing against the unchanged, still-exhausted state.
        for _ in 0..<2 {
            XCTAssertThrowsError(try sender.seal(aad: [], plaintext: plaintextBytes)) { error in
                XCTAssertEqual(error as? HPKEError, .sequenceOverflow)
            }
            XCTAssertEqual(sender.sequenceNumber, exhausted)
        }
        // Opening is refused before any open is attempted: against a real
        // ciphertext the error is the sequence refusal, not an open failure.
        let (freshSender, _, _) = try makeContexts()
        let ciphertext = try freshSender.seal(aad: [], plaintext: plaintextBytes)
        for _ in 0..<2 {
            XCTAssertThrowsError(try recipient.open(aad: [], ciphertext: ciphertext)) { error in
                XCTAssertEqual(error as? HPKEError, .sequenceOverflow)
            }
            XCTAssertEqual(recipient.sequenceNumber, exhausted)
        }
    }

    func testSenderHandlesShareOneSequence() throws {
        let (sender, recipient, _) = try makeContexts()
        // A second handle on the same sender — the copy a value type would
        // have made — drives the one shared sequence, so it cannot seal again
        // with a sequence the first handle already spent.
        let secondHandle = sender
        let plaintextBytes = bytes(Self.plaintext)
        let first = try sender.seal(aad: [], plaintext: plaintextBytes)
        let second = try secondHandle.seal(aad: [], plaintext: plaintextBytes)
        XCTAssertNotEqual(first, second)
        XCTAssertEqual(sender.sequenceNumber, [UInt8](repeating: 0, count: 11) + [2])
        XCTAssertEqual(secondHandle.sequenceNumber, sender.sequenceNumber)
        // Both ciphertexts open in order on the recipient.
        XCTAssertEqual(try recipient.open(aad: [], ciphertext: first), plaintextBytes)
        XCTAssertEqual(try recipient.open(aad: [], ciphertext: second), plaintextBytes)
    }

    func testBadInputsFailClosed() throws {
        XCTAssertThrowsError(
            try HPKE.seal(plaintext: [], recipientPublicKeyX963: [0x04], aead: .aes256GCM)
        )
        let recipient = P256.KeyAgreement.PrivateKey()
        XCTAssertThrowsError(
            try HPKE.open(
                HPKECiphertext(encapsulatedKey: [0x02] + [UInt8](repeating: 1, count: 64), ciphertext: []),
                recipientPrivateKey: recipient,
                aead: .aes256GCM
            )
        )
    }
}
#endif
