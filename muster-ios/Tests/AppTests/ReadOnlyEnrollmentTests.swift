import Foundation
@testable import MusterIOS
import MusterRemote
import XCTest

private actor RedemptionCapture: HubHTTPTransport {
    let response: String
    private(set) var request: HubHTTPRequest?
    init(_ response: String) { self.response = response }
    func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
        self.request = request
        return HubHTTPResponse(statusCode: 200, body: Data(response.utf8))
    }
}

@MainActor
final class ReadOnlyEnrollmentTests: XCTestCase {
    func testUnpairedRefreshSkipsKeychainUntilEnrollmentChanges() async {
        let store = CompanionStore(receiptArchiveURL: nil)
        var reads = 0
        let connection = ReadOnlyConnection {
            reads += 1
            return nil
        }
        await connection.restore(store)
        await connection.refresh(store)
        await connection.refresh(store)
        XCTAssertEqual(reads, 1)
        XCTAssertFalse(connection.enrolled)
        XCTAssertFalse(connection.busy)
    }

    func testRestoredEnrollmentReenablesRefreshAfterUnpairedLaunch() async throws {
        let store = CompanionStore(receiptArchiveURL: nil)
        let saved = try example()
        var reads = 0
        let connection = ReadOnlyConnection {
            reads += 1
            switch reads {
            case 1: return nil
            case 2: return saved
            default: throw EnrollmentError.unavailable
            }
        }
        await connection.restore(store)
        await connection.refresh(store)
        XCTAssertEqual(reads, 1)
        await connection.restore(store)
        XCTAssertTrue(connection.enrolled)
        await connection.refresh(store)
        XCTAssertEqual(reads, 3)
        XCTAssertFalse(connection.busy)
    }

    func testLockedKeychainRetriesUntilAbsenceIsConfirmed() async {
        let store = CompanionStore(receiptArchiveURL: nil)
        var reads = 0
        let connection = ReadOnlyConnection {
            reads += 1
            if reads == 1 { throw EnrollmentError.unavailable }
            return nil
        }
        await connection.restore(store)
        XCTAssertFalse(connection.status.isEmpty)
        await connection.refresh(store)
        await connection.refresh(store)
        XCTAssertEqual(reads, 2)
        XCTAssertTrue(connection.status.isEmpty)
    }

    private func example() throws -> ReadOnlyEnrollment {
        let device = ReadOnlyEnrollment.PublicDevice(deviceId: "d-000000000000000000000000", name: "Test Device",
                        approvalKey: "approval", requestKey: "request", readingKey: "reading", notificationKey: "notification")
        return ReadOnlyEnrollment(hub: try XCTUnwrap(URL(string: "https://hub.invalid")), owner: "owner",
                    device: device, approvalReference: Data(), requestReference: Data(), readingScalar: Data(),
                    notificationScalar: Data(), readBearer: "read-test-only", pendingInvite: "invite-test-only")
    }

    func testBundleFingerprintCoversAllFourRolesInWireOrder() throws {
        let fingerprint = try example().device.comparisonFingerprint
        XCTAssertEqual(fingerprint.filter { !$0.isWhitespace }.lowercased(),
                       "e7930e71edbc83b9aa7a2687bc94e5145c3f4d292f02c17ac4de1fb4093e9bf4")
    }

    func testRedemptionContainsOnlyPublicRegistrationAndDigest() async throws {
        let record = try example()
        let capture = RedemptionCapture(#"{"ok":true,"deviceId":"d-000000000000000000000000"}"#)
        try await ReadOnlyConnection.redeem(record, transport: capture)
        let captured = await capture.request
        let request = try XCTUnwrap(captured)
        XCTAssertEqual(request.method, "POST")
        XCTAssertEqual(request.url.absoluteString, "https://hub.invalid/v1/pairings/redeem")
        XCTAssertEqual(request.headers["Authorization"], "Bearer invite-test-only")
        let bytes = try XCTUnwrap(request.body)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: bytes) as? [String: Any])
        XCTAssertEqual(Set(json.keys), ["device", "readTokenSHA256"])
        XCTAssertEqual(json["readTokenSHA256"] as? String, "b889c89a80c134a78f674ae0cd50e9efefd2810bb7a4c12c9e0026c3e203544b")
        let device = try XCTUnwrap(json["device"] as? [String: String])
        XCTAssertEqual(Set(device.keys), ["deviceId", "name", "approvalKey", "requestKey", "readingKey", "notificationKey"])
        XCTAssertFalse(String(decoding: bytes, as: UTF8.self).contains(record.readBearer))
        let wrongDevice = RedemptionCapture(#"{"ok":true,"deviceId":"another-device"}"#)
        do {
            try await ReadOnlyConnection.redeem(record, transport: wrongDevice)
            XCTFail("An acknowledgement must name the exact device.")
        } catch EnrollmentError.invalidReply {}
    }

    func testReaderRejectsForeignOriginAndWritesBeforeOpeningAConnection() async throws {
        let record = try example()
        let transport = TLSReadingTransport(base: record.hub, deviceID: record.device.deviceId)
        for (method, path) in [("GET", "https://other.invalid/v1/trust-chains/latest"),
                               ("POST", "https://hub.invalid/v1/jobs"),
                               ("GET", "https://hub.invalid/v1/envelopes/another-device")] {
            do {
                _ = try await transport.send(HubHTTPRequest(method: method, url: XCTUnwrap(URL(string: path))))
                XCTFail("Unexpected network permission.")
            } catch EnrollmentError.invalidHub {} catch EnrollmentError.scope {}
        }
    }
}
