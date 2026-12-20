import Foundation
import MusterPairing
import MusterRemote
import XCTest

/// Every shape the pairing screen can be handed: the document MusterRemote writes, and
/// each refusal the phone must answer without pairing anything.
final class PairingPayloadTests: XCTestCase {

    private func ownerKey() throws -> P256PublicKeySPKI {
        try P256SigningKey().publicKey
    }

    private func document(_ members: [(String, String)]) -> String {
        "{" + members.map { "\"\($0.0)\":\"\($0.1)\"" }.joined(separator: ",") + "}"
    }

    private func members(
        ownerKey: P256PublicKeySPKI,
        contract: String = PairingPayload.contract,
        hubURL: String = "https://hub.example.test",
        fingerprint: String? = nil,
        token: String = String(repeating: "t", count: 40)
    ) -> [(String, String)] {
        [
            ("contract", contract),
            ("hubURL", hubURL),
            ("ownerKey", ownerKey.base64url),
            ("ownerKeyFingerprint", fingerprint ?? ownerKey.fingerprintHex),
            ("pairingToken", token),
        ]
    }

    private func refusal(
        _ text: String, file: StaticString = #filePath, line: UInt = #line
    ) -> PairingPayloadError? {
        do {
            _ = try PairingPayload.parse(text: text)
            XCTFail("Expected a refusal for \(text.prefix(40))", file: file, line: line)
            return nil
        } catch let error as PairingPayloadError {
            return error
        } catch {
            XCTFail("Unexpected error \(error)", file: file, line: line)
            return nil
        }
    }

    // MARK: - Accepted shapes

    func testReadsTheDocumentMusterRemoteWrites() throws {
        let key = try ownerKey()
        let code = try PairingCode(
            hubURL: URL(string: "https://hub.example.test")!,
            ownerKey: key,
            ownerKeyFingerprint: key.fingerprintHex,
            pairingToken: String(repeating: "t", count: 40)
        )
        let bytes = try code.encodedBytes()

        let fromBytes = try PairingPayload.parse(bytes: bytes)
        let fromData = try PairingPayload.parse(data: Data(bytes))
        let fromText = try PairingPayload.parse(text: String(decoding: bytes, as: UTF8.self))

        XCTAssertEqual(fromBytes, fromData)
        XCTAssertEqual(fromBytes, fromText)
        XCTAssertEqual(fromBytes.hubURL, URL(string: "https://hub.example.test"))
        XCTAssertEqual(fromBytes.ownerKeyBase64URL, key.base64url)
        XCTAssertEqual(fromBytes.ownerKeyFingerprint, key.fingerprintHex)
        XCTAssertEqual(fromBytes.ownerKeyFingerprint.count, 64)
        XCTAssertEqual(fromBytes.pairingToken, code.pairingToken)
    }

    func testReadsAPastedLineWithSurroundingWhitespace() throws {
        let key = try ownerKey()
        let text = document(members(ownerKey: key))
        let parsed = try PairingPayload.parse(text: "\n  \(text) \t\n")
        XCTAssertEqual(parsed.ownerKeyFingerprint, key.fingerprintHex)
    }

    func testComparisonFingerprintKeepsEveryCharacter() throws {
        let key = try ownerKey()
        let parsed = try PairingPayload.parse(text: document(members(ownerKey: key)))
        let lines = parsed.comparisonFingerprint.split(separator: "\n")
        XCTAssertEqual(lines.count, 2)
        for line in lines {
            let groups = line.split(separator: " ")
            XCTAssertEqual(groups.count, 8)
            for group in groups { XCTAssertEqual(group.count, 4) }
        }
        let stripped = parsed.comparisonFingerprint
            .replacingOccurrences(of: " ", with: "")
            .replacingOccurrences(of: "\n", with: "")
        XCTAssertEqual(stripped, key.fingerprintHex.uppercased())
        XCTAssertEqual(stripped.count, 64)
    }

    // MARK: - Refused shapes

    func testRefusesNothingScannedOrPasted() {
        XCTAssertEqual(refusal(""), .empty)
        XCTAssertEqual(refusal("   \n\t "), .empty)
        XCTAssertThrowsError(try PairingPayload.parse(bytes: [])) { error in
            XCTAssertEqual(error as? PairingPayloadError, .empty)
        }
    }

    func testRefusesALinkOrAnyOtherURI() {
        XCTAssertEqual(refusal("https://example.test/pair"), .wrongScheme)
        XCTAssertEqual(refusal("muster-pair://code"), .wrongScheme)
        XCTAssertEqual(refusal("muster-pair:1:abc"), .wrongScheme)
        XCTAssertEqual(refusal("mailto:owner@example.test"), .wrongScheme)
    }

    func testRefusesAnotherContractOrVersion() throws {
        let key = try ownerKey()
        XCTAssertEqual(refusal(document(members(ownerKey: key, contract: "muster-pair/2"))), .wrongVersion)
        XCTAssertEqual(refusal(document(members(ownerKey: key, contract: "muster-fixture/1"))), .wrongVersion)
        XCTAssertEqual(refusal(document(members(ownerKey: key, contract: ""))), .wrongVersion)
    }

    func testRefusesAnythingThatIsNotThePairingObject() throws {
        let key = try ownerKey()
        XCTAssertEqual(refusal("hello"), .unreadable)
        XCTAssertEqual(refusal("[]"), .unreadable)
        XCTAssertEqual(refusal("{\"contract\":\"muster-pair/1\""), .unreadable)
        XCTAssertEqual(refusal(document(members(ownerKey: key) + [("extra", "1")])), .unreadable)
        XCTAssertEqual(refusal(document(Array(members(ownerKey: key).dropLast()))), .unreadable)
        let duplicated = document(members(ownerKey: key)) + "}"
        XCTAssertEqual(refusal(duplicated), .unreadable)
        let repeatedKey = "{" + members(ownerKey: key)
            .map { "\"\($0.0)\":\"\($0.1)\"" }
            .joined(separator: ",") + ",\"contract\":\"muster-pair/1\"}"
        XCTAssertEqual(refusal(repeatedKey), .unreadable)
    }

    func testRefusesAnOversizedInput() throws {
        let key = try ownerKey()
        let padded = document(members(ownerKey: key, hubURL: "https://hub.example.test/" + String(repeating: "a", count: 4_096)))
        XCTAssertGreaterThan(padded.utf8.count, PairingPayload.maximumBytes)
        XCTAssertEqual(refusal(padded), .tooLarge)
    }

    func testRefusesAHubAddressThatIsNotHTTPS() throws {
        let key = try ownerKey()
        XCTAssertEqual(refusal(document(members(ownerKey: key, hubURL: "http://hub.example.test"))), .insecureHubURL)
        XCTAssertEqual(refusal(document(members(ownerKey: key, hubURL: "http://127.0.0.1:8080"))), .insecureHubURL)
        XCTAssertEqual(refusal(document(members(ownerKey: key, hubURL: "hub.example.test"))), .insecureHubURL)
        XCTAssertEqual(refusal(document(members(ownerKey: key, hubURL: ""))), .insecureHubURL)
    }

    func testRefusesAnOwnerKeyMusterCannotRead() throws {
        let key = try ownerKey()
        let broken = members(ownerKey: key).map { $0.0 == "ownerKey" ? ("ownerKey", "not base64url!") : $0 }
        XCTAssertEqual(refusal(document(broken)), .badOwnerKey)
        let short = members(ownerKey: key).map { $0.0 == "ownerKey" ? ("ownerKey", Base64URL.encode([1, 2, 3])) : $0 }
        XCTAssertEqual(refusal(document(short)), .badOwnerKey)
    }

    func testRefusesAShortOrNonHexFingerprint() throws {
        let key = try ownerKey()
        XCTAssertEqual(
            refusal(document(members(ownerKey: key, fingerprint: String(key.fingerprintHex.dropLast())))),
            .badOwnerFingerprint
        )
        XCTAssertEqual(
            refusal(document(members(ownerKey: key, fingerprint: key.fingerprintHex.uppercased()))),
            .badOwnerFingerprint
        )
        XCTAssertEqual(
            refusal(document(members(ownerKey: key, fingerprint: String(repeating: "g", count: 64)))),
            .badOwnerFingerprint
        )
        XCTAssertEqual(refusal(document(members(ownerKey: key, fingerprint: ""))), .badOwnerFingerprint)
    }

    func testRefusesAFingerprintThatDoesNotMatchTheKey() throws {
        let key = try ownerKey()
        let other = try ownerKey()
        XCTAssertNotEqual(key.fingerprintHex, other.fingerprintHex)
        XCTAssertEqual(
            refusal(document(members(ownerKey: key, fingerprint: other.fingerprintHex))),
            .fingerprintMismatch
        )
        XCTAssertEqual(
            refusal(document(members(ownerKey: key, fingerprint: String(repeating: "0", count: 64)))),
            .fingerprintMismatch
        )
    }

    func testRefusesAPairingTokenOutsideTheAcceptedShape() throws {
        let key = try ownerKey()
        XCTAssertEqual(
            refusal(document(members(ownerKey: key, token: String(repeating: "t", count: 31)))),
            .badPairingToken
        )
        XCTAssertEqual(
            refusal(document(members(ownerKey: key, token: String(repeating: "t", count: 129)))),
            .badPairingToken
        )
        XCTAssertEqual(refusal(document(members(ownerKey: key, token: "has a space"))), .badPairingToken)
        XCTAssertEqual(refusal(document(members(ownerKey: key, token: ""))), .badPairingToken)
    }
}
