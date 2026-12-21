import CoreImage
import CoreImage.CIFilterBuiltins
import MusterRemote
import SwiftUI

@MainActor
struct CompanionPairingPane: View {
    @Environment(CompanionPairingModel.self) private var model
    @Environment(\.scenePhase) private var scenePhase
    @State private var showingInvitation = false

    private static let timestamp: DateFormatter = {
        let formatter = DateFormatter()
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.timeZone = TimeZone(identifier: "America/Chicago")
        formatter.dateFormat = "MMM d, yyyy h:mm a"
        return formatter
    }()

    var body: some View {
        MusterSettingsPane {
            Section("Read-Only Sharing") {
                Toggle(isOn: Binding(get: { model.enabled }, set: { enabled in
                    if !enabled { hideInvitation() }
                    Task { await model.setEnabled(enabled) }
                })) {
                    Label("Publish From This Mac", systemImage: "ipad.and.iphone")
                }
                .toggleStyle(.switch)
                .disabled(model.busy)
                if !model.enabled {
                    Label("Offline · Sharing is off.", systemImage: "pause.circle")
                        .foregroundStyle(.secondary)
                }
                LabeledContent("Hub", value: model.hubAddress.isEmpty ? "Not Provisioned" : model.hubAddress)
                LabeledContent("Last Published", value: model.lastPublished.map(Self.timestamp.string(from:)) ?? "Never")
                if model.enabled {
                    HStack {
                        Button("Refresh") { Task { await model.reload() } }
                        Button("Publish Now") { Task { await model.publish() } }
                            .disabled(model.paired.isEmpty)
                        Spacer()
                        Button("Stop Mac Publishing") {
                            hideInvitation()
                            Task { await model.setEnabled(false) }
                        }
                    }
                    .disabled(model.busy)
                }
                if model.busy {
                    HStack {
                        ProgressView().controlSize(.small)
                        Text("Working…")
                    }
                }
                if !model.message.isEmpty {
                    Text(verbatim: model.message)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }

            Section("Mac Owner Fingerprint") {
                if let fingerprint = comparisonFingerprint(model.ownerFingerprint) {
                    fingerprintText(fingerprint)
                } else {
                    Text("Unavailable").foregroundStyle(.secondary)
                }
            }

            if model.enabled && model.paired.isEmpty {
                Section("Pair Your First iPhone or iPad") {
                    if showingInvitation, scenePhase == .active, let code = model.code,
                       let expires = model.expires, expires > Date() {
                        PairingQRCode(code: code)
                            .frame(maxWidth: .infinity)
                        Text("Scan with Muster on your device, then compare its Mac owner fingerprint with the one above.")
                        HStack {
                            Text("Expires \(Self.timestamp.string(from: expires))")
                                .font(.caption).foregroundStyle(.secondary)
                            Spacer()
                            Button("Hide Code", action: hideInvitation)
                                .disabled(model.busy)
                        }
                    } else {
                        Button("Show Pairing Code") {
                            model.hideCode()
                            showingInvitation = true
                            Task { await model.invite() }
                        }
                        .disabled(model.busy)
                    }
                }
                if !model.pending.isEmpty {
                    Section("Pending Approval") {
                        ForEach(model.pending) { candidate in
                            CandidateApprovalRow(candidate: candidate, model: model)
                                .id(candidate.fingerprint)
                        }
                    }
                }
            }

            Section("First Device") {
                if model.paired.isEmpty {
                    Text("This Mac can enroll one iPhone or iPad as its first device.")
                        .foregroundStyle(.secondary)
                } else {
                    ForEach(model.paired) { device in
                        LabeledContent {
                            Text(verbatim: device.deviceId).font(.caption.monospaced())
                        } label: {
                            Text(verbatim: device.name)
                        }
                    }
                    Label(model.hubConfirmed ? "Confirmed by the Hub" : "Approved on This Mac",
                          systemImage: model.hubConfirmed ? "checkmark.circle" : "clock")
                    if model.enabled && !model.hubConfirmed {
                        Text("Refresh to confirm the saved approval with the hub, then choose Publish Now.")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
        }
        .task(id: model.expires) {
            guard let expires = model.expires else { return }
            do { try await Task.sleep(for: .seconds(max(0, expires.timeIntervalSinceNow))) }
            catch { return }
            if model.expires == expires { hideInvitation() }
        }
        .onChange(of: model.enabled) { _, enabled in
            if !enabled { hideInvitation() }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase != .active { hideInvitation() }
        }
        .onDisappear(perform: hideInvitation)
    }

    private func hideInvitation() {
        showingInvitation = false
        model.hideCode()
    }
}

@MainActor
private struct CandidateApprovalRow: View {
    let candidate: CompanionCandidate
    let model: CompanionPairingModel
    @State private var compared = false

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(verbatim: candidate.name).font(.headline)
            LabeledContent("Device ID") {
                Text(verbatim: candidate.id).font(.caption.monospaced())
            }
            if let fingerprint = comparisonFingerprint(candidate.fingerprint) {
                Text("Device Verification Fingerprint").font(.subheadline)
                fingerprintText(fingerprint)
                Toggle("All Groups Match the Fingerprint on My Device", isOn: $compared)
                    .toggleStyle(.checkbox)
                Button("Approve Device") {
                    guard compared, model.enabled, !model.busy,
                          model.pending.contains(where: {
                              $0.id == candidate.id && $0.fingerprint == candidate.fingerprint
                          }) else { return }
                    compared = false
                    Task { await model.approve(candidate) }
                }
                .disabled(!compared)
            } else {
                Label("Device fingerprint unavailable.", systemImage: "exclamationmark.triangle")
            }
        }
        .disabled(model.busy)
        .onDisappear { compared = false }
    }
}

private func comparisonFingerprint(_ value: String) -> String? {
    try? DeviceKeyBundle.formatFingerprintForComparison(value.filter { !$0.isWhitespace }.lowercased())
}

private func fingerprintText(_ value: String) -> some View {
    Text(verbatim: value)
        .font(.callout.monospaced())
        .fixedSize(horizontal: false, vertical: true)
}

private struct PairingQRCode: View {
    let code: Data
    private static let context = CIContext(options: [.cacheIntermediates: false])

    var body: some View {
        if let image = image() {
            let size = CGFloat(image.width) * max(1, floor(250 / CGFloat(image.width)))
            Image(decorative: image, scale: 1)
                .interpolation(.none)
                .resizable()
                .frame(width: size, height: size)
                .privacySensitive()
                .accessibilityHidden(false)
                .accessibilityLabel("Pairing QR Code")
        } else {
            Label("Unable to display the pairing code.", systemImage: "exclamationmark.triangle")
        }
    }

    private func image() -> CGImage? {
        let filter = CIFilter.qrCodeGenerator()
        filter.message = code
        filter.correctionLevel = "M"
        guard let qr = filter.outputImage else { return nil }
        let bounds = qr.extent.insetBy(dx: -4, dy: -4)
        let background = CIImage(color: .white).cropped(to: bounds)
        return Self.context.createCGImage(qr.composited(over: background), from: bounds)
    }
}
