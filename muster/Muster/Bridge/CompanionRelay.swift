import Foundation
import MusterRemote

/// The URL and bearer are read from the same provisioned configuration.  A URL
/// typed in Preferences must never choose where the Mac sends this credential.
struct CompanionRelay: HubHTTPTransport {
    let origin: URL
    let token: String
    let serverPublisher: String
    var transport: (any HubHTTPTransport)?

    static func provisioned() throws -> Self {
        let reader = FleetSecrets()
        let address = try reader.companionValue("MUSTER_HUB_URL")
        let bearer = try reader.companionValue("MUSTER_HUB_PAIRING_TOKEN")
        let key = try reader.companionValue("MUSTER_SERVER_PUBLISHER_SPKI")
        guard let url = URL(string: address),
              url.scheme == "https", url.host?.isEmpty == false,
              url.user == nil, url.password == nil, url.fragment == nil, url.query == nil,
              url.path.isEmpty || url.path == "/",
              bearer.utf8.count >= 32, bearer.utf8.allSatisfy({ (33...126).contains($0) }) else {
            throw PairingFailure.configuration
        }
        _ = try P256PublicKeySPKI(base64url: key)
        return Self(origin: url, token: bearer, serverPublisher: key)
    }

    private final class NoRedirect: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
        func urlSession(_ session: URLSession, task: URLSessionTask,
                        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
                        completionHandler: @escaping (URLRequest?) -> Void) { completionHandler(nil) }
    }

    func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
        let url = request.url
        guard url.scheme == "https", url.host == origin.host, url.port == origin.port,
              url.user == nil, url.password == nil, url.fragment == nil,
              url.path(percentEncoded: true) == url.path else { throw PairingFailure.configuration }
        if request.method == "POST", url.path == "/v1/envelopes" {
            guard let query = url.query(percentEncoded: true), query.utf8.count == 29,
                  query.range(of: #"^to=d-[a-f0-9]{24}$"#, options: .regularExpression) != nil
            else { throw PairingFailure.configuration }
        } else if url.query != nil {
            throw PairingFailure.configuration
        }
        switch (request.method, url.path) {
        case ("POST", "/v1/pairings/invites"), ("GET", "/v1/pairings/pending"),
             ("GET", "/v1/trust-chains/latest"), ("POST", "/v1/trust-chains"),
             ("POST", "/v1/envelopes"): break
        case ("POST", let path) where path.range(
            of: #"^/v1/pairings/d-[a-f0-9]{24}/reviewed$"#, options: .regularExpression) != nil: break
        default: throw PairingFailure.configuration
        }
        if let transport { return try await transport.send(request) }
        var input = URLRequest(url: url, timeoutInterval: 15)
        input.httpMethod = request.method
        input.httpBody = request.body
        input.allHTTPHeaderFields = request.headers
        input.setValue("Bearer " + token, forHTTPHeaderField: "Authorization")
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.urlCredentialStorage = nil
        config.httpCookieStorage = nil
        config.timeoutIntervalForResource = 30
        let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (bytes, response) = try await session.bytes(for: input)
        guard let http = response as? HTTPURLResponse, http.url == url else { throw PairingFailure.unexpected }
        var data = Data()
        for try await byte in bytes {
            guard data.count < 2_097_152 else { throw PairingFailure.unexpected }
            data.append(byte)
        }
        return HubHTTPResponse(statusCode: http.statusCode, body: data)
    }

    private var client: HubWireClient {
        get throws { try HubWireClient(baseURL: origin, bearerTokenProvider: { token }, transport: self) }
    }

    func latest() async throws -> Data? {
        do {
            guard case .ok(let blob, _) = try await client.fetchLatestTrustChain() else {
                throw PairingFailure.unexpected
            }
            return blob.blob
        } catch HubWireError.serverRefusal(statusCode: 404, code: "no_trust_chain") {
            return nil
        }
    }

    func confirm(_ entry: SignedTrustList, allowInitialUpload: Bool, markReviewed: Bool) async throws {
        let expected = try Data(ChainRequestDocument(chain: [entry]).encodedBytes())
        var current = try await latest()
        if current == nil, allowInitialUpload {
            _ = try await client.publishTrustChain(blob: expected)
            current = try await latest()
        }
        guard current == expected else { throw PairingFailure.trustConflict }
        if markReviewed, let device = entry.body.devices.first {
            struct Reviewed: Decodable { let ok: Bool; let deviceId: String }
            let url = origin.appending(path: "v1/pairings/\(device.deviceId)/reviewed")
            let receipt = try await send(.init(method: "POST", url: url, headers: [:], body: nil))
            guard receipt.statusCode == 200 else { throw PairingFailure.unexpected }
            let result = try JSONDecoder().decode(Reviewed.self, from: receipt.body)
            guard result.ok, result.deviceId == device.deviceId else { throw PairingFailure.trustConflict }
        }
    }

    func invitation(owner: P256PublicKeySPKI) async throws -> (Data, Date) {
        struct Invite: Decodable { let pairingToken, expiresAt: String }
        guard try await latest() == nil else { throw PairingFailure.trustConflict }
        let response = try await send(.init(method: "POST", url: origin.appending(path: "v1/pairings/invites"),
            headers: ["Content-Type": "application/json"], body: Data("{}".utf8)))
        guard response.statusCode == 200 else { throw PairingFailure.unexpected }
        let value = try JSONDecoder().decode(Invite.self, from: response.body)
        guard let end = ISO8601DateFormatter().date(from: value.expiresAt),
              end.timeIntervalSinceNow > 0, end.timeIntervalSinceNow <= 660 else { throw PairingFailure.unexpected }
        let code = try PairingCode(hubURL: origin, ownerKey: owner, ownerKeyFingerprint: owner.fingerprintHex,
                                   pairingToken: value.pairingToken)
        return (Data(try code.encodedBytes()), end)
    }

    func candidates() async throws -> [CompanionCandidate] {
        struct Pending: Decodable { let devices: [CompanionCandidate] }
        let result = try await send(.init(method: "GET", url: origin.appending(path: "v1/pairings/pending"),
                                           headers: [:], body: nil))
        guard result.statusCode == 200 else { throw PairingFailure.unexpected }
        let devices = try JSONDecoder().decode(Pending.self, from: result.body).devices
        guard devices.count <= 64, Set(devices.map(\.id)).count == devices.count else {
            throw PairingFailure.unexpected
        }
        for item in devices { _ = try item.validated() }
        return devices
    }
}
