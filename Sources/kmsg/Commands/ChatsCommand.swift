import ArgumentParser
import Foundation

struct ChatsCommand: ParsableCommand {
    enum Layout: String, CaseIterable, ExpressibleByArgument {
        case preserve
        case offscreen
    }

    private struct ChatsJSONResponse: Encodable {
        let count: Int
        let chats: [ChatListEntry]
    }

    static let configuration = CommandConfiguration(
        commandName: "chats",
        abstract: "List chat rooms"
    )

    @Flag(name: .shortAndLong, help: "Show detailed information")
    var verbose: Bool = false

    @Option(name: .shortAndLong, help: "Maximum number of chats to show")
    var limit: Int = 20

    @Flag(name: .long, help: "Show AX traversal and retry details")
    var traceAX: Bool = false

    @Flag(name: .long, help: "Output in JSON format")
    var json: Bool = false

    @Flag(name: [.short, .long], help: "Keep auto-opened chat window after chats")
    var keepWindow: Bool = false

    @Option(name: .long, help: "Chat list window layout: preserve or offscreen")
    var layout: Layout = .preserve

    func run() throws {
        guard AccessibilityPermission.ensureGranted() else {
            AccessibilityPermission.printInstructions()
            throw ExitCode.failure
        }

        let runner = AXActionRunner(traceEnabled: traceAX)
        let offscreen = layout == .offscreen
        let frontmostKeeper = KakaoTalkApp.FrontmostAppKeeper(enabled: offscreen)
        let kakao = try AuthBootstrap.requireAuthenticated(traceAX: traceAX, activateOnLaunch: !offscreen)
        defer {
            if frontmostKeeper.handFrontBack(from: kakao) {
                runner.log("offscreen: front handed back to the previous app")
            }
        }
        let chatWindowResolver = ChatWindowResolver(kakao: kakao, runner: runner, layoutMode: offscreen ? .offscreen : .preserve)
        let windowsBefore = kakao.windows

        // Prefer the chat list window ("카카오톡") over any conversation window
        let mainWindow: UIElement
        let autoOpenedWindow: Bool
        if let chatListWindow = kakao.chatListWindow {
            mainWindow = chatListWindow
            autoOpenedWindow = false
            runner.log("chats: using chatListWindow title='\(chatListWindow.title ?? "")'")
        } else if let fallback = kakao.ensureMainWindow(timeout: 5.0, activateOnRecovery: !offscreen, trace: { message in
            runner.log(message)
        }) {
            mainWindow = fallback
            autoOpenedWindow = !windowsBefore.contains(where: { existing in
                CFEqual(existing.axElement, fallback.axElement)
            })
            runner.log("chats: fallback to ensureMainWindow")
        } else {
            print("Could not find a usable KakaoTalk window.")
            throw ExitCode.failure
        }

        if offscreen && autoOpenedWindow && !keepWindow {
            chatWindowResolver.closeWindowOnStopSignal(mainWindow)
        }
        let originalPosition = chatWindowResolver.moveWindowOffscreen(mainWindow, restoreExactPosition: true)
        defer {
            if let originalPosition {
                chatWindowResolver.restoreWindowPosition(mainWindow, to: originalPosition)
            }
            if autoOpenedWindow && keepWindow {
                runner.log("chats: keep-window enabled; auto-opened window will be kept")
            } else if autoOpenedWindow {
                if chatWindowResolver.closeWindow(mainWindow) {
                    runner.log("chats: auto-opened window closed")
                } else {
                    runner.log("chats: failed to close auto-opened window")
                }
            }
        }

        runner.log("chats: usable window ready")
        let scanner = ChatListScanner()
        let snapshots = scanner.scan(in: mainWindow, limit: limit, trace: { message in
            runner.log(message)
        })

        if snapshots.isEmpty {
            if json {
                try printChatsAsJSON([])
                return
            }
            print("No chat list found.")
            print("\nTip: Make sure you're on the 'Chats' (채팅) tab in KakaoTalk.")
            print("Use 'kmsg inspect' to explore the UI structure.")
            runner.log("chats: no chat items found after traversal")
            return
        }

        let registry = ChatIdentityRegistryStore.shared
        let assignedIDs = registry.assignChatIDs(for: snapshots.map(\.discovery))
        let chats = zip(snapshots, assignedIDs).map { snapshot, chatID in
            ChatListEntry(
                title: snapshot.discovery.title,
                chatID: chatID.isEmpty ? nil : chatID,
                lastMessage: snapshot.discovery.lastMessage,
                unreadCount: snapshot.discovery.unreadCount,
                unreadCountCapped: snapshot.discovery.unreadCountCapped
            )
        }
        if json {
            try printChatsAsJSON(chats)
            return
        }

        print("Searching for chat list in KakaoTalk...\n")
        print("Found \(chats.count) chat(s):\n")

        for (index, chat) in chats.enumerated() {
            if let unread = chat.unreadCount {
                print("[\(index + 1)] \(chat.title) (\(unread)\(chat.unreadCountCapped ? "+" : ""))")
            } else {
                print("[\(index + 1)] \(chat.title)")
            }
            print("    chat_id: \(chat.chatID ?? "unavailable")")
            if verbose, let msg = chat.lastMessage {
                print("    └─ \(msg)")
            }
        }
    }

    private func printChatsAsJSON(_ chats: [ChatListEntry]) throws {
        let response = ChatsJSONResponse(count: chats.count, chats: chats)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try encoder.encode(response)
        if let string = String(data: data, encoding: .utf8) {
            print(string)
        }
    }
}
