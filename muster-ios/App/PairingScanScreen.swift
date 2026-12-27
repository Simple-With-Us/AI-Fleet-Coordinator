import AVFoundation
import MusterKit
import MusterPairing
import SwiftUI
import UIKit
#if canImport(VisionKit)
import Vision
import VisionKit
#endif

/// The pairing screen a Release build shows: scan the code Muster shows on the Mac, or
/// paste it, compare the owner's full fingerprint, and read why a code was refused.
struct PairingScanScreen: View {
    let store: CompanionStore
    @Environment(ReadOnlyConnection.self) private var connection
    @State private var comparison: PairingPayload?
    @State private var refusal: String?
    @State private var pasted = ""
    @State private var camera: CameraState = .idle
    @Environment(\.scenePhase) private var scenePhase
    @FocusState private var editing: Bool

    private enum CameraState {
        case idle, checking, ready, denied, unavailable
    }

    var body: some View {
        List {
            if connection.enrolled {
                Section("Device Fingerprint") {
                    Text(connection.comparison)
                        .font(.callout.monospaced())
                        .textSelection(.enabled)
                    Text("Compare every group on your Mac before approving this device.")
                }
                Section {
                    Text(connection.status)
                    Button("Check Enrollment") { Task { await connection.refresh(store) } }
                        .disabled(connection.busy)
                }
            } else if let comparison {
                Section {
                    LabeledContent("Hub", value: comparison.hubURL.absoluteString)
                    Text("Owner Key Fingerprint").font(.headline)
                    Text(comparison.comparisonFingerprint)
                        .font(.callout.monospaced())
                        .textSelection(.enabled)
                        .accessibilityIdentifier("pairing.fingerprint")
                    Text("Compare every group with the fingerprint on your Mac.  If any character differs, discard the code.")
                } header: {
                    MusterSectionHeader("Compare Fingerprints")
                }
                Section {
                    Text("The check ran on this device.  No connection was made.")
                    Button("Fingerprints Match — Request Read-Only Pairing") {
                        let name = UIDevice.current.userInterfaceIdiom == .pad ? "Muster iPad" : "Muster iPhone"
                        Task { await connection.enroll(comparison, name: name, store: store) }
                    }
                    .disabled(connection.busy)
                    if !connection.status.isEmpty { Text(connection.status) }
                    Button("Check Another Code") { reset() }
                        .accessibilityIdentifier("pairing.reset")
                }
            } else {
                if let refusal {
                    Label(refusal, systemImage: "exclamationmark.triangle")
                        .accessibilityIdentifier("pairing.refusal")
                }
                Section {
                    switch camera {
                    case .idle:
                        Button {
                            Task { await prepareCamera() }
                        } label: {
                            Label("Scan With Camera", systemImage: "qrcode.viewfinder")
                        }
                        .accessibilityIdentifier("pairing.scan")
                    case .checking:
                        ProgressView("Checking the camera")
                    case .ready:
                        PairingScannerView(onUnavailable: {
                            if camera == .ready { camera = .unavailable }
                        }) { code in
                            guard camera == .ready else { return }
                            // Delivery stops the scanner before this callback, even
                            // when an interruption makes us discard the frame.
                            guard scenePhase == .active else {
                                camera = .idle
                                return
                            }
                            read(code)
                        }
                        .frame(height: 260)
                        .clipShape(.rect(cornerRadius: MusterRadius.card, style: .continuous))
                        Button("Stop Scanning") { camera = .idle }
                    case .denied:
                        Text("Camera access is off.  Allow it in Settings or paste the code below.")
                        if let settings = URL(string: UIApplication.openSettingsURLString) {
                            Link("Open Settings", destination: settings)
                        }
                    case .unavailable:
                        if PairingScannerController.canScan {
                            Text("The camera couldn’t start.  Try again or paste the code below.")
                            Button("Try Again") {
                                camera = .idle
                                Task { await prepareCamera() }
                            }
                            .accessibilityIdentifier("pairing.retry")
                        } else {
                            Text("No camera is available.  Paste the code below.")
                                .accessibilityIdentifier("pairing.noCamera")
                        }
                    }
                } footer: {
                    Text("Check the fingerprint from your Mac without connecting or sending the code.")
                }
                Section {
                    TextField("Paste the pairing code", text: $pasted, axis: .vertical)
                        .lineLimit(3...6)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .font(.callout.monospaced())
                        .focused($editing)
                        .privacySensitive()
                        .accessibilityLabel("Pairing code")
                        .accessibilityIdentifier("pairing.input")
                    Button("Check the Code") { read(pasted) }
                        .frame(minHeight: 44)
                        .disabled(pasted.isEmpty)
                        .accessibilityIdentifier("pairing.check")
                } header: {
                    MusterSectionHeader("Paste a Code")
                }
            }
        }
        .navigationTitle(connection.enrolled ? "Pairing Status" : "Check a Pairing Code")
        .navigationBarTitleDisplayMode(.inline)
        .onChange(of: editing) { _, focused in
            if focused { camera = .idle }
        }
        .onChange(of: scenePhase) { _, phase in
            if phase != .active && camera == .ready { camera = .idle }
            if phase == .background { reset() }
            if phase == .active && camera == .denied,
               AVCaptureDevice.authorizationStatus(for: .video) == .authorized {
                camera = .idle
            }
        }
        .onDisappear { reset() }
        .onChange(of: connection.enrolled) { _, enrolled in
            if enrolled { reset() }
        }
    }

    private func read(_ text: String) {
        reset()
        do {
            let code = try PairingPayload.parse(text: text)
            comparison = code
        } catch let error as PairingPayloadError {
            refusal = Self.message(for: error)
        } catch {
            refusal = "That code could not be read.  Nothing was paired."
        }
    }

    private func reset() {
        camera = .idle
        editing = false
        pasted = ""
        comparison = nil
        refusal = nil
    }

    @MainActor private func prepareCamera() async {
        guard camera == .idle, comparison == nil else { return }
        guard PairingScannerController.canScan else {
            camera = .unavailable
            return
        }
        editing = false
        pasted = ""
        refusal = nil
        camera = .checking
        let granted = await AVCaptureDevice.requestAccess(for: .video)
        guard camera == .checking, !Task.isCancelled else { return }
        camera = granted ? .ready : .denied
    }

    private static func message(for error: PairingPayloadError) -> String {
        switch error {
        case .empty:
            return "Nothing was scanned or pasted."
        case .tooLarge:
            return "That code is too large to be a Muster pairing code.\u{00A0} Nothing was paired."
        case .wrongScheme:
            return "That is a link, not a Muster pairing code.\u{00A0} Nothing was paired."
        case .wrongVersion:
            return "That code is for another version of Muster pairing.\u{00A0} Nothing was paired."
        case .unreadable:
            return "That is not a Muster pairing code.\u{00A0} Nothing was paired."
        case .insecureHubURL:
            return "That code names a hub address that is not https.\u{00A0} Nothing was paired."
        case .badOwnerKey:
            return "That code carries an owner key Muster cannot read.\u{00A0} Nothing was paired."
        case .badOwnerFingerprint:
            return "That code's owner fingerprint is not 64 lowercase hexadecimal characters.\u{00A0} Nothing was paired."
        case .fingerprintMismatch:
            return "That code's fingerprint does not match the key it carries.\u{00A0} Nothing was paired."
        case .badPairingToken:
            return "That code's pairing token is not in the shape Muster writes.\u{00A0} Nothing was paired."
        }
    }
}

/// The camera surface.  It scans QR codes with VisionKit's data scanner where that is
/// available and falls back to an AVFoundation capture session with a metadata output.
struct PairingScannerView: UIViewControllerRepresentable {
    let onUnavailable: () -> Void
    /// Deliver only the first code from this scanner presentation.
    let onCode: (String) -> Void

    func makeUIViewController(context: Context) -> PairingScannerController {
        let controller = PairingScannerController()
        controller.onUnavailable = onUnavailable
        controller.onCode = onCode
        return controller
    }

    func updateUIViewController(_ uiViewController: PairingScannerController, context: Context) {
        uiViewController.onUnavailable = onUnavailable
        uiViewController.onCode = onCode
    }

    static func dismantleUIViewController(_ controller: PairingScannerController, coordinator: ()) {
        controller.onCode = nil
        controller.onUnavailable = nil
        controller.stop()
    }
}

final class PairingScannerController: UIViewController {

    var onUnavailable: (() -> Void)?
    var onCode: ((String) -> Void)?

    #if canImport(VisionKit)
    private var dataScanner: DataScannerViewController?
    private var dataScannerDelegate: DataScannerDelegate?
    #endif
    private let session = AVCaptureSession()
    /// Serial, so a stop queued by a read always finishes before the next start.
    private let sessionQueue = DispatchQueue(label: "muster.pairing.session", qos: .userInitiated)
    private var previewLayer: AVCaptureVideoPreviewLayer?
    private var isSessionConfigured = false
    private var isScanning = false
    /// The last code handed to the parser.  The camera reports the same code on every
    /// frame it stays in view, and each parse decodes JSON, a P-256 key and a SHA-256
    /// fingerprint, so a repeat is dropped here.  Scanning stops on the first code and
    /// both this and the data scanner's own copy are cleared whenever scanning stops or
    /// starts, so the same code can be scanned again.
    private var lastScannedText: String?

    /// True when this device can scan at all: the data scanner where the system offers
    /// it, otherwise any video capture device.
    @MainActor static var canScan: Bool {
        #if canImport(VisionKit)
        if DataScannerViewController.isSupported && DataScannerViewController.isAvailable { return true }
        #endif
        return AVCaptureDevice.default(for: .video) != nil
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        view.backgroundColor = .black
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        start()
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        stop()
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        previewLayer?.frame = view.bounds
    }

    private func start() {
        guard !isScanning else { return }
        isScanning = true
        lastScannedText = nil
        #if canImport(VisionKit)
        if DataScannerViewController.isSupported && DataScannerViewController.isAvailable {
            startDataScanner()
            return
        }
        #endif
        startCaptureSession()
    }

    fileprivate func stop() {
        isScanning = false
        lastScannedText = nil
        #if canImport(VisionKit)
        dataScanner?.stopScanning()
        dataScanner?.willMove(toParent: nil)
        dataScanner?.view.removeFromSuperview()
        dataScanner?.removeFromParent()
        dataScanner = nil
        dataScannerDelegate = nil
        #endif
        // Queued unconditionally on the serial queue, so a start that has not run yet
        // cannot outlive the stop that follows a read.
        let session = self.session
        sessionQueue.async { session.stopRunning() }
        previewLayer?.removeFromSuperlayer()
        previewLayer = nil
    }

    /// Hands one code to the view and stops the camera first, so one code in view is
    /// parsed once whether it parses or is refused.  A frame that arrives after the stop
    /// finds nothing scanning and is dropped.
    private func deliver(_ text: String) {
        guard isScanning else { return }
        stop()
        onCode?(text)
    }

    private func unavailable() {
        guard isScanning else { return }
        stop()
        onUnavailable?()
    }

    #if canImport(VisionKit)
    private func startDataScanner() {
        guard dataScanner == nil else { return }
        let scanner = DataScannerViewController(
            recognizedDataTypes: [.barcode(symbologies: [.qr])],
            qualityLevel: .balanced,
            recognizesMultipleItems: false,
            isHighFrameRateTrackingEnabled: false,
            isPinchToZoomEnabled: true,
            isGuidanceEnabled: true,
            isHighlightingEnabled: true
        )
        // A new delegate each start, so the code it already read never blocks a rescan.
        let delegate = DataScannerDelegate(onUnavailable: { [weak self, weak scanner] in
            guard let self, let scanner, self.dataScanner === scanner else { return }
            self.unavailable()
        }) { [weak self] text in
            self?.deliver(text)
        }
        scanner.delegate = delegate
        addChild(scanner)
        scanner.view.frame = view.bounds
        scanner.view.autoresizingMask = [.flexibleWidth, .flexibleHeight]
        view.addSubview(scanner.view)
        scanner.didMove(toParent: self)
        dataScanner = scanner
        dataScannerDelegate = delegate
        do {
            try scanner.startScanning()
        } catch {
            unavailable()
        }
    }
    #endif

    private func startCaptureSession() {
        if isSessionConfigured {
            attachPreview()
            let session = self.session
            sessionQueue.async { session.startRunning() }
            return
        }
        guard let device = AVCaptureDevice.default(for: .video),
              let input = try? AVCaptureDeviceInput(device: device),
              session.canAddInput(input) else {
            unavailable()
            return
        }
        session.beginConfiguration()
        session.addInput(input)
        let output = AVCaptureMetadataOutput()
        guard session.canAddOutput(output) else {
            session.removeInput(input)
            session.commitConfiguration()
            unavailable()
            return
        }
        session.addOutput(output)
        guard output.availableMetadataObjectTypes.contains(.qr) else {
            session.removeOutput(output)
            session.removeInput(input)
            session.commitConfiguration()
            unavailable()
            return
        }
        output.setMetadataObjectsDelegate(self, queue: .main)
        output.metadataObjectTypes = [.qr]
        session.commitConfiguration()
        isSessionConfigured = true

        attachPreview()

        let session = self.session
        sessionQueue.async { session.startRunning() }
    }

    /// Puts the camera preview back on screen after the view disappears and returns.
    private func attachPreview() {
        guard previewLayer == nil else { return }
        let preview = AVCaptureVideoPreviewLayer(session: session)
        preview.videoGravity = .resizeAspectFill
        preview.frame = view.bounds
        view.layer.addSublayer(preview)
        previewLayer = preview
    }
}

extension PairingScannerController: AVCaptureMetadataOutputObjectsDelegate {
    func metadataOutput(
        _ output: AVCaptureMetadataOutput,
        didOutput metadataObjects: [AVMetadataObject],
        from connection: AVCaptureConnection
    ) {
        for object in metadataObjects {
            guard let code = object as? AVMetadataMachineReadableCodeObject,
                  let text = code.stringValue, !text.isEmpty, text != lastScannedText else { continue }
            lastScannedText = text
            deliver(text)
            return
        }
    }
}

#if canImport(VisionKit)
@MainActor
private final class DataScannerDelegate: NSObject, DataScannerViewControllerDelegate {

    private let onUnavailable: () -> Void
    private let onText: (String) -> Void
    /// The last code handed to the parser; a repeat of the same code is dropped so one
    /// code in view is parsed once.  The controller makes a new delegate on every start,
    /// so this never blocks a rescan of the same code.
    private var lastText: String?

    init(onUnavailable: @escaping () -> Void, onText: @escaping (String) -> Void) {
        self.onUnavailable = onUnavailable
        self.onText = onText
    }

    func dataScanner(
        _ dataScanner: DataScannerViewController,
        didAdd addedItems: [RecognizedItem],
        allItems: [RecognizedItem]
    ) {
        for item in addedItems {
            guard case .barcode(let barcode) = item,
                  let text = barcode.payloadStringValue, !text.isEmpty, text != lastText else { continue }
            lastText = text
            onText(text)
            return
        }
    }

    func dataScanner(
        _ dataScanner: DataScannerViewController,
        didUpdate updatedItems: [RecognizedItem],
        allItems: [RecognizedItem]
    ) {}

    func dataScanner(
        _ dataScanner: DataScannerViewController,
        didRemove removedItems: [RecognizedItem],
        allItems: [RecognizedItem]
    ) {}

    func dataScanner(
        _ dataScanner: DataScannerViewController,
        becameUnavailableWithError error: DataScannerViewController.ScanningUnavailable
    ) {
        onUnavailable()
    }
}
#endif
