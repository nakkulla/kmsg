import Foundation

enum AuthBootstrap {
    @discardableResult
    static func requireAuthenticated(traceAX: Bool, activateOnLaunch: Bool = true) throws -> KakaoTalkApp {
        let kakao = try KakaoTalkApp(activateOnLaunch: activateOnLaunch)
        let runner = AXActionRunner(traceEnabled: traceAX)
        let authenticator = KakaoTalkAuthenticator(kakao: kakao, runner: runner, activateOnRecovery: activateOnLaunch)
        _ = try authenticator.ensureAuthenticated(
            using: CredentialStore.shared,
            mode: .automaticIfNeeded
        )
        return kakao
    }
}
