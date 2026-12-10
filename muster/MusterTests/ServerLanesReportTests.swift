import XCTest

final class ServerLanesReportTests: XCTestCase {
    private let now = FleetTime.parse("2026-12-10T12:00:00Z")!

    private func makeLaneJSON(
        repo: String = "AI-Fleet-Coordinator",
        lane: String = "antigravity-demo",
        seat: String = "AG",
        branch: String = "ag/demo",
        host: String? = "mac",
        dirtyFiles: Int = 0,
        lastCommitSeconds: Int = 120
    ) -> String {
        let hostField = host.map { #""host":"\#($0)","# } ?? ""
        return """
        {"repo":"\(repo)","lane":"\(lane)","seat":"\(seat)","branch":"\(branch)",\(hostField)"dirtyFiles":\(dirtyFiles),"ageSeconds":60,"state":"OK","detached":false,"head":"abc1234","lastCommitSeconds":\(lastCommitSeconds),"path":null,"layout":"standard"}
        """
    }

    private func makeEnvelope(macLanes: [String]) throws -> FleetViewEnvelope {
        let json = """
        {
          "schemaVersion": 1,
          "tool": "fleet-view",
          "command": "status",
          "generatedAt": "2026-12-10T11:59:00Z",
          "host": "mac",
          "summary": { "lanes": \(macLanes.count), "pullRequests": 0, "claims": 0, "overallVerdict": "PASS" },
          "requestCounts": { "github": 0, "linear": 0, "githubMax": 60, "linearMax": 30 },
          "sections": {
            "lanes": { "state": "OK", "reason": "\(macLanes.count) mac", "items": [\(macLanes.joined(separator: ","))] },
            "pullRequests": { "state": "OK", "reason": "0 prs", "items": [] },
            "claims": { "state": "OK", "reason": "0 claims", "items": [] }
          },
          "notes": []
        }
        """
        return try JSONDecoder().decode(FleetViewEnvelope.self, from: Data(json.utf8))
    }

    private func makeServerLanesData(
        generatedAt: String = "2026-12-10T11:55:00Z",
        tool: String = "fleet-server-lanes",
        schemaVersion: Int = 1,
        lanes: [String]
    ) -> Data {
        let json = """
        {
          "schemaVersion": \(schemaVersion),
          "tool": "\(tool)",
          "host": "server",
          "generatedAt": "\(generatedAt)",
          "truncated": false,
          "totalLanes": \(lanes.count),
          "lanes": {
            "state": "OK",
            "reason": "\(lanes.count) server",
            "items": [\(lanes.joined(separator: ","))]
          }
        }
        """
        return Data(json.utf8)
    }

    func test_reader_parses_current_stale_and_invalid_server_lanes_reports() throws {
        let currentData = makeServerLanesData(lanes: [makeLaneJSON(host: "server")])
        guard case .current(let doc, _) = ServerLanesReportReader.parse(currentData, now: now) else {
            return XCTFail("expected .current")
        }
        XCTAssertEqual(doc.lanes.items.count, 1)
        XCTAssertEqual(doc.lanes.items.first?.host, .server)

        let staleData = makeServerLanesData(generatedAt: "2026-12-10T11:00:00Z", lanes: [])
        guard case .stale = ServerLanesReportReader.parse(staleData, now: now) else {
            return XCTFail("expected .stale")
        }

        let wrongTool = makeServerLanesData(tool: "other-tool", lanes: [])
        guard case .unavailable = ServerLanesReportReader.parse(wrongTool, now: now) else {
            return XCTFail("expected .unavailable for wrong tool")
        }

        let missing = ServerLanesReportReader.read(
            at: URL(fileURLWithPath: NSTemporaryDirectory()).appendingPathComponent(UUID().uuidString),
            now: now
        )
        guard case .unavailable = missing else {
            return XCTFail("expected .unavailable for missing file")
        }
    }

    func test_mixed_mac_and_server_lanes_merge_keep_unique_ids_group_counts_and_host_filter() throws {
        let macLane = makeLaneJSON(lane: "shared-slug", host: "mac", lastCommitSeconds: 60)
        let serverLane = makeLaneJSON(lane: "shared-slug", host: "server", lastCommitSeconds: 180)
        let env = try makeEnvelope(macLanes: [macLane])
        let serverData = makeServerLanesData(lanes: [serverLane])
        let reading = ServerLanesReportReader.parse(serverData, now: now)

        let merged = env.merging(serverLanes: reading)
        XCTAssertEqual(merged.sections.lanes.items.count, 2)
        XCTAssertEqual(Set(merged.sections.lanes.items.map(\.id)).count, 2)
        XCTAssertEqual(merged.lanesHeading, "Lanes Across The Fleet")

        let groups = FleetLaneGroup.groups(merged.sections.lanes.items)
        XCTAssertEqual(groups.count, 1)
        XCTAssertEqual(groups[0].macCount, 1)
        XCTAssertEqual(groups[0].serverCount, 1)
        XCTAssertTrue(groups[0].summaryText.contains("1 Mac, 1 Server"), groups[0].summaryText)

        var macFilter = FleetViewFilter()
        macFilter.host = .mac
        XCTAssertEqual(merged.sections.lanes.items.filter { macFilter.includes($0, app: nil) }.map(\.host), [.mac])

        var serverFilter = FleetViewFilter()
        serverFilter.host = .server
        XCTAssertEqual(merged.sections.lanes.items.filter { serverFilter.includes($0, app: nil) }.map(\.host), [.server])
    }

    func test_unavailable_server_lanes_preserves_mac_lanes_and_surfaces_attention_warning() throws {
        let macLane = makeLaneJSON(lane: "antigravity-mac-only", host: "mac")
        let env = try makeEnvelope(macLanes: [macLane])
        let unavailable: ServerLanesReading = .unavailable("No server lanes report has been copied to this Mac yet.")

        let merged = env.merging(serverLanes: unavailable)
        XCTAssertEqual(merged.sections.lanes.items.count, 1)
        XCTAssertEqual(merged.sections.lanes.items.first?.lane, "antigravity-mac-only")
        XCTAssertTrue(merged.lanesCaption.contains("Server lanes unavailable"))
        XCTAssertTrue(merged.attentionItems.contains(where: { $0.id == "unread:serverLanes" }))
    }

    @MainActor
    func test_fleet_view_store_merges_server_lanes_and_preserves_mac_when_server_missing() async throws {
        let env = try makeEnvelope(macLanes: [makeLaneJSON(lane: "mac-lane", host: "mac")])
        let serverReading = ServerLanesReportReader.parse(
            makeServerLanesData(lanes: [makeLaneJSON(lane: "server-lane", host: "server")]),
            now: now
        )
        let store = FleetViewStore(loader: FleetViewStore.Loader(
            loadView: { env },
            readTools: { FleetToolsReportReader.read(at: URL(fileURLWithPath: "/nonexistent"), now: self.now) },
            readServerLanes: { serverReading },
            readRegistry: { _, view, _ in
                FleetRegistrySummary(
                    apps: [FleetAppStatus(
                        acronym: "AFC", repo: "AI-Fleet-Coordinator", title: "AI Fleet Coordinator",
                        kind: "infra", codeDir: nil, hasCodeCheckout: false,
                        lanes: WorkCount(observed: view?.sections.lanes.items.count ?? 0, complete: true),
                        dirtyLanes: 0,
                        unreadableLanes: 0,
                        pullRequests: WorkCount(observed: 0, complete: true),
                        actionPullRequests: 0,
                        claims: WorkCount(observed: 0, complete: true),
                        expiredClaims: 0,
                        state: .inProgress,
                        reasons: []
                    )],
                    codingApps: [],
                    toolsNote: nil
                )
            },
            locateRoot: { URL(fileURLWithPath: "/tmp/mock-root") }
        ))
        await store.refresh()
        XCTAssertEqual(store.envelope?.sections.lanes.items.count, 2)
        XCTAssertEqual(store.registrySummary.apps.first?.activeLanes, 2)
    }
}
