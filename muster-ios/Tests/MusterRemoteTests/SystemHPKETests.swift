#if canImport(CryptoKit)
import CryptoKit
import XCTest
@testable import MusterRemote

final class SystemHPKETests: XCTestCase {
    func testSystemAndPublisherWireFormatsAgreeInBothDirections() throws {
        let recipient = P256.KeyAgreement.PrivateKey()
        let publicKey = Array(recipient.publicKey.x963Representation)
        let info = Array("muster-reading/1".utf8)
        let header = Array("test header".utf8)
        let report = Array("verified reading".utf8)
        let fromPublisher = try MusterRemote.HPKE.seal(
            plaintext: report, aad: header, info: info, recipientPublicKeyX963: publicKey
        )
        XCTAssertEqual(try SystemHPKE.open(
            fromPublisher, aad: header, info: info, recipientPrivateKey: recipient
        ), report)
        let fromPhone = try SystemHPKE.seal(
            plaintext: report, aad: header, info: info, recipientPublicKeyX963: publicKey
        )
        XCTAssertEqual(try MusterRemote.HPKE.open(
            fromPhone, aad: header, info: info, recipientPrivateKey: recipient
        ), report)
        XCTAssertThrowsError(try SystemHPKE.open(
            fromPublisher, aad: [], info: info, recipientPrivateKey: recipient
        ))
        XCTAssertThrowsError(try SystemHPKE.open(
            fromPublisher, aad: header, info: [], recipientPrivateKey: recipient
        ))
        XCTAssertThrowsError(try SystemHPKE.seal(
            plaintext: report, recipientPublicKeyX963: publicKey, ephemeralPrivateKey: .init()
        ))
    }
}
#endif
