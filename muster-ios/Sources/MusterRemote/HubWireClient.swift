import Foundation

// MARK: - Muster Hub HTTP wire client (scripts/muster_hub/app.py)

/// Pure HTTP request description so `HubWireClient` stays transport-agnostic and makes
/// zero network calls unless the host app explicitly supplies an HTTP transport.
public struct HubHTTPRequest: Equatable, Sendable {
    public let method: String
    public let url: URL
    public let headers: [String: String]
    public let body: Data?

    public init(method: String, url: URL, headers: [String: String] = [:], body: Data? = nil) {
        self.method = method
        self.url = url
        self.headers = headers
        self.body = body
    }
}

/// Pure HTTP response returned by a `HubHTTPTransport`.
public struct HubHTTPResponse: Equatable, Sendable {
    public let statusCode: Int
    public let headers: [String: String]
    public let body: Data

    public init(statusCode: Int, headers: [String: String] = [:], body: Data = Data()) {
        self.statusCode = statusCode
        self.headers = headers
        self.body = body
    }

    public func header(_ name: String) -> String? {
        let needle = name.lowercased()
        return headers.first { $0.key.lowercased() == needle }?.value
    }
}

/// Injectable transport backing `HubWireClient`. Tests supply deterministic stubs; no
/// URLSession or background polling ships in `MusterRemote`.
public protocol HubHTTPTransport: Sendable {
    func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse
}

public enum HubWireError: Error, Equatable, Sendable {
    case insecureBaseURL
    case missingBearerToken
    case badDeviceId
    case badExecutorId
    case badPublisherId
    case badRequestId
    case badResultToken
    case badFingerprint
    case badCursor
    case badWaitSeconds
    case transportFailure
    case serverRefusal(statusCode: Int, code: String)
    case malformedResponse
}

public enum HubConditionalResponse<Value: Equatable & Sendable>: Equatable, Sendable {
    case notModified(etag: String?)
    case ok(value: Value, etag: String?)
}

public struct HubStoredEnvelope: Equatable, Sendable {
    public let id: Int64
    public let createdAt: String
    public let blob: Data

    public init(id: Int64, createdAt: String, blob: Data) {
        self.id = id
        self.createdAt = createdAt
        self.blob = blob
    }
}

public struct HubEnvelopeBatch: Equatable, Sendable {
    public let envelopes: [HubStoredEnvelope]
    public let cursor: Int64

    public init(envelopes: [HubStoredEnvelope], cursor: Int64) {
        self.envelopes = envelopes
        self.cursor = cursor
    }
}

public struct HubTrustChainBlob: Equatable, Sendable {
    public let id: Int64
    public let createdAt: String
    public let blob: Data

    public init(id: Int64, createdAt: String, blob: Data) {
        self.id = id
        self.createdAt = createdAt
        self.blob = blob
    }
}

public struct HubEnqueueReceipt: Equatable, Sendable {
    public let id: Int64
    public let jobClass: String
    public let executorId: String

    public init(id: Int64, jobClass: String, executorId: String) {
        self.id = id
        self.jobClass = jobClass
        self.executorId = executorId
    }
}

public struct HubDeviceRegistration: Equatable, Sendable {
    public let id: String
    public let addedAt: String

    public init(id: String, addedAt: String) {
        self.id = id
        self.addedAt = addedAt
    }
}

public struct HubPublishedEnvelope: Equatable, Sendable {
    public let id: Int64
    public let deviceId: String

    public init(id: Int64, deviceId: String) {
        self.id = id
        self.deviceId = deviceId
    }
}

public struct HubClaimedJob: Equatable, Sendable {
    public let id: Int64
    public let jobClass: String
    public let deviceId: String?
    public let createdAt: String
    public let claimedAt: String
    public let blob: Data

    public init(
        id: Int64,
        jobClass: String,
        deviceId: String?,
        createdAt: String,
        claimedAt: String,
        blob: Data
    ) {
        self.id = id
        self.jobClass = jobClass
        self.deviceId = deviceId
        self.createdAt = createdAt
        self.claimedAt = claimedAt
        self.blob = blob
    }
}

public struct HubHeartbeatReceipt: Equatable, Sendable {
    public let publisherId: String
    public let lastSeenAt: String

    public init(publisherId: String, lastSeenAt: String) {
        self.publisherId = publisherId
        self.lastSeenAt = lastSeenAt
    }
}

public struct HubPublishedTrustChain: Equatable, Sendable {
    public let id: Int64

    public init(id: Int64) {
        self.id = id
    }
}

public enum HubRecoverableJobClass: String, Equatable, Sendable {
    case readRequest = "read request"
    case readJob = "read job"
    case changeJob = "change job"
}

public struct HubRecoverableSubmission: Equatable, Sendable {
    public let requestId: String
    public let deviceId: String

    public init(requestId: String, deviceId: String) {
        self.requestId = requestId
        self.deviceId = deviceId
    }
}

public enum HubRecoverableDelivery: Equatable, Sendable {
    case pending
    case available(completedAt: String, resultBlob: Data)
    case expired(completedAt: String)
    case cancelled
}

public struct HubRecoverableResult: Equatable, Sendable {
    public let deviceId: String
    public let requestId: String
    public let delivery: HubRecoverableDelivery

    public init(deviceId: String, requestId: String, delivery: HubRecoverableDelivery) {
        self.deviceId = deviceId
        self.requestId = requestId
        self.delivery = delivery
    }
}

// MARK: - Typed wire DTOs (avoids Darwin/Linux JSONSerialization Bool-vs-Int ambiguities)

private struct WireErrorResponse: Decodable {
    let error: String
}

private struct WireEnvelopeItem: Decodable {
    let id: Int64
    let created_at: String
    let blob: String
}

private struct WireEnvelopeBatchResponse: Decodable {
    let envelopes: [WireEnvelopeItem]
    let cursor: Int64
}

private struct WireTrustChainResponse: Decodable {
    let id: Int64
    let created_at: String
    let blob: String
}

private struct WireReadRequestBody: Encodable {
    let executor_id: String
    let blob: String
    let device_id: String?
}

private struct WireEnqueueResponse: Decodable {
    let id: Int64
    let `class`: String
    let executor_id: String
}

private struct WireDeviceRegistrationBody: Encodable {
    let id: String
    let public_key_fingerprint: String
}

private struct WireDeviceRegistrationResponse: Decodable {
    let id: String
    let added_at: String
}

private struct WirePublishedEnvelopeResponse: Decodable {
    let ok: Bool
    let id: Int64
    let device_id: String
}

private struct WireClaimedJobItem: Decodable {
    let id: Int64
    let `class`: String
    let device_id: String?
    let created_at: String
    let claimed_at: String
    let blob: String
}

private struct WireNextJobResponse: Decodable {
    let job: WireClaimedJobItem?
}

private struct WireHeartbeatBody: Encodable {
    let publisher_id: String
}

private struct WireHeartbeatResponse: Decodable {
    let ok: Bool
    let publisher_id: String
    let last_seen_at: String
}

private struct WirePublishedTrustChainResponse: Decodable {
    let ok: Bool
    let id: Int64
}

private struct WireRecoverableJobBody: Encodable {
    let device_id: String
    let request_id: String
    let executor_id: String
    let `class`: String
    let blob: String
}

private struct WireRecoverableSubmissionResponse: Decodable {
    let request_id: String
    let device_id: String
}

private struct WireRecoverableResultResponse: Decodable {
    let device_id: String
    let request_id: String
    let delivery: String
    let completed_at: String?
    let result_blob: String?
}

/// Typed client for the Muster Hub HTTP surface (`scripts/muster_hub/app.py`).
///
/// The Hub is treated as hostile: every blob transmitted or received here is opaque, and
/// callers must verify signatures, open HPKE ciphertexts, and enforce replay protection
/// independently before displaying any reading or settling any action receipt.
public struct HubWireClient: Sendable {

    public static let resultTokenHeader = "X-Muster-Result-Token"
    public static let maxWaitSeconds = 25

    public let baseURL: URL
    private let bearerTokenProvider: @Sendable () -> String?
    private let transport: any HubHTTPTransport

    public init(
        baseURL: URL,
        allowLoopbackHTTP: Bool = false,
        bearerTokenProvider: @escaping @Sendable () -> String?,
        transport: any HubHTTPTransport
    ) throws {
        guard let scheme = baseURL.scheme?.lowercased(), let host = baseURL.host?.lowercased(), !host.isEmpty else {
            throw HubWireError.insecureBaseURL
        }
        if scheme == "https" {
            // Allowed for any host.
        } else if allowLoopbackHTTP, scheme == "http", Self.isLoopbackHost(host) {
            // Allowed only for local test servers when explicitly requested.
        } else {
            throw HubWireError.insecureBaseURL
        }
        self.baseURL = baseURL
        self.bearerTokenProvider = bearerTokenProvider
        self.transport = transport
    }

    private static func isLoopbackHost(_ host: String) -> Bool {
        host == "127.0.0.1" || host == "localhost" || host == "::1" || host == "[::1]"
    }

    // MARK: - Envelopes

    /// `POST /v1/envelopes?to=<device-id>` with a base64-encoded opaque envelope body.
    public func publishEnvelope(
        to deviceId: String,
        envelopeBlob: Data
    ) async throws -> HubPublishedEnvelope {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw HubWireError.badDeviceId
        }
        var headers = try authHeaders()
        headers["Content-Type"] = "text/plain"
        let response = try await execute(
            method: "POST",
            path: "/v1/envelopes",
            query: [URLQueryItem(name: "to", value: deviceId)],
            headers: headers,
            body: envelopeBlob.base64EncodedData()
        )
        let decoded = try decodeResponse(WirePublishedEnvelopeResponse.self, from: response, expectedStatus: 200)
        guard decoded.ok else {
            throw HubWireError.malformedResponse
        }
        return HubPublishedEnvelope(id: decoded.id, deviceId: decoded.device_id)
    }

    /// `GET /v1/envelopes/<device-id>?since=<cursor>&wait=<seconds>` with optional ETag.
    public func fetchEnvelopes(
        deviceId: String,
        since: Int64 = 0,
        waitSeconds: Int = 0,
        ifNoneMatch: String? = nil
    ) async throws -> HubConditionalResponse<HubEnvelopeBatch> {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw HubWireError.badDeviceId
        }
        guard since >= 0 else { throw HubWireError.badCursor }
        guard waitSeconds >= 0, waitSeconds <= Self.maxWaitSeconds else {
            throw HubWireError.badWaitSeconds
        }
        var query = [URLQueryItem(name: "since", value: String(since))]
        if waitSeconds > 0 {
            query.append(URLQueryItem(name: "wait", value: String(waitSeconds)))
        }
        var headers = try authHeaders()
        if let etag = ifNoneMatch, !etag.isEmpty {
            headers["If-None-Match"] = etag
        }
        let response = try await execute(
            method: "GET",
            path: "/v1/envelopes/\(deviceId)",
            query: query,
            headers: headers,
            body: nil
        )
        if response.statusCode == 304 {
            return .notModified(etag: response.header("ETag"))
        }
        let decoded = try decodeResponse(WireEnvelopeBatchResponse.self, from: response, expectedStatus: 200)
        var envelopes = [HubStoredEnvelope]()
        envelopes.reserveCapacity(decoded.envelopes.count)
        for item in decoded.envelopes {
            guard let blob = Data(base64Encoded: item.blob) else {
                throw HubWireError.malformedResponse
            }
            envelopes.append(HubStoredEnvelope(id: item.id, createdAt: item.created_at, blob: blob))
        }
        return .ok(
            value: HubEnvelopeBatch(envelopes: envelopes, cursor: decoded.cursor),
            etag: response.header("ETag")
        )
    }

    // MARK: - Trust chains

    /// `GET /v1/trust-chains/latest` with optional ETag.
    public func fetchLatestTrustChain(
        ifNoneMatch: String? = nil
    ) async throws -> HubConditionalResponse<HubTrustChainBlob> {
        var headers = try authHeaders()
        if let etag = ifNoneMatch, !etag.isEmpty {
            headers["If-None-Match"] = etag
        }
        let response = try await execute(
            method: "GET",
            path: "/v1/trust-chains/latest",
            query: [],
            headers: headers,
            body: nil
        )
        if response.statusCode == 304 {
            return .notModified(etag: response.header("ETag"))
        }
        let decoded = try decodeResponse(WireTrustChainResponse.self, from: response, expectedStatus: 200)
        guard let blob = Data(base64Encoded: decoded.blob) else {
            throw HubWireError.malformedResponse
        }
        return .ok(
            value: HubTrustChainBlob(id: decoded.id, createdAt: decoded.created_at, blob: blob),
            etag: response.header("ETag")
        )
    }

    // MARK: - Read requests

    /// `POST /v1/read-requests`.
    public func enqueueReadRequest(
        executorId: String,
        deviceId: String?,
        sealedBlob: Data
    ) async throws -> HubEnqueueReceipt {
        guard Self.isValidCleanId(executorId) else { throw HubWireError.badExecutorId }
        if let deviceId, (try? TrustListDevice.validateDeviceId(deviceId)) == nil {
            throw HubWireError.badDeviceId
        }
        let payload = WireReadRequestBody(
            executor_id: executorId,
            blob: sealedBlob.base64EncodedString(),
            device_id: deviceId
        )
        var headers = try authHeaders()
        headers["Content-Type"] = "application/json"
        let body = try encodeJSON(payload)
        let response = try await execute(
            method: "POST",
            path: "/v1/read-requests",
            query: [],
            headers: headers,
            body: body
        )
        let decoded = try decodeResponse(WireEnqueueResponse.self, from: response, expectedStatus: 200)
        return HubEnqueueReceipt(id: decoded.id, jobClass: decoded.class, executorId: decoded.executor_id)
    }

    // MARK: - Jobs & heartbeats (publisher / executor verbs)

    /// `GET /v1/jobs/next?executor-id=<executorId>[&wait=<seconds>]`.
    public func claimNextJob(
        executorId: String,
        waitSeconds: Int = 0
    ) async throws -> HubClaimedJob? {
        guard Self.isValidCleanId(executorId) else { throw HubWireError.badExecutorId }
        guard waitSeconds >= 0, waitSeconds <= Self.maxWaitSeconds else {
            throw HubWireError.badWaitSeconds
        }
        var query = [URLQueryItem(name: "executor-id", value: executorId)]
        if waitSeconds > 0 {
            query.append(URLQueryItem(name: "wait", value: String(waitSeconds)))
        }
        let response = try await execute(
            method: "GET",
            path: "/v1/jobs/next",
            query: query,
            headers: try authHeaders(),
            body: nil
        )
        let decoded = try decodeResponse(WireNextJobResponse.self, from: response, expectedStatus: 200)
        guard let item = decoded.job else {
            return nil
        }
        guard let blob = Data(base64Encoded: item.blob) else {
            throw HubWireError.malformedResponse
        }
        return HubClaimedJob(
            id: item.id,
            jobClass: item.class,
            deviceId: item.device_id,
            createdAt: item.created_at,
            claimedAt: item.claimed_at,
            blob: blob
        )
    }

    /// `POST /v1/heartbeats`.
    public func publishHeartbeat(
        publisherId: String
    ) async throws -> HubHeartbeatReceipt {
        guard Self.isValidCleanId(publisherId) else { throw HubWireError.badPublisherId }
        var headers = try authHeaders()
        headers["Content-Type"] = "application/json"
        let body = try encodeJSON(WireHeartbeatBody(publisher_id: publisherId))
        let response = try await execute(
            method: "POST",
            path: "/v1/heartbeats",
            query: [],
            headers: headers,
            body: body
        )
        let decoded = try decodeResponse(WireHeartbeatResponse.self, from: response, expectedStatus: 200)
        guard decoded.ok else {
            throw HubWireError.malformedResponse
        }
        return HubHeartbeatReceipt(publisherId: decoded.publisher_id, lastSeenAt: decoded.last_seen_at)
    }

    /// `POST /v1/trust-chains` with a base64-encoded opaque trust-chain blob.
    public func publishTrustChain(blob: Data) async throws -> HubPublishedTrustChain {
        var headers = try authHeaders()
        headers["Content-Type"] = "text/plain"
        let response = try await execute(
            method: "POST",
            path: "/v1/trust-chains",
            query: [],
            headers: headers,
            body: blob.base64EncodedData()
        )
        let decoded = try decodeResponse(WirePublishedTrustChainResponse.self, from: response, expectedStatus: 200)
        guard decoded.ok else {
            throw HubWireError.malformedResponse
        }
        return HubPublishedTrustChain(id: decoded.id)
    }

    // MARK: - Device registration

    /// `POST /v1/devices`.
    public func registerDevice(
        deviceId: String,
        publicKeyFingerprint: String
    ) async throws -> HubDeviceRegistration {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw HubWireError.badDeviceId
        }
        guard ApprovalField.isLowercaseHex(publicKeyFingerprint, length: 64) else {
            throw HubWireError.badFingerprint
        }
        let payload = WireDeviceRegistrationBody(id: deviceId, public_key_fingerprint: publicKeyFingerprint)
        var headers = try authHeaders()
        headers["Content-Type"] = "application/json"
        let body = try encodeJSON(payload)
        let response = try await execute(
            method: "POST",
            path: "/v1/devices",
            query: [],
            headers: headers,
            body: body
        )
        let decoded = try decodeResponse(WireDeviceRegistrationResponse.self, from: response, expectedStatus: 200)
        return HubDeviceRegistration(id: decoded.id, addedAt: decoded.added_at)
    }

    // MARK: - Opt-in recoverable delivery

    /// `POST /v1/recoverable-jobs` with per-request capability header `X-Muster-Result-Token`.
    /// Callers must persist `requestId`, `resultToken`, and `sealedBlob` durably before calling
    /// so an interrupted response can be retried identically.
    public func submitRecoverableJob(
        deviceId: String,
        requestId: String,
        executorId: String,
        jobClass: HubRecoverableJobClass,
        sealedBlob: Data,
        resultToken: String
    ) async throws -> HubRecoverableSubmission {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw HubWireError.badDeviceId
        }
        guard ApprovalField.isLowercaseHex(requestId, length: 32) else {
            throw HubWireError.badRequestId
        }
        guard Self.isValidCleanId(executorId) else {
            throw HubWireError.badExecutorId
        }
        guard ApprovalField.isLowercaseHex(resultToken, length: 64) else {
            throw HubWireError.badResultToken
        }
        let payload = WireRecoverableJobBody(
            device_id: deviceId,
            request_id: requestId,
            executor_id: executorId,
            class: jobClass.rawValue,
            blob: sealedBlob.base64EncodedString()
        )
        var headers = try authHeaders()
        headers["Content-Type"] = "application/json"
        headers[Self.resultTokenHeader] = resultToken
        let body = try encodeJSON(payload)
        let response = try await execute(
            method: "POST",
            path: "/v1/recoverable-jobs",
            query: [],
            headers: headers,
            body: body
        )
        let decoded = try decodeResponse(WireRecoverableSubmissionResponse.self, from: response, expectedStatus: 200)
        return HubRecoverableSubmission(requestId: decoded.request_id, deviceId: decoded.device_id)
    }

    /// `GET /v1/recoverable-jobs/<request_id>/result?device-id=<device_id>` carrying the
    /// original per-request capability in `X-Muster-Result-Token`.
    public func fetchRecoverableResult(
        requestId: String,
        deviceId: String,
        resultToken: String
    ) async throws -> HubRecoverableResult {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw HubWireError.badDeviceId
        }
        guard ApprovalField.isLowercaseHex(requestId, length: 32) else {
            throw HubWireError.badRequestId
        }
        guard ApprovalField.isLowercaseHex(resultToken, length: 64) else {
            throw HubWireError.badResultToken
        }
        var headers = try authHeaders()
        headers[Self.resultTokenHeader] = resultToken
        let response = try await execute(
            method: "GET",
            path: "/v1/recoverable-jobs/\(requestId)/result",
            query: [URLQueryItem(name: "device-id", value: deviceId)],
            headers: headers,
            body: nil
        )
        let decoded = try decodeResponse(WireRecoverableResultResponse.self, from: response, expectedStatus: 200)
        let delivery: HubRecoverableDelivery
        switch decoded.delivery {
        case "pending":
            delivery = .pending
        case "cancelled":
            delivery = .cancelled
        case "expired":
            guard let completedAt = decoded.completed_at else {
                throw HubWireError.malformedResponse
            }
            delivery = .expired(completedAt: completedAt)
        case "available":
            guard let completedAt = decoded.completed_at,
                  let b64 = decoded.result_blob,
                  let blob = Data(base64Encoded: b64) else {
                throw HubWireError.malformedResponse
            }
            delivery = .available(completedAt: completedAt, resultBlob: blob)
        default:
            throw HubWireError.malformedResponse
        }
        return HubRecoverableResult(
            deviceId: decoded.device_id,
            requestId: decoded.request_id,
            delivery: delivery
        )
    }

    // MARK: - Helpers

    private func authHeaders() throws -> [String: String] {
        guard let token = bearerTokenProvider()?.trimmingCharacters(in: .whitespacesAndNewlines),
              !token.isEmpty else {
            throw HubWireError.missingBearerToken
        }
        return ["Authorization": "Bearer \(token)"]
    }

    private func encodeJSON<T: Encodable>(_ value: T) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys]
        return try encoder.encode(value)
    }

    private func execute(
        method: String,
        path: String,
        query: [URLQueryItem],
        headers: [String: String],
        body: Data?
    ) async throws -> HubHTTPResponse {
        guard var components = URLComponents(url: baseURL, resolvingAgainstBaseURL: false) else {
            throw HubWireError.insecureBaseURL
        }
        let prefix = components.path.hasSuffix("/") ? String(components.path.dropLast()) : components.path
        components.path = prefix + path
        components.queryItems = query.isEmpty ? nil : query
        guard let url = components.url else { throw HubWireError.insecureBaseURL }
        do {
            return try await transport.send(HubHTTPRequest(method: method, url: url, headers: headers, body: body))
        } catch let error as HubWireError {
            throw error
        } catch {
            throw HubWireError.transportFailure
        }
    }

    private func decodeResponse<T: Decodable>(
        _ type: T.Type,
        from response: HubHTTPResponse,
        expectedStatus: Int
    ) throws -> T {
        let decoder = JSONDecoder()
        guard response.statusCode == expectedStatus else {
            if let errorObj = try? decoder.decode(WireErrorResponse.self, from: response.body),
               !errorObj.error.isEmpty {
                throw HubWireError.serverRefusal(statusCode: response.statusCode, code: errorObj.error)
            }
            throw HubWireError.serverRefusal(statusCode: response.statusCode, code: "http_\(response.statusCode)")
        }
        do {
            return try decoder.decode(type, from: response.body)
        } catch {
            throw HubWireError.malformedResponse
        }
    }

    private static func isValidCleanId(_ value: String) -> Bool {
        let bytes = Array(value.utf8)
        guard !bytes.isEmpty, bytes.count <= 128 else { return false }
        return bytes.allSatisfy { $0 > 0x20 && $0 < 0x7F }
    }
}
