import Foundation
#if canImport(CryptoKit)
import CryptoKit
#else
import Crypto
#endif

// MARK: - Sealed executor request & answer envelopes (scripts/muster_agent/muster_exec.py)

public enum ExecEnvelopeLimits {
    /// Maximum raw JSON envelope bytes accepted before parsing.
    public static let maxEnvelopeBytes = 1_048_576
    /// Maximum canonical plaintext bytes sealed inside `muster-exec-request/1`.
    public static let maxRequestPlaintextBytes = 131_072
    /// Maximum raw signed-answer bytes sealed inside `muster-exec-answer/1`.
    public static let maxAnswerPlaintextBytes = 1_048_576
    /// Maximum byte length of the helper command string inside a request.
    public static let maxCommandBytes = 512
}

public enum ExecEnvelopeError: Error, Equatable, Sendable {
    case envelopeTooLarge
    case plaintextTooLarge
    case badDeviceId
    case badCommand
    case badStdinDocument
    case badFormat
    case badContract
    case deviceIdMismatch
    case badCiphertext
    case sealingFailed
    case decryptionFailed
}

/// Decrypted contents of a `muster-exec-request/1` envelope.
public struct OpenedExecRequest: Equatable, Sendable {
    public let deviceId: String
    public let command: String
    public let stdinDocument: CanonicalValue

    public init(deviceId: String, command: String, stdinDocument: CanonicalValue) {
        self.deviceId = deviceId
        self.command = command
        self.stdinDocument = stdinDocument
    }
}

/// Wire-compatible Swift implementation of `scripts/muster_agent/muster_exec.py`'s
/// `muster-exec-request/1` HPKE envelope.
public enum ExecRequestEnvelope {

    public static let contract = "muster-exec-request/1"
    public static let hpkeInfo = Array("muster-exec-request/1".utf8)

    public static func aad(deviceId: String) -> [UInt8] {
        Array("\(contract)\n\(deviceId)".utf8)
    }

    /// Seals `(command, stdinDocument)` to the server executor's P-256 agreement key.
    public static func seal(
        deviceId: String,
        executorAgreementPublicKey: P256PublicKeySPKI,
        command: String,
        stdinDocument: CanonicalValue,
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil
    ) throws -> [UInt8] {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw ExecEnvelopeError.badDeviceId
        }
        guard isValidCommand(command) else {
            throw ExecEnvelopeError.badCommand
        }
        guard case .object = stdinDocument else {
            throw ExecEnvelopeError.badStdinDocument
        }
        let payload = CanonicalValue.object([
            .init(key: "command", value: .string(command)),
            .init(key: "stdin", value: stdinDocument),
        ])
        let plaintext: [UInt8]
        do {
            plaintext = try payload.canonicalBytes()
        } catch {
            throw ExecEnvelopeError.badStdinDocument
        }
        guard plaintext.count <= ExecEnvelopeLimits.maxRequestPlaintextBytes else {
            throw ExecEnvelopeError.plaintextTooLarge
        }
        let sealed: HPKECiphertext
        do {
            sealed = try HPKE.seal(
                plaintext: plaintext,
                aad: aad(deviceId: deviceId),
                info: hpkeInfo,
                recipientPublicKeyX963: executorAgreementPublicKey.x963Bytes,
                ephemeralPrivateKey: ephemeralPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw ExecEnvelopeError.sealingFailed
        }
        let envelope = CanonicalValue.object([
            .init(key: "contract", value: .string(contract)),
            .init(key: "ct", value: .string(Base64URL.encode(sealed.ciphertext))),
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "enc", value: .string(Base64URL.encode(sealed.encapsulatedKey))),
        ])
        let encoded: [UInt8]
        do {
            encoded = try envelope.canonicalBytes()
        } catch {
            throw ExecEnvelopeError.sealingFailed
        }
        guard encoded.count <= ExecEnvelopeLimits.maxEnvelopeBytes else {
            throw ExecEnvelopeError.envelopeTooLarge
        }
        return encoded
    }

    /// Opens and validates a `muster-exec-request/1` envelope for `expectedDeviceId`.
    public static func open(
        _ bytes: [UInt8],
        expectedDeviceId: String,
        executorAgreementPrivateKey: P256Agreement
    ) throws -> OpenedExecRequest {
        guard (try? TrustListDevice.validateDeviceId(expectedDeviceId)) != nil else {
            throw ExecEnvelopeError.badDeviceId
        }
        guard bytes.count <= ExecEnvelopeLimits.maxEnvelopeBytes else {
            throw ExecEnvelopeError.envelopeTooLarge
        }
        let root: CanonicalValue
        do {
            root = try CanonicalParser.parse(bytes)
        } catch {
            throw ExecEnvelopeError.badFormat
        }
        let members: [CanonicalMember]
        do {
            members = try root.objectWithExactKeys(["contract", "ct", "deviceId", "enc"])
        } catch {
            throw ExecEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(),
              wireContract == contract else {
            throw ExecEnvelopeError.badContract
        }
        guard let wireDeviceId = try? map["deviceId"]!.requireString(),
              wireDeviceId == expectedDeviceId else {
            throw ExecEnvelopeError.deviceIdMismatch
        }
        guard let encText = try? map["enc"]!.requireString(),
              let ctText = try? map["ct"]!.requireString(),
              let enc = try? Base64URL.decode(encText),
              let ct = try? Base64URL.decode(ctText),
              enc.count == HPKEConstants.encapsulatedKeyLength,
              enc[0] == 0x04,
              ct.count >= 16 else {
            throw ExecEnvelopeError.badCiphertext
        }
        let plaintext: [UInt8]
        do {
            plaintext = try HPKE.open(
                HPKECiphertext(encapsulatedKey: enc, ciphertext: ct),
                aad: aad(deviceId: expectedDeviceId),
                info: hpkeInfo,
                recipientPrivateKey: executorAgreementPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw ExecEnvelopeError.decryptionFailed
        }
        guard plaintext.count <= ExecEnvelopeLimits.maxRequestPlaintextBytes else {
            throw ExecEnvelopeError.plaintextTooLarge
        }
        let inner: CanonicalValue
        do {
            inner = try CanonicalParser.parse(plaintext)
        } catch {
            throw ExecEnvelopeError.badFormat
        }
        let innerMembers: [CanonicalMember]
        do {
            innerMembers = try inner.objectWithExactKeys(["command", "stdin"])
        } catch {
            throw ExecEnvelopeError.badFormat
        }
        let innerMap = Dictionary(uniqueKeysWithValues: innerMembers.map { ($0.key, $0.value) })
        guard let command = try? innerMap["command"]!.requireString(),
              isValidCommand(command) else {
            throw ExecEnvelopeError.badCommand
        }
        let stdinDoc = innerMap["stdin"]!
        guard case .object = stdinDoc else {
            throw ExecEnvelopeError.badStdinDocument
        }
        return OpenedExecRequest(deviceId: expectedDeviceId, command: command, stdinDocument: stdinDoc)
    }

    static func isValidCommand(_ command: String) -> Bool {
        let bytes = Array(command.utf8)
        guard !bytes.isEmpty, bytes.count <= ExecEnvelopeLimits.maxCommandBytes else {
            return false
        }
        guard !command.trimmingCharacters(in: .whitespaces).isEmpty else {
            return false
        }
        return bytes.allSatisfy { $0 >= 0x20 && $0 <= 0x7E }
    }
}

/// Wire-compatible Swift implementation of `scripts/muster_agent/muster_exec.py`'s
/// `muster-exec-answer/1` HPKE envelope.
public enum ExecAnswerEnvelope {

    public static let contract = "muster-exec-answer/1"
    public static let hpkeInfo = Array("muster-exec-answer/1".utf8)

    public static func aad(deviceId: String) -> [UInt8] {
        Array("\(contract)\n\(deviceId)".utf8)
    }

    /// Seals raw helper-signed answer bytes to the requesting device's reading key.
    public static func seal(
        deviceId: String,
        deviceReadingPublicKey: P256PublicKeySPKI,
        answerBytes: [UInt8],
        ephemeralPrivateKey: P256.KeyAgreement.PrivateKey? = nil
    ) throws -> [UInt8] {
        guard (try? TrustListDevice.validateDeviceId(deviceId)) != nil else {
            throw ExecEnvelopeError.badDeviceId
        }
        guard !answerBytes.isEmpty, answerBytes.count <= ExecEnvelopeLimits.maxAnswerPlaintextBytes else {
            throw ExecEnvelopeError.plaintextTooLarge
        }
        let sealed: HPKECiphertext
        do {
            sealed = try HPKE.seal(
                plaintext: answerBytes,
                aad: aad(deviceId: deviceId),
                info: hpkeInfo,
                recipientPublicKeyX963: deviceReadingPublicKey.x963Bytes,
                ephemeralPrivateKey: ephemeralPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw ExecEnvelopeError.sealingFailed
        }
        let envelope = CanonicalValue.object([
            .init(key: "contract", value: .string(contract)),
            .init(key: "ct", value: .string(Base64URL.encode(sealed.ciphertext))),
            .init(key: "deviceId", value: .string(deviceId)),
            .init(key: "enc", value: .string(Base64URL.encode(sealed.encapsulatedKey))),
        ])
        let encoded: [UInt8]
        do {
            encoded = try envelope.canonicalBytes()
        } catch {
            throw ExecEnvelopeError.sealingFailed
        }
        guard encoded.count <= ExecEnvelopeLimits.maxEnvelopeBytes else {
            throw ExecEnvelopeError.envelopeTooLarge
        }
        return encoded
    }

    /// Opens a `muster-exec-answer/1` envelope with the device's reading private key.
    public static func open(
        _ bytes: [UInt8],
        expectedDeviceId: String,
        deviceReadingPrivateKey: P256Agreement
    ) throws -> [UInt8] {
        guard (try? TrustListDevice.validateDeviceId(expectedDeviceId)) != nil else {
            throw ExecEnvelopeError.badDeviceId
        }
        guard bytes.count <= ExecEnvelopeLimits.maxEnvelopeBytes else {
            throw ExecEnvelopeError.envelopeTooLarge
        }
        let root: CanonicalValue
        do {
            root = try CanonicalParser.parse(bytes)
        } catch {
            throw ExecEnvelopeError.badFormat
        }
        let members: [CanonicalMember]
        do {
            members = try root.objectWithExactKeys(["contract", "ct", "deviceId", "enc"])
        } catch {
            throw ExecEnvelopeError.badFormat
        }
        let map = Dictionary(uniqueKeysWithValues: members.map { ($0.key, $0.value) })
        guard let wireContract = try? map["contract"]!.requireString(),
              wireContract == contract else {
            throw ExecEnvelopeError.badContract
        }
        guard let wireDeviceId = try? map["deviceId"]!.requireString(),
              wireDeviceId == expectedDeviceId else {
            throw ExecEnvelopeError.deviceIdMismatch
        }
        guard let encText = try? map["enc"]!.requireString(),
              let ctText = try? map["ct"]!.requireString(),
              let enc = try? Base64URL.decode(encText),
              let ct = try? Base64URL.decode(ctText),
              enc.count == HPKEConstants.encapsulatedKeyLength,
              enc[0] == 0x04,
              ct.count >= 16 else {
            throw ExecEnvelopeError.badCiphertext
        }
        let plaintext: [UInt8]
        do {
            plaintext = try HPKE.open(
                HPKECiphertext(encapsulatedKey: enc, ciphertext: ct),
                aad: aad(deviceId: expectedDeviceId),
                info: hpkeInfo,
                recipientPrivateKey: deviceReadingPrivateKey,
                aead: HPKE.musterSuite
            )
        } catch {
            throw ExecEnvelopeError.decryptionFailed
        }
        guard !plaintext.isEmpty, plaintext.count <= ExecEnvelopeLimits.maxAnswerPlaintextBytes else {
            throw ExecEnvelopeError.plaintextTooLarge
        }
        return plaintext
    }
}

// MARK: - Recoverable action bridge implementing MusterHubClient over HubWireClient

/// Durable record of a recoverable Hub submission so a caller can resume polling if the
/// app is interrupted after sending the request.
public struct PendingRecoverableRequest: Codable, Equatable, Sendable {
    public let deviceId: String
    public let executorId: String
    public let requestId: String
    public let resultToken: String
    public let jobClass: String
    public let sealedBlob: Data

    public init(
        deviceId: String,
        executorId: String,
        requestId: String,
        resultToken: String,
        jobClass: String,
        sealedBlob: Data
    ) {
        self.deviceId = deviceId
        self.executorId = executorId
        self.requestId = requestId
        self.resultToken = resultToken
        self.jobClass = jobClass
        self.sealedBlob = sealedBlob
    }
}

/// Bridges `MusterHubClient` requests over `HubWireClient` using opt-in recoverable jobs,
/// `muster-exec-request/1`, and `muster-exec-answer/1`.
///
/// No network calls occur unless the host explicitly invokes a method with an active
/// `HubHTTPTransport`.
public struct HubActionBridge: MusterHubClient, Sendable {

    public static let defaultMaxPollAttempts = 30
    public static let maxAllowedPollAttempts = 120
    public static let defaultPollIntervalNanoseconds: UInt64 = 500_000_000

    public let wireClient: HubWireClient
    public let deviceId: String
    public let executorId: String
    public let executorAgreementPublicKey: P256PublicKeySPKI
    private let readingPrivateKeyProvider: @Sendable () throws -> P256.KeyAgreement.PrivateKey
    private let planCommandResolver: @Sendable (PlanRequestDocument) -> String?
    private let onPendingSubmission: (@Sendable (PendingRecoverableRequest) throws -> Void)?
    private let randomBytesGenerator: @Sendable (Int) -> [UInt8]
    private let sleep: @Sendable (UInt64) async throws -> Void
    public let maxPollAttempts: Int
    public let pollIntervalNanoseconds: UInt64

    public init(
        wireClient: HubWireClient,
        deviceId: String,
        executorId: String,
        executorAgreementPublicKey: P256PublicKeySPKI,
        readingPrivateKeyProvider: @escaping @Sendable () throws -> P256.KeyAgreement.PrivateKey,
        planCommandResolver: @escaping @Sendable (PlanRequestDocument) -> String? = { _ in nil },
        onPendingSubmission: (@Sendable (PendingRecoverableRequest) throws -> Void)? = nil,
        maxPollAttempts: Int = defaultMaxPollAttempts,
        pollIntervalNanoseconds: UInt64 = defaultPollIntervalNanoseconds,
        randomBytesGenerator: @escaping @Sendable (Int) -> [UInt8] = { HubActionBridge.systemRandomBytes($0) },
        sleep: @escaping @Sendable (UInt64) async throws -> Void = { try await Task.sleep(nanoseconds: $0) }
    ) throws {
        try TrustListDevice.validateDeviceId(deviceId)
        let executorBytes = Array(executorId.utf8)
        guard !executorBytes.isEmpty,
              executorBytes.count <= 128,
              executorBytes.allSatisfy({ $0 > 0x20 && $0 < 0x7F }) else {
            throw HubWireError.badExecutorId
        }
        self.wireClient = wireClient
        self.deviceId = deviceId
        self.executorId = executorId
        self.executorAgreementPublicKey = executorAgreementPublicKey
        self.readingPrivateKeyProvider = readingPrivateKeyProvider
        self.planCommandResolver = planCommandResolver
        self.onPendingSubmission = onPendingSubmission
        self.maxPollAttempts = min(max(1, maxPollAttempts), Self.maxAllowedPollAttempts)
        self.pollIntervalNanoseconds = pollIntervalNanoseconds
        self.randomBytesGenerator = randomBytesGenerator
        self.sleep = sleep
    }

    public static func systemRandomBytes(_ count: Int) -> [UInt8] {
        var generator = SystemRandomNumberGenerator()
        var out = [UInt8]()
        out.reserveCapacity(max(0, count))
        for _ in 0..<max(0, count) {
            out.append(UInt8.random(in: 0...255, using: &generator))
        }
        return out
    }

    /// Explicit `server <verb> <target> --plan` helper so callers need not rely on a
    /// resolver closure when invoking a specific action plan.
    public func sendPlanRequest(
        action: String,
        target: String,
        request: PlanRequestDocument
    ) async throws -> SignedAnswer {
        guard ApprovalField.isValidFieldWord(action),
              ApprovalField.isValidFieldWord(target),
              request.job.deviceId == deviceId else {
            throw HubClientError.transportUnavailable
        }
        let command = "server \(action) \(target) --plan"
        return try await executeRecoverable(
            command: command,
            stdinDocument: request.toCanonicalValue(),
            jobClass: .readJob
        )
    }

    // MARK: - MusterHubClient

    public func sendPlanRequest(_ request: PlanRequestDocument) async throws -> SignedAnswer {
        guard request.job.deviceId == deviceId,
              let command = planCommandResolver(request),
              ExecRequestEnvelope.isValidCommand(command) else {
            throw HubClientError.transportUnavailable
        }
        return try await executeRecoverable(
            command: command,
            stdinDocument: request.toCanonicalValue(),
            jobClass: .readJob
        )
    }

    public func submitApproval(_ request: ApprovalRequestDocument) async throws -> SignedAnswer {
        guard request.approval.deviceId == deviceId,
              !request.approval.signature.isEmpty,
              ApprovalField.isValidFieldWord(request.approval.action),
              ApprovalField.isValidFieldWord(request.approval.target) else {
            throw HubClientError.transportUnavailable
        }
        // Validate encoding fits the section 5 approval limit before sealing.
        guard let encoded = try? request.encodedBytes(),
              encoded.count <= MusterRequestLimits.approvalAndPlanBytes else {
            throw HubClientError.transportUnavailable
        }
        let command = "server \(request.approval.action) \(request.approval.target) --yes"
        return try await executeRecoverable(
            command: command,
            stdinDocument: request.toCanonicalValue(),
            jobClass: .changeJob
        )
    }

    public func fetchTrustAcknowledgement(_ request: CurrentTrustRequestDocument) async throws -> SignedAnswer {
        try await executeRecoverable(
            command: "muster trust-list current --plan",
            stdinDocument: request.toCanonicalValue(),
            jobClass: .readJob
        )
    }

    public func sendTrustChain(_ request: ChainRequestDocument) async throws -> SignedAnswer {
        // Validate section 5 64 KiB chain ceiling before sealing.
        guard (try? request.encodedBytes()) != nil else {
            throw HubClientError.transportUnavailable
        }
        return try await executeRecoverable(
            command: "muster trust-list chain --yes",
            stdinDocument: request.toCanonicalValue(),
            jobClass: .changeJob
        )
    }

    /// Resumes polling a previously persisted `PendingRecoverableRequest` after an app
    /// restart or transient disconnect.
    public func recoverPendingResult(_ pending: PendingRecoverableRequest) async throws -> SignedAnswer {
        guard pending.deviceId == deviceId else {
            throw HubClientError.transportUnavailable
        }
        return try await pollForSignedAnswer(
            requestId: pending.requestId,
            resultToken: pending.resultToken
        )
    }

    // MARK: - Internal pipeline

    private func executeRecoverable(
        command: String,
        stdinDocument: CanonicalValue,
        jobClass: HubRecoverableJobClass
    ) async throws -> SignedAnswer {
        let sealedBytes: [UInt8]
        do {
            sealedBytes = try ExecRequestEnvelope.seal(
                deviceId: deviceId,
                executorAgreementPublicKey: executorAgreementPublicKey,
                command: command,
                stdinDocument: stdinDocument
            )
        } catch {
            throw HubClientError.transportUnavailable
        }

        let requestIdBytes = randomBytesGenerator(16)
        let resultTokenBytes = randomBytesGenerator(32)
        guard requestIdBytes.count == 16, resultTokenBytes.count == 32 else {
            throw HubClientError.transportUnavailable
        }
        let requestId = Hex.encode(requestIdBytes)
        let resultToken = Hex.encode(resultTokenBytes)
        let sealedData = Data(sealedBytes)

        let pending = PendingRecoverableRequest(
            deviceId: deviceId,
            executorId: executorId,
            requestId: requestId,
            resultToken: resultToken,
            jobClass: jobClass.rawValue,
            sealedBlob: sealedData
        )
        if let onPendingSubmission {
            do {
                try onPendingSubmission(pending)
            } catch {
                throw HubClientError.transportUnavailable
            }
        }

        do {
            _ = try await wireClient.submitRecoverableJob(
                deviceId: deviceId,
                requestId: requestId,
                executorId: executorId,
                jobClass: jobClass,
                sealedBlob: sealedData,
                resultToken: resultToken
            )
        } catch {
            throw HubClientError.transportUnavailable
        }

        return try await pollForSignedAnswer(requestId: requestId, resultToken: resultToken)
    }

    private func pollForSignedAnswer(
        requestId: String,
        resultToken: String
    ) async throws -> SignedAnswer {
        for attempt in 0..<maxPollAttempts {
            let result: HubRecoverableResult
            do {
                result = try await wireClient.fetchRecoverableResult(
                    requestId: requestId,
                    deviceId: deviceId,
                    resultToken: resultToken
                )
            } catch {
                throw HubClientError.transportUnavailable
            }
            guard result.deviceId == deviceId, result.requestId == requestId else {
                throw HubClientError.answerNotParseable
            }
            switch result.delivery {
            case .pending:
                if attempt + 1 < maxPollAttempts, pollIntervalNanoseconds > 0 {
                    do {
                        try await sleep(pollIntervalNanoseconds)
                    } catch {
                        throw HubClientError.transportUnavailable
                    }
                }
            case .cancelled, .expired:
                throw HubClientError.transportUnavailable
            case .available(_, let resultBlob):
                return try openAndParseAnswer(Array(resultBlob))
            }
        }
        throw HubClientError.transportUnavailable
    }

    private func openAndParseAnswer(_ sealedAnswerBytes: [UInt8]) throws -> SignedAnswer {
        let readingKey: P256Agreement
        do {
            readingKey = try readingPrivateKeyProvider()
        } catch {
            throw HubClientError.transportUnavailable
        }
        let answerBytes: [UInt8]
        do {
            answerBytes = try ExecAnswerEnvelope.open(
                sealedAnswerBytes,
                expectedDeviceId: deviceId,
                deviceReadingPrivateKey: readingKey
            )
        } catch {
            throw HubClientError.answerNotParseable
        }
        let answer = try HubAnswerReader.readAnswer(answerBytes)
        if HubAnswerReader.isUnsignedHelperKeyMissing(answer) {
            throw HubClientError.answerUnauthenticated
        }
        return answer
    }
}
