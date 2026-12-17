import Foundation

// MARK: - The hub client (design section 2, components 1 and 7)

/// The four requests the phone sends and the signed answers it reads back. This is a
/// protocol and its request and response types only: no networking, no URLs, no
/// secrets. The app's transport implements it; tests feed canned answers straight
/// through.
public protocol MusterHubClient: Sendable {

    /// `server <verb> <target> --plan`, answered with a signed plan, a signed result
    /// (for a read), or a signed refusal.
    func sendPlanRequest(_ request: PlanRequestDocument) async throws -> SignedAnswer

    /// `server <verb> <target> --yes` with the approval, answered with a signed
    /// result or a signed refusal.
    func submitApproval(_ request: ApprovalRequestDocument) async throws -> SignedAnswer

    /// `muster trust-list current --plan`, answered with a signed acknowledgement.
    func fetchTrustAcknowledgement(_ request: CurrentTrustRequestDocument) async throws -> SignedAnswer

    /// `muster trust-list chain --yes`, answered with a signed acknowledgement or a
    /// signed chain refusal. A sender splits a chain into consecutive requests, each
    /// starting at the version the helper holds plus one.
    func sendTrustChain(_ request: ChainRequestDocument) async throws -> SignedAnswer
}

public enum HubClientError: Error, Equatable {
    /// The transport failed before an answer arrived. The phone treats the job as
    /// not known whether it ran.
    case transportUnavailable
    /// The answer was not a strict parse of a signed answer.
    case answerNotParseable
    /// The answer was the unsigned `helper_key_missing`, which every verifier treats
    /// as unauthenticated.
    case answerUnauthenticated
}

/// Reads one answer strictly and hands back the typed envelope, or
/// `answerNotParseable` when the bytes do not parse under spec section 5.
public enum HubAnswerReader {

    public static func readAnswer(_ bytes: [UInt8]) throws -> SignedAnswer {
        do {
            return try SignedAnswer.parse(bytes)
        } catch {
            throw HubClientError.answerNotParseable
        }
    }

    /// Whether the answer is the unsigned `helper_key_missing` (spec section 13):
    /// `keyId` null and `signature` null. Every verifier treats it as
    /// unauthenticated.
    public static func isUnsignedHelperKeyMissing(_ answer: SignedAnswer) -> Bool {
        guard case .refusal(let body) = answer.body else { return false }
        if case .unsignedHelperKeyMissing = body.shape {
            return true
        }
        return answer.keyId == nil && answer.signature == nil
    }
}
