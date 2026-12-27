import XCTest
@testable import MusterRemote

/// The request documents (spec sections 4 to 6) and the hub client's types (no
/// networking, no URLs, no secrets).
final class HubClientTests: XCTestCase {

    func testPlanRequestDocumentRoundTrip() throws {
        let job = try MusterJob(
            jobId: "job7k2m9q4x1",
            jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
            deviceId: "d-ae9428d695e414bcefc0ef5b"
        )
        let request = PlanRequestDocument(job: job)
        let bytes = try request.encodedBytes()
        XCTAssertEqual(
            String(decoding: bytes, as: UTF8.self),
            #"{"job":{"deviceId":"d-ae9428d695e414bcefc0ef5b","jobId":"job7k2m9q4x1","jobNonce":"0f1e2d3c4b5a69788796a5b4c3d2e1f0"},"protocol":"muster-helper/1"}"#
        )
        XCTAssertEqual(try PlanRequestDocument.parse(bytes).job, job)
        // Under the 4,096-byte framing limit of spec section 5.
        XCTAssertLessThanOrEqual(bytes.count, MusterRequestLimits.approvalAndPlanBytes)
    }

    func testCurrentTrustRequestDocument() throws {
        let request = CurrentTrustRequestDocument()
        let bytes = try request.encodedBytes()
        XCTAssertEqual(String(decoding: bytes, as: UTF8.self), #"{"protocol":"muster-helper/1"}"#)
        XCTAssertNoThrow(try CurrentTrustRequestDocument.parse(bytes))
    }

    func testJobPatternsAreEnforced() {
        // jobId: [a-z0-9]{1,26}
        XCTAssertThrowsError(try MusterJob(jobId: "JOB", jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0", deviceId: "d-ae9428d695e414bcefc0ef5b"))
        XCTAssertThrowsError(try MusterJob(jobId: String(repeating: "a", count: 27), jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0", deviceId: "d-ae9428d695e414bcefc0ef5b"))
        // jobNonce: [0-9a-f]{32}
        XCTAssertThrowsError(try MusterJob(jobId: "job", jobNonce: "0F1E", deviceId: "d-ae9428d695e414bcefc0ef5b"))
        XCTAssertThrowsError(try MusterJob(jobId: "job", jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f00", deviceId: "d-ae9428d695e414bcefc0ef5b"))
        // deviceId: d-[0-9a-f]{24}
        XCTAssertThrowsError(try MusterJob(jobId: "job", jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0", deviceId: "x-ae9428d695e414bcefc0ef5b"))
    }

    func testApprovalFieldPatterns() throws {
        // host, action, target: [A-Za-z0-9._@-]{1,128}
        func approval(host: String = "server", action: String = "restart", target: String = "fleet-server-status.timer") throws -> Approval {
            try Approval(
                jobId: "job7k2m9q4x1", jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
                approvalNonce: "a1b2c3d4e5f60718293a4b5c6d7e8f90",
                host: host, action: action, target: target,
                planSHA256: "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d",
                deviceId: "d-ae9428d695e414bcefc0ef5b",
                issuedAt: SpecTime(text: "2026-11-07T21:00:00Z")!,
                expiresAt: SpecTime(text: "2026-11-07T21:02:00Z")!,
                signature: "MEQCIG7qzh_jgCU_aocqf4dSWekVrAeZPd6ZEjtzvQzibmgNAiBXnKFx8UCCkR2RtV0scxR7Ogm4lCg0uNSA6lOdQMY0jw"
            )
        }
        XCTAssertNoThrow(try approval(host: "server"))
        XCTAssertNoThrow(try approval(host: "Mac.local@", action: "redeploy.app-v2"))
        XCTAssertThrowsError(try approval(host: ""))
        XCTAssertThrowsError(try approval(host: String(repeating: "a", count: 129)))
        XCTAssertThrowsError(try approval(host: "ser ver"))
        XCTAssertThrowsError(try approval(action: "restart\n"))
        XCTAssertThrowsError(try approval(target: "unité.service"))
    }

    func testChainRequestLimits() throws {
        let v1 = parsedVectorList(TrustListVectors.v1)
        // 1 to 32 entries.
        XCTAssertThrowsError(try ChainRequestDocument(chain: []))
        XCTAssertNoThrow(try ChainRequestDocument(chain: [v1]))
        let thirtyTwo = [SignedTrustList](repeating: v1, count: MusterRequestLimits.maximumChainEntries)
        XCTAssertNoThrow(try ChainRequestDocument(chain: thirtyTwo))
        let thirtyThree = [SignedTrustList](repeating: v1, count: MusterRequestLimits.maximumChainEntries + 1)
        XCTAssertThrowsError(try ChainRequestDocument(chain: thirtyThree))
        // The full document stays within the chain framing limit for one entry.
        let document = try ChainRequestDocument(chain: [v1])
        XCTAssertLessThanOrEqual(try document.encodedBytes().count, MusterRequestLimits.chainBytes)
    }

    func testChainRequestRoundTrip() throws {
        let v1 = parsedVectorList(TrustListVectors.v1)
        let document = try ChainRequestDocument(chain: [v1])
        let bytes = try document.encodedBytes()
        let parsed = try ChainRequestDocument.parse(bytes)
        XCTAssertEqual(parsed.chain.count, 1)
        XCTAssertEqual(parsed.chain[0], v1)
    }

    /// The hub client protocol and answer reader, with a canned transport.
    func testHubAnswerReaderWithACannedClient() async throws {
        final class CannedClient: MusterHubClient {
            let answerBytes: [UInt8]
            init(answerBytes: [UInt8]) {
                self.answerBytes = answerBytes
            }
            func sendPlanRequest(_ request: PlanRequestDocument) async throws -> SignedAnswer {
                try HubAnswerReader.readAnswer(answerBytes)
            }
            func submitApproval(_ request: ApprovalRequestDocument) async throws -> SignedAnswer {
                try HubAnswerReader.readAnswer(answerBytes)
            }
            func fetchTrustAcknowledgement(_ request: CurrentTrustRequestDocument) async throws -> SignedAnswer {
                try HubAnswerReader.readAnswer(answerBytes)
            }
            func sendTrustChain(_ request: ChainRequestDocument) async throws -> SignedAnswer {
                try HubAnswerReader.readAnswer(answerBytes)
            }
        }

        let client = CannedClient(answerBytes: Array(SignedAnswerVectors.planV1.utf8))
        let job = try MusterJob(
            jobId: "job7k2m9q4x1",
            jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
            deviceId: "d-ae9428d695e414bcefc0ef5b"
        )
        let answer = try await client.sendPlanRequest(PlanRequestDocument(job: job))
        XCTAssertEqual(answer.kind, .plan)

        // Junk is answerNotParseable, never a crash.
        let junk = CannedClient(answerBytes: Array("{not json".utf8))
        await XCTAssertThrowsErrorAsync(try await junk.submitApproval(ApprovalRequestDocument(
            approval: .init(
                jobId: "job7k2m9q4x1", jobNonce: "0f1e2d3c4b5a69788796a5b4c3d2e1f0",
                approvalNonce: "a1b2c3d4e5f60718293a4b5c6d7e8f90", host: "server", action: "restart",
                target: "fleet-server-status.timer",
                planSHA256: "f162187bfc6725679de05bd66a6a1c1ae68c2e99b5ad3263330f99ec4103be4d",
                deviceId: "d-ae9428d695e414bcefc0ef5b",
                issuedAt: SpecTime(text: "2026-11-07T21:00:00Z")!,
                expiresAt: SpecTime(text: "2026-11-07T21:02:00Z")!,
                signature: "MEQCIG7qzh_jgCU_aocqf4dSWekVrAeZPd6ZEjtzvQzibmgNAiBXnKFx8UCCkR2RtV0scxR7Ogm4lCg0uNSA6lOdQMY0jw"
            )
        ))) { error in
            XCTAssertEqual(error as? HubClientError, .answerNotParseable)
        }
    }
}

extension XCTestCase {
    func XCTAssertThrowsErrorAsync<T: Sendable>(
        _ expression: @autoclosure () async throws -> T,
        file: StaticString = #filePath,
        line: UInt = #line,
        _ errorHandler: (Error) -> Void = { _ in }
    ) async {
        do {
            _ = try await expression()
            XCTFail("expected an error", file: file, line: line)
        } catch {
            errorHandler(error)
        }
    }
}
