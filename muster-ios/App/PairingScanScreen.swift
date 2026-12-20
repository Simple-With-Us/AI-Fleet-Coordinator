import AVFoundation
import Combine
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
/// It contacts nothing, makes no key and keeps no code; the live bridge is off by
/// default, so a valid code stops at the comparison.
struct PairingScanScreen: View {
    @State private var payload: PairingPayload?
    @State private var refusal: String?
    @State private var pasted = ""
    @State private var camera: CameraState = .checking
    /// True while one permission check is in flight, so the first appearance and a
    /// return from Settings cannot ask the system twice.
    @State private var isCheckingCamera = false
    /// Bumped by "Scan Another Code" to ask the camera for a new scan.
    @State private var scanRequest = 0

    private enum CameraState {
        case checking, ready, denied, unavailable
    }

    var body: some View {
        List {
            Section {
                switch camera {
                case .checking:
                    Text("Checking the camera.")
                case .ready:
                    PairingScannerView(scanRequest: scanRequest) { text in read(text) }
                        .frame(height: 260)
                        .clipShape(.rect(cornerRadius: MusterRadius.card, style: .continuous))
                        .listRowInsets(EdgeInsets())
                    Text("Point the camera at the pairing code Muster shows on the Mac.")
                case .denied:
                    Text("Camera access is off for Muster.\u{00A0} Turn it on in Settings, or paste the code below.")
                case .unavailable:
                    Text("This device has no camera Muster can use.\u{00A0} Paste the code below.")
                }
            } header: {
                MusterSectionHeader("Scan The Pairing Code")
            }

            Section {
                TextField("Paste the pairing code", text: $pasted, axis: .vertical)
                    .lineLimit(3...6)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .font(.callout.monospaced())
                    .accessibilityLabel("Pairing code")
                Button("Check The Code") { read(pasted) }
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("pairing.check")
            } header: {
                MusterSectionHeader("Or Paste The Code")
            }

            if let refusal {
                Section {
                    Label(refusal, systemImage: "exclamationmark.triangle")
                        .foregroundStyle(MusterColor.metadata)
                    Button("Scan Another Code") { scanAnother() }
                        .frame(minHeight: 44)
                } header: {
                    MusterSectionHeader("Nothing Was Paired")
                }
            }

            if let payload {
                comparison(payload)
                Section {
                    Text("Live pairing needs the bridge, which is off by default.\u{00A0} This build sent nothing, made no key and kept no part of this code.")
                    Text("This device's own id and keys are made when the bridge is on.\u{00A0} Scanning made none.")
                    Button("Scan Another Code") { scanAnother() }
                        .frame(minHeight: 44)
                } header: {
                    MusterSectionHeader("Nothing Was Paired Yet")
                }
            }
        }
        .navigationTitle("Pairing")
        .navigationBarTitleDisplayMode(.inline)
        .task { await prepareCamera() }
        .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
            Task { await prepareCamera() }
        }
    }

    @ViewBuilder private func comparison(_ payload: PairingPayload) -> some View {
        Section {
            LabeledContent("Hub", value: payload.hubURL.absoluteString)
            VStack(alignment: .leading, spacing: MusterSpacing.xSmall) {
                Text("Owner Key Fingerprint").font(.headline)
                Text(payload.comparisonFingerprint)
                    .font(.caption.monospaced())
                    .textSelection(.enabled)
            }
            .padding(.vertical, MusterSpacing.xSmall)
            Text("Compare every group with the fingerprint Muster shows on the Mac.\u{00A0} Do not pair if any character differs.")
        } header: {
            MusterSectionHeader("Compare These Fingerprints")
        }
    }

    /// Reads one scanned or pasted line.  A refusal replaces what is shown and pairs
    /// nothing; an accepted code stops at the comparison, because the bridge is off.
    private func read(_ text: String) {
        do {
            payload = try PairingPayload.parse(text: text)
            refusal = nil
        } catch let error as PairingPayloadError {
            payload = nil
            refusal = Self.message(for: error)
        } catch {
            payload = nil
            refusal = "That code could not be read.\u{00A0} Nothing was paired."
        }
    }

    /// Clears what the last code left on screen and asks the camera to scan again.  The
    /// scanner stops itself as soon as it reads a code, so the same code can be scanned
    /// once more only after this restarts it.
    private func scanAnother() {
        payload = nil
        refusal = nil
        pasted = ""
        scanRequest += 1
    }

    @MainActor private func prepareCamera() async {
        guard !isCheckingCamera else { return }
        isCheckingCamera = true
        defer { isCheckingCamera = false }
        let available = PairingScannerController.canScan
        switch AVCaptureDevice.authorizationStatus(for: .video) {
        case .authorized:
            camera = available ? .ready : .unavailable
        case .notDetermined:
            let granted = await withCheckedContinuation { continuation in
                AVCaptureDevice.requestAccess(for: .video) { allowed in
                    continuation.resume(returning: allowed)
                }
            }
            camera = granted ? (available ? .ready : .unavailable) : .denied
        case .denied, .restricted:
            camera = .denied
        @unknown default:
            camera = .unavailable
        }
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
    /// The view bumps this to ask for another scan once the controller stopped itself.
    let scanRequest: Int
    let onCode: (String) -> Void

    func makeUIViewController(context: Context) -> PairingScannerController {
        let controller = PairingScannerController()
        controller.onCode = onCode
        controller.scanRequest = scanRequest
        return controller
    }

    func updateUIViewController(_ uiViewController: PairingScannerController, context: Context) {
        uiViewController.onCode = onCode
        uiViewController.scanAgain(ifRequested: scanRequest)
    }
}

final class PairingScannerController: UIViewController {

    var onCode: ((String) -> Void)?
    /// The scan request this controller last answered.  A new one starts the camera again.
    var scanRequest = 0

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

    /// Starts the camera again when the view asks for another scan.  The controller
    /// stops itself as soon as it reads a code, so every restart comes from here.
    func scanAgain(ifRequested request: Int) {
        guard request != scanRequest else { return }
        scanRequest = request
        start()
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

    private func stop() {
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
        let delegate = DataScannerDelegate { [weak self] text in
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
        try? scanner.startScanning()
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
              session.canAddInput(input) else { return }
        session.beginConfiguration()
        session.addInput(input)
        let output = AVCaptureMetadataOutput()
        guard session.canAddOutput(output) else {
            session.commitConfiguration()
            return
        }
        session.addOutput(output)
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

    private let onText: (String) -> Void
    /// The last code handed to the parser; a repeat of the same code is dropped so one
    /// code in view is parsed once.  The controller makes a new delegate on every start,
    /// so this never blocks a rescan of the same code.
    private var lastText: String?

    init(onText: @escaping (String) -> Void) {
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
    ) {}
}
#endif
