import XCTest
import MusterKit
import MusterRemote
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

/// The Mac bridge's publisher: every source kind builds a payload the phone's own
/// `PublishedReadings` accepts, a missing or malformed file gives no reading, and with the
/// bridge off nothing is built and no key is read.
final class BridgePublisherTests: XCTestCase {
    private let nowSeconds: Int64 = 1_795_000_000
    private let deviceId = "d-" + String(repeating: "ab", count: 12)

    private var now: Date { Date(timeIntervalSince1970: TimeInterval(nowSeconds)) }

    /// A whole-second time `secondsAgo` before the clock, in the spec's own form.
    private func text(_ secondsAgo: Int64) -> String {
        SpecTime.format(nowSeconds - secondsAgo)
    }

    private func data(_ json: String) -> Data { Data(json.utf8) }

    // MARK: - Fixtures: one report file per source kind the design lists for the Mac

    private func macServices() -> Data {
        data("""
        {"schemaVersion":1,"tool":"fleet-mac-services","generatedAt":"\(text(120))","host":"mac",
         "agents":[
           {"label":"com.example.fixture-doctor","plistInRepo":true,"installed":true,"loaded":true,
            "pid":4242,"lastExitStatus":0,"controllable":true},
           {"label":"com.example.fixture-mac-services","plistInRepo":true,"installed":true,"loaded":false,
            "controllable":true},
           {"label":"com.example.fixture-unreadable","installed":true,"loaded":true,"error":"timeout"}
         ]}
        """)
    }

    private func appProcesses() -> Data {
        data("""
        {"schemaVersion":1,"tool":"fleet-app-processes","generatedAt":"\(text(180))",
         "apps":[{"acronym":"AFC","displayName":"AI Fleet Coordinator"}],
         "hosts":[
           {"host":"mac","reachable":true,"complete":true,"truncated":false,"notes":[],
            "processes":[
              {"app":"AFC","pid":4242,"executable":"node","launchdLabel":"com.example.fixture",
               "state":"running","matchedBy":"launchd"},
              {"app":"AFC","pid":4243,"executable":"python3","pm2Name":"fixture-worker",
               "state":"sleeping","matchedBy":"pm2"}
            ]},
           {"host":"server","reachable":true,"processes":[
              {"app":"AFC","pid":1,"executable":"server-only","state":"running"}]}
         ]}
        """)
    }

    private func virtualMachines() -> [String: Data] {
        [
            "vm-1": data("""
            {"schemaVersion":1,"tool":"fleet-vm-status","generatedAt":"\(text(600))",
             "hostLabel":"Fixture Desktop","seats":["AG"],"uptimeSec":3600,"load1":0.5,"cpuCount":8,
             "disks":[{"mount":"/","totalBytes":100,"freeBytes":50}]}
            """),
        ]
    }

    private func bearers() -> Data {
        data("""
        {"schemaVersion":1,"ok":true,"generatedAt":"\(text(240))","rows":[
          {"identity":"AG","kind":"Seat Bearer","active":true,"expired":false,
           "expiresAt":"2027-01-01T00:00:00Z","missingRecords":[]},
          {"identity":"OPENCODE","kind":"Seat Bearer","active":false,"expired":true,
           "missingRecords":["linear"]}
        ]}
        """)
    }

    private func workerHealth() -> Data {
        data("""
        {"schemaVersion":1,"tool":"fleet-worker-health","generatedAt":"\(text(300))","reachable":true,
         "worst":"warn","seats":[
           {"seat":"AG","state":"ok","minted":true},
           {"seat":"CODEX","state":"warn"},
           {"seat":"CLAUDE","state":"fail"}
         ]}
        """)
    }

    private func doctor() -> Data {
        data("""
        {"schemaVersion":1,"tool":"fleet-tools-doctor","generatedAt":"\(text(360))","hosts":[
          {"host":"mac","reachable":true,"schemaVersion":1,"generatedAt":"\(text(360))","checks":[
            {"check":"tool:node","tool":"node","state":"ok","version":"22.1.0","basis":"path"},
            {"check":"tool:gh","tool":"gh","state":"missing","basis":"not installed"}
          ]},
          {"host":"server","reachable":true,"generatedAt":"\(text(360))","checks":[
            {"check":"tool:git","tool":"git","state":"ok"}
          ]}
        ]}
        """)
    }

    private func opsAudit() -> Data {
        data("""
        {"time":"\(text(3600))","host":"mac","verb":"restart","target":"fixture-tools-mcp","result":"done","via":"muster"}
        {"time":"\(text(1800))","host":"mac","verb":"stop","target":"fixture-worker","result":"refused"}
        """)
    }

    private func knobsAudit() -> Data {
        data("""
        {"time":"\(text(2700))","seat":"AG","key":"WAKE_CAP","old":"20","new":"25","result":"written"}
        {"time":"\(text(2400))","seat":"AG","key":"WAKE_CAP","old":"25","new":null,"result":"written"}
        """)
    }

    private func driftHistory() -> Data {
        data("""
        {"schemaVersion":1,"transitions":[
          {"id":"E621E1F8-C36C-495A-93FC-0C247A3E6E5F","at":"\(text(900))","seat":"CODEX",
           "kind":"hooks","ruleID":"hooks-lane-guard","fromState":"passed","toState":"drift"}
        ]}
        """)
    }

    private func knobCopy() -> Data {
        data("""
        {"schema":1,"project":"fixture","environment":"prod","saved_epoch":\(nowSeconds - 600),
         "saved_at":"\(text(600))","knobs":{"WAKE_CAP":"25","MUSTER_BRIDGE":"off"}}
        """)
    }

    private func contents() -> MacReportContents {
        var contents = MacReportContents()
        contents.macServices = macServices()
        contents.appProcesses = appProcesses()
        contents.virtualMachines = virtualMachines()
        contents.bearers = bearers()
        contents.workerHealth = workerHealth()
        contents.doctor = doctor()
        contents.opsAudit = opsAudit()
        contents.knobsAudit = knobsAudit()
        contents.driftHistory = driftHistory()
        contents.knobCopy = knobCopy()
        return contents
    }

    // MARK: - The pure builder

    func testEveryMacSourceKindBuildsAProjectionThePhoneReads() throws {
        let projections = MacReadingProjections.build(from: contents(), now: now)
        XCTAssertEqual(projections.map(\.source), MacReadingProjections.sources)

        var readings = PublishedReadings()
        for projection in projections {
            let metadata = PublishedReadingMetadata(
                host: "mac", source: projection.source, schema: 1,
                collectedAt: projection.collectedAt.date, publishedAt: projection.collectedAt.date)
            XCTAssertNoThrow(
                try readings.ingest(metadata, payload: projection.payload, now: now),
                "\(projection.source) is not a payload MusterKit reads")
        }

        let snapshot = readings.snapshot(at: now)
        XCTAssertEqual(snapshot.agents.count, 3)
        XCTAssertEqual(snapshot.processes.count, 2)
        XCTAssertFalse(
            snapshot.processes.contains { $0.title == "server-only" },
            "a Mac reading never carries another host's processes")
        XCTAssertEqual(snapshot.machines.count, 1)
        XCTAssertEqual(snapshot.bearers.count, 2)
        XCTAssertEqual(snapshot.tools.count, 5, "two doctor tools and three Worker seats")
        XCTAssertEqual(snapshot.knobs.count, 2)
        XCTAssertEqual(snapshot.drift.count, 1)
        XCTAssertEqual(snapshot.history.count, 4)
        XCTAssertEqual(snapshot.agents.first?.state, .healthy)
        XCTAssertEqual(snapshot.agents.dropFirst().first?.state, .attention, "installed and not loaded")
        XCTAssertEqual(snapshot.tools.first { $0.id == "mac-worker-AG" }?.state, .healthy)
        XCTAssertEqual(snapshot.tools.first { $0.id == "mac-worker-CODEX" }?.state, .attention)
        XCTAssertEqual(snapshot.tools.first { $0.id == "mac-worker-CLAUDE" }?.state, .attention)
    }

    func testNoPathLeavesTheMacInAProjection() throws {
        for projection in MacReadingProjections.build(from: contents(), now: now) {
            let text = String(decoding: projection.payload, as: UTF8.self)
            XCTAssertFalse(text.contains("/Users/"), projection.source)
            XCTAssertFalse(text.contains("/mnt/"), projection.source)
            XCTAssertFalse(text.contains("/private/"), projection.source)
        }
    }

    func testAMissingFileGivesNoReading() {
        XCTAssertTrue(MacReadingProjections.build(from: MacReportContents(), now: now).isEmpty)
    }

    func testAMalformedOrOtherVersionFileGivesNoReading() {
        var broken = contents()
        broken.macServices = data("{\"schemaVersion\":1")
        broken.bearers = data("not json at all")
        broken.workerHealth = data("{\"schemaVersion\":2,\"tool\":\"fleet-worker-health\"}")
        broken.doctor = data("{\"schemaVersion\":1,\"tool\":\"another-tool\",\"hosts\":[]}")
        let sources = MacReadingProjections.build(from: broken, now: now).map(\.source)
        XCTAssertFalse(sources.contains("mac-agents"))
        XCTAssertFalse(sources.contains("bearers"))
        XCTAssertFalse(sources.contains("worker-health"))
        XCTAssertFalse(sources.contains("doctor-report"))
        XCTAssertTrue(sources.contains("app-processes"), "one bad file costs only its own reading")
    }

    func testAReportTimeInTheFutureIsClampedToNow() throws {
        var future = contents()
        future.macServices = data("""
        {"schemaVersion":1,"tool":"fleet-mac-services","generatedAt":"\(text(-3_600))","agents":[]}
        """)
        let projection = try XCTUnwrap(
            MacReadingProjections.build(from: future, now: now).first { $0.source == "mac-agents" })
        XCTAssertEqual(projection.collectedAt.text, text(0))
    }

    func testAKnobValueThePhoneCannotReadIsDroppedAndTheRowKeepsItsState() throws {
        var contents = self.contents()
        contents.knobCopy = data("""
        {"schema":1,"saved_epoch":\(nowSeconds - 60),"knobs":{"WAKE_CAP":"25","ODD_ONE":"/a/path"}}
        """)
        let projection = try XCTUnwrap(
            MacReadingProjections.build(from: contents, now: now).first { $0.source == "controls" })
        var readings = PublishedReadings()
        try readings.ingest(
            PublishedReadingMetadata(
                host: "mac", source: "controls", schema: 1,
                collectedAt: projection.collectedAt.date, publishedAt: projection.collectedAt.date),
            payload: projection.payload, now: now)
        XCTAssertEqual(readings.snapshot(at: now).knobs.count, 2)
        XCTAssertFalse(
            String(decoding: projection.payload, as: UTF8.self).contains("/a/path"))
    }

    // MARK: - Sealing and signing

    private func makeTrustList(readingKey: P256.KeyAgreement.PrivateKey) throws -> SignedTrustList {
        func key(_ privateKey: P256.KeyAgreement.PrivateKey) throws -> P256PublicKeySPKI {
            try P256PublicKeySPKI(x963: Array(privateKey.publicKey.x963Representation))
        }
        let device = try TrustListDevice(
            deviceId: deviceId, name: "Fixture Phone",
            approvalKey: try key(P256.KeyAgreement.PrivateKey()),
            requestKey: try key(P256.KeyAgreement.PrivateKey()),
            readingKey: try key(readingKey),
            notificationKey: try key(P256.KeyAgreement.PrivateKey()))
        var services: [TrustListServices.ServiceName: P256PublicKeySPKI?] = [:]
        for name in TrustListServices.ServiceName.allCases { services[name] = .some(nil) }
        let body = try TrustListBody(
            version: 1, previousSHA256: nil,
            issuedAt: try XCTUnwrap(SpecTime(text: text(0))),
            ownerKey: try key(P256.KeyAgreement.PrivateKey()),
            closed: false, devices: [device],
            services: try TrustListServices(keys: services), reopenTag: nil)
        return try SignedTrustList(
            body: body,
            ownerSignature: try P256SigningKey().sign(Array("fixture".utf8)),
            countersignatures: [])
    }

    func testTheEnvelopeIsSignedSealedToEveryDeviceOnTheAppliedTrustList() throws {
        let projection = try XCTUnwrap(
            MacReadingProjections.build(from: contents(), now: now).first { $0.source == "mac-agents" })
        let signingKey = P256SigningKey()
        let readingKey = P256.KeyAgreement.PrivateKey()
        let publisher = MacReadingPublisher(
            trustList: try makeTrustList(readingKey: readingKey), signingKey: signingKey)
        let envelope = try publisher.envelope(
            for: projection, publishedAt: try XCTUnwrap(ReportTimestamp(text: text(0))))

        XCTAssertEqual(envelope.host, .mac)
        XCTAssertEqual(envelope.source, "mac-agents")
        XCTAssertEqual(envelope.schema, 1)
        XCTAssertEqual(envelope.trustListVersion, 1)
        XCTAssertEqual(envelope.recipients, [deviceId])
        XCTAssertTrue(envelope.verify(with: try signingKey.publicKey))

        let opened = try envelope.open(
            for: deviceId, readingPrivateKey: readingKey, publisherKey: try signingKey.publicKey)
        XCTAssertEqual(opened.plaintext, Array(projection.payload))
        XCTAssertEqual(try ReadingEnvelope.parse(try envelope.encodedBytes()), envelope)
    }

    // MARK: - The bridge switch

    private struct StubTransport: HubHTTPTransport {
        func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
            let device = URLComponents(url: request.url, resolvingAgainstBaseURL: false)?
                .queryItems?.first { $0.name == "to" }?.value ?? ""
            return HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"ok":true,"id":1,"device_id":"\#(device)"}"#.utf8))
        }
    }

    private struct FailingTransport: HubHTTPTransport {
        struct Offline: Error {}

        func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
            throw Offline()
        }
    }

    private final class RecordingTransport: HubHTTPTransport, @unchecked Sendable {
        private(set) var requests: [HubHTTPRequest] = []
        private var nextId: Int64 = 1

        func send(_ request: HubHTTPRequest) async throws -> HubHTTPResponse {
            requests.append(request)
            let device = URLComponents(url: request.url, resolvingAgainstBaseURL: false)?
                .queryItems?.first { $0.name == "to" }?.value ?? ""
            let id = nextId
            nextId += 1
            return HubHTTPResponse(
                statusCode: 200,
                body: Data(#"{"ok":true,"id":\#(id),"device_id":"\#(device)"}"#.utf8))
        }
    }

    func testWithTheBridgeOffNothingIsBuiltAndNoKeyIsRead() async throws {
        let store = BridgeSettingsStore(
            defaults: UserDefaults(suiteName: "muster-bridge-off-\(UUID().uuidString)")!)
        var keyReads = 0
        var trustListReads = 0
        var transports = 0
        let bridge = MacBridge(
            store: store,
            readReports: { self.contents() },
            loadSigningKey: { keyReads += 1; return P256SigningKey() },
            loadTrustList: {
                trustListReads += 1
                return try self.makeTrustList(readingKey: P256.KeyAgreement.PrivateKey())
            },
            makeTransport: { _ in transports += 1; return StubTransport() },
            bearerToken: { "" })

        let sent = try await bridge.publish(now: now)
        XCTAssertEqual(sent, 0)
        XCTAssertEqual(keyReads, 0, "the bridge reads no key while it is off")
        XCTAssertEqual(trustListReads, 0)
        XCTAssertEqual(transports, 0, "no transport is built while the bridge is off")
        XCTAssertNil(store.load().lastPublishAt)
    }

    func testWithTheBridgeOnEveryProjectionIsSealedAndUploaded() async throws {
        let defaults = UserDefaults(suiteName: "muster-bridge-on-\(UUID().uuidString)")!
        var settings = BridgeSettings()
        settings.isEnabled = true
        settings.hubURLText = "https://muster.example.com"
        BridgeSettingsStore(defaults: defaults).save(settings)
        let recorder = RecordingTransport()
        let bridge = MacBridge(
            store: BridgeSettingsStore(defaults: defaults),
            readReports: { self.contents() },
            loadSigningKey: { P256SigningKey() },
            loadTrustList: { try self.makeTrustList(readingKey: P256.KeyAgreement.PrivateKey()) },
            makeTransport: { _ in recorder },
            bearerToken: { "fixture-token" })

        let sent = try await bridge.publish(now: now)
        XCTAssertEqual(sent, MacReadingProjections.sources.count)
        XCTAssertEqual(recorder.requests.count, MacReadingProjections.sources.count)
        XCTAssertTrue(recorder.requests.allSatisfy {
            $0.method == "POST" && $0.url.path == "/v1/envelopes"
                && $0.url.query == "to=\(deviceId)"
                && $0.headers["Authorization"] == "Bearer fixture-token"
        })
        XCTAssertEqual(BridgeSettingsStore(defaults: defaults).load().lastPublishAt, now)
    }

    func testUploaderRejectsPlainHTTPByDefault() async throws {
        let projection = try XCTUnwrap(
            MacReadingProjections.build(from: contents(), now: now).first { $0.source == "mac-agents" })
        let signingKey = P256SigningKey()
        let readingKey = P256.KeyAgreement.PrivateKey()
        let publisher = MacReadingPublisher(
            trustList: try makeTrustList(readingKey: readingKey), signingKey: signingKey)
        let envelope = try publisher.envelope(
            for: projection, publishedAt: try XCTUnwrap(ReportTimestamp(text: text(0))))
        let uploader = MacReadingUploader(
            baseURL: URL(string: "http://hub.example.com")!,
            transport: StubTransport(),
            bearerTokenProvider: { "fixture-token" })
        do {
            try await uploader.upload(envelope)
            XCTFail("Expected badHubURL for plain HTTP")
        } catch let error as MacBridgeError {
            XCTAssertEqual(error, .badHubURL)
        }
    }

    func testUploaderReportsTransportFailureAsOutcomeUnknown() async throws {
        let projection = try XCTUnwrap(
            MacReadingProjections.build(from: contents(), now: now).first { $0.source == "mac-agents" })
        let signingKey = P256SigningKey()
        let readingKey = P256.KeyAgreement.PrivateKey()
        let publisher = MacReadingPublisher(
            trustList: try makeTrustList(readingKey: readingKey), signingKey: signingKey)
        let envelope = try publisher.envelope(
            for: projection, publishedAt: try XCTUnwrap(ReportTimestamp(text: text(0))))
        let uploader = MacReadingUploader(
            baseURL: URL(string: "https://hub.example.com")!,
            transport: FailingTransport(),
            bearerTokenProvider: { "fixture-token" })
        do {
            try await uploader.upload(envelope)
            XCTFail("Expected hubOutcomeUnknown for a transport failure")
        } catch let error as MacBridgeError {
            XCTAssertEqual(error, .hubOutcomeUnknown)
        }
    }

    func testProcessExecutablePathIsSanitizedToBasename() throws {
        var c = MacReportContents()
        c.appProcesses = data("""
        {"schemaVersion":1,"tool":"fleet-app-processes","generatedAt":"\(text(60))",
         "hosts":[
           {"host":"mac","processes":[
             {"pid":101,"executable":"/usr/local/bin/node","state":"running","matchedBy":"pm2"}
           ]}
         ]}
        """)
        let proj = try XCTUnwrap(
            MacReadingProjections.build(from: c, now: now).first { $0.source == "app-processes" })
        let text = String(decoding: proj.payload, as: UTF8.self)
        XCTAssertTrue(text.contains("\"executable\":\"node\""))
        XCTAssertFalse(text.contains("/usr/local/bin/"))
    }
}
