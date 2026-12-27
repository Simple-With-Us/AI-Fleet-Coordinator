import XCTest
import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif
@testable import MusterRemote

final class NotificationEnvelopeTests: XCTestCase {

    private func buildTrustList(
        ownerKey: P256SigningKey,
        serverPublisher: P256SigningKey,
        device: TrustListDevice,
        version: Int64 = 1,
        closed: Bool = false
    ) throws -> SignedTrustList {
        let services = try TrustListServices(keys: [
            .macPublisher: nil,
            .macExecutor: nil,
            .macAgreement: nil,
            .serverPublisher: try serverPublisher.publicKey,
            .serverExecutor: nil,
            .serverExecutorAgreement: nil,
            .serverHelper: nil,
        ])
        let body = try TrustListBody(
            version: version,
            previousSHA256: nil,
            issuedAt: SpecTime(text: "2026-12-19T04:00:00Z")!,
            ownerKey: try ownerKey.publicKey,
            closed: closed,
            devices: closed ? [] : [device],
            services: services,
            reopenTag: nil
        )
        let bodyBytes = try body.toCanonicalValue().canonicalBytes()
        let sig = try ownerKey.sign(MusterMessagePrefix.trustList + bodyBytes)
        return try SignedTrustList(body: body, ownerSignature: sig, countersignatures: [])
    }

    func testAttentionEventSealOpenAndFailureModes() throws {
        let ownerKey = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let serverPub = try TestKeys.signingKey(label: "server publisher")
        let roguePub = try TestKeys.signingKey(label: TestKeys.Labels.rogueHelper)
        let bundle = DeviceKeyBundle.generate()
        let device = try bundle.makeTrustListDevice(name: "Fixture Phone")
        let trustList = try buildTrustList(ownerKey: ownerKey, serverPublisher: serverPub, device: device)

        let eventId = String(repeating: "a", count: 32)
        let payload = try AttentionEventPayload(
            eventId: eventId,
            ruleId: "server.service-down",
            host: .server,
            subject: "fixture-service",
            severity: .critical,
            summary: "Fixture service stopped responding.",
            createdAt: ReportTimestamp(text: "2026-12-19T05:00:00Z")!,
            expiresAt: ReportTimestamp(text: "2026-12-19T05:15:00Z")!,
            trustListVersion: 1
        )
        let sealed = try AttentionEventEnvelope.seal(
            payload: payload,
            deviceId: device.deviceId,
            deviceNotificationPublicKey: device.notificationKey,
            publisherSigningKey: serverPub
        )

        let now = ReportTimestamp(text: "2026-12-19T05:01:00Z")!.date
        let opened = try AttentionEventEnvelope.open(
            sealed,
            expectedDeviceId: device.deviceId,
            expectedEventId: eventId,
            notificationPrivateKey: bundle.notificationKey,
            appliedTrustList: trustList,
            now: now
        )
        XCTAssertEqual(opened, payload)

        // Expired event fails closed.
        let afterExpiry = ReportTimestamp(text: "2026-12-19T05:15:00Z")!.date
        XCTAssertThrowsError(
            try AttentionEventEnvelope.open(
                sealed,
                expectedDeviceId: device.deviceId,
                expectedEventId: eventId,
                notificationPrivateKey: bundle.notificationKey,
                appliedTrustList: trustList,
                now: afterExpiry
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .expired)
        }

        // Events older than 15 minutes (900s) are dropped even if expiresAt is still in the future.
        let longLived = try AttentionEventPayload(
            eventId: String(repeating: "c", count: 32),
            ruleId: "server.service-down",
            host: .server,
            subject: "fixture-service",
            severity: .warning,
            summary: "Fixture delayed event.",
            createdAt: ReportTimestamp(text: "2026-12-19T05:00:00Z")!,
            expiresAt: ReportTimestamp(text: "2026-12-19T09:00:00Z")!,
            trustListVersion: 1
        )
        let sealedLongLived = try AttentionEventEnvelope.seal(
            payload: longLived,
            deviceId: device.deviceId,
            deviceNotificationPublicKey: device.notificationKey,
            publisherSigningKey: serverPub
        )
        let twentyMinutesLater = ReportTimestamp(text: "2026-12-19T05:20:00Z")!.date
        XCTAssertThrowsError(
            try AttentionEventEnvelope.open(
                sealedLongLived,
                expectedDeviceId: device.deviceId,
                expectedEventId: longLived.eventId,
                notificationPrivateKey: bundle.notificationKey,
                appliedTrustList: trustList,
                now: twentyMinutesLater
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .expired)
        }

        // Rogue publisher signature is rejected.
        let rogueSealed = try AttentionEventEnvelope.seal(
            payload: payload,
            deviceId: device.deviceId,
            deviceNotificationPublicKey: device.notificationKey,
            publisherSigningKey: roguePub
        )
        XCTAssertThrowsError(
            try AttentionEventEnvelope.open(
                rogueSealed,
                expectedDeviceId: device.deviceId,
                expectedEventId: eventId,
                notificationPrivateKey: bundle.notificationKey,
                appliedTrustList: trustList,
                now: now
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .signatureInvalid)
        }

        // Mismatched expectedEventId fails before decryption.
        XCTAssertThrowsError(
            try AttentionEventEnvelope.open(
                sealed,
                expectedDeviceId: device.deviceId,
                expectedEventId: String(repeating: "b", count: 32),
                notificationPrivateKey: bundle.notificationKey,
                appliedTrustList: trustList,
                now: now
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .eventIdMismatch)
        }

        // Subject containing paths or URLs is refused at construction.
        XCTAssertThrowsError(
            try AttentionEventPayload(
                eventId: eventId,
                ruleId: "server.service-down",
                host: .server,
                subject: "/etc/fixture/secret",
                severity: .warning,
                summary: "Fixture warning.",
                createdAt: ReportTimestamp(text: "2026-12-19T05:00:00Z")!,
                expiresAt: ReportTimestamp(text: "2026-12-19T05:15:00Z")!,
                trustListVersion: 1
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .badSubject)
        }

        // Credential-shaped text is refused in both subject and summary without echoing the value.
        XCTAssertThrowsError(
            try AttentionEventPayload(
                eventId: eventId,
                ruleId: "server.service-down",
                host: .server,
                subject: "ghp" + "_fixturemarker",
                severity: .warning,
                summary: "Fixture warning.",
                createdAt: ReportTimestamp(text: "2026-12-19T05:00:00Z")!,
                expiresAt: ReportTimestamp(text: "2026-12-19T05:15:00Z")!,
                trustListVersion: 1
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .badSubject)
        }

        XCTAssertThrowsError(
            try AttentionEventPayload(
                eventId: eventId,
                ruleId: "server.service-down",
                host: .server,
                subject: "fixture-service",
                severity: .warning,
                summary: "Failed with " + "sk-" + "fixturemarker",
                createdAt: ReportTimestamp(text: "2026-12-19T05:00:00Z")!,
                expiresAt: ReportTimestamp(text: "2026-12-19T05:15:00Z")!,
                trustListVersion: 1
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .badSummary)
        }
    }

    func testNotificationEventDeduplicatorEnforces24HourWindow() {
        var dedup = NotificationEventDeduplicator()
        let id1 = String(repeating: "1", count: 32)
        let id2 = String(repeating: "2", count: 32)
        let t0 = ReportTimestamp(text: "2026-12-19T05:00:00Z")!.date
        let withinWindow = t0.addingTimeInterval(23 * 3600)
        let afterWindow = t0.addingTimeInterval(24 * 3600 + 1)

        XCTAssertTrue(dedup.recordIfNew(id1, now: t0))
        XCTAssertFalse(dedup.recordIfNew(id1, now: withinWindow))
        XCTAssertFalse(dedup.recordIfNew("not-hex", now: t0))
        XCTAssertTrue(dedup.recordIfNew(id2, now: withinWindow))
        XCTAssertTrue(dedup.contains(id1, now: withinWindow))
        XCTAssertFalse(dedup.contains(id1, now: afterWindow))
        // After 24 hours have elapsed, id1 is pruned and may be admitted again.
        XCTAssertTrue(dedup.recordIfNew(id1, now: afterWindow))
        XCTAssertTrue(dedup.contains(id2, now: afterWindow))
    }

    func testWidgetSummaryEnvelopeRoundTripAndValidation() throws {
        let ownerKey = try TestKeys.signingKey(label: TestKeys.Labels.owner)
        let serverPub = try TestKeys.signingKey(label: "server publisher")
        let bundle = DeviceKeyBundle.generate()
        let device = try bundle.makeTrustListDevice(name: "Fixture Tablet")
        let trustList = try buildTrustList(ownerKey: ownerKey, serverPublisher: serverPub, device: device)

        let widgetEventId = String(repeating: "d", count: 32)
        let payload = try WidgetSummaryPayload(
            eventId: widgetEventId,
            host: .server,
            status: .attention,
            collectedAt: ReportTimestamp(text: "2026-12-19T05:00:00Z")!,
            createdAt: ReportTimestamp(text: "2026-12-19T05:00:05Z")!,
            expiresAt: ReportTimestamp(text: "2026-12-19T05:10:00Z")!,
            trustListVersion: 1
        )
        let sealed = try WidgetSummaryEnvelope.seal(
            payload: payload,
            deviceId: device.deviceId,
            deviceNotificationPublicKey: device.notificationKey,
            publisherSigningKey: serverPub
        )

        let now = ReportTimestamp(text: "2026-12-19T05:05:00Z")!.date
        let opened = try WidgetSummaryEnvelope.open(
            sealed,
            expectedDeviceId: device.deviceId,
            expectedEventId: widgetEventId,
            notificationPrivateKey: bundle.notificationKey,
            appliedTrustList: trustList,
            now: now
        )
        XCTAssertEqual(opened, payload)

        // Mismatched expectedEventId fails closed.
        XCTAssertThrowsError(
            try WidgetSummaryEnvelope.open(
                sealed,
                expectedDeviceId: device.deviceId,
                expectedEventId: String(repeating: "e", count: 32),
                notificationPrivateKey: bundle.notificationKey,
                appliedTrustList: trustList,
                now: now
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .eventIdMismatch)
        }

        // Lifetime over 1 hour is refused.
        XCTAssertThrowsError(
            try WidgetSummaryPayload(
                eventId: widgetEventId,
                host: .server,
                status: .reported,
                collectedAt: ReportTimestamp(text: "2026-12-19T05:00:00Z")!,
                createdAt: ReportTimestamp(text: "2026-12-19T05:00:05Z")!,
                expiresAt: ReportTimestamp(text: "2026-12-19T07:00:00Z")!,
                trustListVersion: 1
            )
        ) { error in
            XCTAssertEqual(error as? NotificationEnvelopeError, .badTimestamp)
        }
    }
}
