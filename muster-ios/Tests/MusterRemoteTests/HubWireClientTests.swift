import Foundation
import XCTest
@testable import MusterRemote

final class HubWireClientTests: XCTestCase {

    private final class StubTransport: HubHTTPTransport, @unchecked Sendable {
        private let lock = NSLock()
        private var responses: [HubHTTPResponse]
        private(set) var requests: [HubHTTPRequest] = []

        init(responses: [HubHTTPResponse]) {
            self.responses = responses
        }

        func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
            lock.lock()
            defer { lock.unlock() }
            requests.append(request)
            guard !responses.isEmpty else {
                throw HubWireError.transportFailure
            }
            return responses.removeFirst()
        }
    }

    private let validDeviceId = "d-ae9428d695e414bcefc0ef5b"
    private let validRequestId = "0123456789abcdef0123456789abcdef"
    private let validResultToken = String(repeating: "a", count: 64)
    private let validFingerprint = String(repeating: "f", count: 64)

    func testBaseURLSecurityValidation() throws {
        let transport = StubTransport(responses: [])
        XCTAssertThrowsError(try HubWireClient(
            baseURL: URL(string: "http://hub.example.com")!,
            bearerTokenProvider: { "tok" },
            transport: transport
        )) { error in
            XCTAssertEqual(error as? HubWireError, .insecureBaseURL)
        }
        XCTAssertThrowsError(try HubWireClient(
            baseURL: URL(string: "http://127.0.0.1:8080")!,
            allowLoopbackHTTP: false,
            bearerTokenProvider: { "tok" },
            transport: transport
        )) { error in
            XCTAssertEqual(error as? HubWireError, .insecureBaseURL)
        }
        _ = try HubWireClient(
            baseURL: URL(string: "http://127.0.0.1:8080")!,
            allowLoopbackHTTP: true,
            bearerTokenProvider: { "tok" },
            transport: transport
        )
        _ = try HubWireClient(
            baseURL: URL(string: "https://hub.example.com")!,
            bearerTokenProvider: { "tok" },
            transport: transport
        )
    }

    func testFetchEnvelopes200And304ETag() async throws {
        let blob = Data("opaque-envelope-bytes".utf8)
        let okBody = Data("""
        {"envelopes":[{"id":7,"created_at":"2026-12-18T12:00:00Z","blob":"\(blob.base64EncodedString())"}],"cursor":7}
        """.utf8)
        let transport = StubTransport(responses: [
            HubHTTPResponse(statusCode: 200, headers: ["ETag": "\"e\(validDeviceId)-7\""], body: okBody),
            HubHTTPResponse(statusCode: 304, headers: ["ETag": "\"e\(validDeviceId)-7\""], body: Data()),
        ])
        let client = try HubWireClient(
            baseURL: URL(string: "https://hub.example.com")!,
            bearerTokenProvider: { "bearer-value" },
            transport: transport
        )

        let first = try await client.fetchEnvelopes(deviceId: validDeviceId, since: 0, waitSeconds: 10)
        XCTAssertEqual(
            first,
            .ok(
                value: HubEnvelopeBatch(
                    envelopes: [HubStoredEnvelope(id: 7, createdAt: "2026-12-18T12:00:00Z", blob: blob)],
                    cursor: 7
                ),
                etag: "\"e\(validDeviceId)-7\""
            )
        )
        XCTAssertEqual(transport.requests[0].headers["Authorization"], "Bearer bearer-value")
        XCTAssertEqual(
            transport.requests[0].url.absoluteString,
            "https://hub.example.com/v1/envelopes/\(validDeviceId)?since=0&wait=10"
        )

        let second = try await client.fetchEnvelopes(
            deviceId: validDeviceId,
            since: 7,
            waitSeconds: 0,
            ifNoneMatch: "\"e\(validDeviceId)-7\""
        )
        XCTAssertEqual(second, .notModified(etag: "\"e\(validDeviceId)-7\""))
        XCTAssertEqual(transport.requests[1].headers["If-None-Match"], "\"e\(validDeviceId)-7\"")
    }

    func testFetchLatestTrustChainAndReadRequestsAndRegistration() async throws {
        let chainBlob = Data("signed-trust-chain".utf8)
        let transport = StubTransport(responses: [
            HubHTTPResponse(
                statusCode: 200,
                headers: ["ETag": "\"t4\""],
                body: Data("""
                {"id":4,"created_at":"2026-12-18T12:00:00Z","blob":"\(chainBlob.base64EncodedString())"}
                """.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"ok":true,"id":19,"class":"read request","executor_id":"mac-bridge"}"#.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data("""
                {"ok":true,"id":"\(validDeviceId)","added_at":"2026-12-18T12:01:00Z"}
                """.utf8)
            ),
        ])
        let client = try HubWireClient(
            baseURL: URL(string: "https://hub.example.com")!,
            bearerTokenProvider: { "tok" },
            transport: transport
        )

        let chain = try await client.fetchLatestTrustChain()
        XCTAssertEqual(
            chain,
            .ok(
                value: HubTrustChainBlob(id: 4, createdAt: "2026-12-18T12:00:00Z", blob: chainBlob),
                etag: "\"t4\""
            )
        )

        let receipt = try await client.enqueueReadRequest(
            executorId: "mac-bridge",
            deviceId: validDeviceId,
            sealedBlob: Data("sealed-read-req".utf8)
        )
        XCTAssertEqual(receipt, HubEnqueueReceipt(id: 19, jobClass: "read request", executorId: "mac-bridge"))

        let reg = try await client.registerDevice(deviceId: validDeviceId, publicKeyFingerprint: validFingerprint)
        XCTAssertEqual(reg, HubDeviceRegistration(id: validDeviceId, addedAt: "2026-12-18T12:01:00Z"))
    }

    func testRecoverableJobSubmissionAndAllResultStates() async throws {
        let resultBlob = Data("signed-sealed-answer".utf8)
        let transport = StubTransport(responses: [
            HubHTTPResponse(
                statusCode: 200,
                body: Data("""
                {"ok":true,"request_id":"\(validRequestId)","device_id":"\(validDeviceId)"}
                """.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data("""
                {"device_id":"\(validDeviceId)","request_id":"\(validRequestId)","delivery":"pending"}
                """.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data("""
                {"device_id":"\(validDeviceId)","request_id":"\(validRequestId)","delivery":"available","completed_at":"2026-12-18T12:05:00Z","result_blob":"\(resultBlob.base64EncodedString())"}
                """.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data("""
                {"device_id":"\(validDeviceId)","request_id":"\(validRequestId)","delivery":"expired","completed_at":"2026-12-18T12:05:00Z"}
                """.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data("""
                {"device_id":"\(validDeviceId)","request_id":"\(validRequestId)","delivery":"cancelled"}
                """.utf8)
            ),
            HubHTTPResponse(
                statusCode: 409,
                body: Data(#"{"error":"request_conflict"}"#.utf8)
            ),
        ])
        let client = try HubWireClient(
            baseURL: URL(string: "https://hub.example.com")!,
            bearerTokenProvider: { "tok" },
            transport: transport
        )

        let submitted = try await client.submitRecoverableJob(
            deviceId: validDeviceId,
            requestId: validRequestId,
            executorId: "server-exec",
            jobClass: .changeJob,
            sealedBlob: Data("sealed-job".utf8),
            resultToken: validResultToken
        )
        XCTAssertEqual(submitted, HubRecoverableSubmission(requestId: validRequestId, deviceId: validDeviceId))
        XCTAssertEqual(transport.requests[0].headers[HubWireClient.resultTokenHeader], validResultToken)

        let pending = try await client.fetchRecoverableResult(
            requestId: validRequestId,
            deviceId: validDeviceId,
            resultToken: validResultToken
        )
        XCTAssertEqual(pending.delivery, .pending)
        XCTAssertEqual(
            transport.requests[1].url.absoluteString,
            "https://hub.example.com/v1/recoverable-jobs/\(validRequestId)/result?device-id=\(validDeviceId)"
        )

        let available = try await client.fetchRecoverableResult(
            requestId: validRequestId,
            deviceId: validDeviceId,
            resultToken: validResultToken
        )
        XCTAssertEqual(available.delivery, .available(completedAt: "2026-12-18T12:05:00Z", resultBlob: resultBlob))

        let expired = try await client.fetchRecoverableResult(
            requestId: validRequestId,
            deviceId: validDeviceId,
            resultToken: validResultToken
        )
        XCTAssertEqual(expired.delivery, .expired(completedAt: "2026-12-18T12:05:00Z"))

        let cancelled = try await client.fetchRecoverableResult(
            requestId: validRequestId,
            deviceId: validDeviceId,
            resultToken: validResultToken
        )
        XCTAssertEqual(cancelled.delivery, .cancelled)

        do {
            _ = try await client.submitRecoverableJob(
                deviceId: validDeviceId,
                requestId: validRequestId,
                executorId: "server-exec",
                jobClass: .changeJob,
                sealedBlob: Data("different-job".utf8),
                resultToken: validResultToken
            )
            XCTFail("Expected server refusal")
        } catch let error as HubWireError {
            XCTAssertEqual(error, .serverRefusal(statusCode: 409, code: "request_conflict"))
        }
    }

    func testRejectsMalformedInputsBeforeTransport() async throws {
        let transport = StubTransport(responses: [])
        let client = try HubWireClient(
            baseURL: URL(string: "https://hub.example.com")!,
            bearerTokenProvider: { "tok" },
            transport: transport
        )
        do {
            _ = try await client.fetchEnvelopes(deviceId: "not-a-device", since: 0)
            XCTFail("Expected badDeviceId")
        } catch let error as HubWireError {
            XCTAssertEqual(error, .badDeviceId)
        }
        do {
            _ = try await client.fetchEnvelopes(deviceId: validDeviceId, since: 0, waitSeconds: 26)
            XCTFail("Expected badWaitSeconds")
        } catch let error as HubWireError {
            XCTAssertEqual(error, .badWaitSeconds)
        }
        do {
            _ = try await client.submitRecoverableJob(
                deviceId: validDeviceId,
                requestId: "short",
                executorId: "server-exec",
                jobClass: .readJob,
                sealedBlob: Data("x".utf8),
                resultToken: validResultToken
            )
            XCTFail("Expected badRequestId")
        } catch let error as HubWireError {
            XCTAssertEqual(error, .badRequestId)
        }
        XCTAssertTrue(transport.requests.isEmpty)
    }

    func testPublisherAndExecutorVerbs() async throws {
        let envelopeBlob = Data("sealed-reading-bytes".utf8)
        let jobBlob = Data("sealed-read-request".utf8)
        let chainBlob = Data("trust-chain-bytes".utf8)
        let transport = StubTransport(responses: [
            HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"ok":true,"id":42,"device_id":"\#(validDeviceId)"}"#.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"job":null}"#.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data("""
                {"job":{"id":9,"class":"read request","device_id":"\(validDeviceId)","created_at":"2026-12-19T12:00:00Z","claimed_at":"2026-12-19T12:00:01Z","blob":"\(jobBlob.base64EncodedString())"}}
                """.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"ok":true,"publisher_id":"mac-publisher","last_seen_at":"2026-12-19T12:00:02Z"}"#.utf8)
            ),
            HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"ok":true,"id":5}"#.utf8)
            ),
        ])
        let client = try HubWireClient(
            baseURL: URL(string: "https://hub.example.com")!,
            bearerTokenProvider: { "tok" },
            transport: transport
        )

        let published = try await client.publishEnvelope(to: validDeviceId, envelopeBlob: envelopeBlob)
        XCTAssertEqual(published, HubPublishedEnvelope(id: 42, deviceId: validDeviceId))
        XCTAssertEqual(transport.requests[0].method, "POST")
        XCTAssertEqual(
            transport.requests[0].url.absoluteString,
            "https://hub.example.com/v1/envelopes?to=\(validDeviceId)"
        )
        XCTAssertEqual(transport.requests[0].headers["Content-Type"], "text/plain")
        XCTAssertEqual(transport.requests[0].body, envelopeBlob.base64EncodedData())

        let emptyJob = try await client.claimNextJob(executorId: "mac-bridge")
        XCTAssertNil(emptyJob)
        XCTAssertEqual(
            transport.requests[1].url.absoluteString,
            "https://hub.example.com/v1/jobs/next?executor-id=mac-bridge"
        )

        let job = try await client.claimNextJob(executorId: "mac-bridge", waitSeconds: 5)
        XCTAssertEqual(
            job,
            HubClaimedJob(
                id: 9,
                jobClass: "read request",
                deviceId: validDeviceId,
                createdAt: "2026-12-19T12:00:00Z",
                claimedAt: "2026-12-19T12:00:01Z",
                blob: jobBlob
            )
        )
        XCTAssertEqual(
            transport.requests[2].url.absoluteString,
            "https://hub.example.com/v1/jobs/next?executor-id=mac-bridge&wait=5"
        )

        let heartbeat = try await client.publishHeartbeat(publisherId: "mac-publisher")
        XCTAssertEqual(
            heartbeat,
            HubHeartbeatReceipt(publisherId: "mac-publisher", lastSeenAt: "2026-12-19T12:00:02Z")
        )
        XCTAssertEqual(transport.requests[3].method, "POST")
        XCTAssertEqual(transport.requests[3].url.path, "/v1/heartbeats")

        let chainReceipt = try await client.publishTrustChain(blob: chainBlob)
        XCTAssertEqual(chainReceipt, HubPublishedTrustChain(id: 5))
        XCTAssertEqual(transport.requests[4].method, "POST")
        XCTAssertEqual(transport.requests[4].url.path, "/v1/trust-chains")
        XCTAssertEqual(transport.requests[4].body, chainBlob.base64EncodedData())
    }

    func testPublisherAndExecutorValidationAndBadBase64() async throws {
        let transport = StubTransport(responses: [
            HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"job":{"id":1,"class":"read request","device_id":null,"created_at":"2026-12-19T12:00:00Z","claimed_at":"2026-12-19T12:00:01Z","blob":"!!!not-base64!!!"}}"#.utf8)
            ),
        ])
        let client = try HubWireClient(
            baseURL: URL(string: "https://hub.example.com")!,
            bearerTokenProvider: { "tok" },
            transport: transport
        )
        do {
            _ = try await client.publishEnvelope(to: "bad-id", envelopeBlob: Data("x".utf8))
            XCTFail("Expected badDeviceId")
        } catch let error as HubWireError {
            XCTAssertEqual(error, .badDeviceId)
        }
        do {
            _ = try await client.publishHeartbeat(publisherId: "bad id with spaces")
            XCTFail("Expected badPublisherId")
        } catch let error as HubWireError {
            XCTAssertEqual(error, .badPublisherId)
        }
        do {
            _ = try await client.claimNextJob(executorId: "mac-bridge", waitSeconds: 30)
            XCTFail("Expected badWaitSeconds")
        } catch let error as HubWireError {
            XCTAssertEqual(error, .badWaitSeconds)
        }
        do {
            _ = try await client.claimNextJob(executorId: "mac-bridge")
            XCTFail("Expected malformedResponse")
        } catch let error as HubWireError {
            XCTAssertEqual(error, .malformedResponse)
        }
    }
}
