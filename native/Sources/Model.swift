import SwiftUI
import UserNotifications
import ServiceManagement

// The installed build and the user's preferred update channel can differ.
enum AppBuild {
    private static let version = Bundle.main.infoDictionary?["EMVersion"] as? String ?? "Development"
    static let isBeta = version.contains("b")
    static let label = version.replacingOccurrences(of:"b", with:" Beta ")
}

enum Page: String, CaseIterable {
    case mail = "Mail", reviews = "Approvals", accounts = "Accounts", access = "Agent access"
    case writingStyle = "Writing Style", signatures = "Signatures", sync = "Sync & storage"
    case agents = "Connected apps", updates = "General & updates"
    var icon: String {
        switch self {
        case .mail: return "tray.full"
        case .reviews: return "checkmark.shield"
        case .accounts: return "person.crop.circle"
        case .access: return "lock"
        case .writingStyle: return "pencil.line"
        case .signatures: return "signature"
        case .sync: return "arrow.triangle.2.circlepath"
        case .agents: return "puzzlepiece.extension"
        case .updates: return "gearshape"
        }
    }
    var subtitle: String {
        switch self {
        case .mail, .reviews: return ""
        case .accounts: return "Mailboxes connected to Baton on this Mac."
        case .access: return "What connected AI apps may do in this mailbox."
        case .writingStyle: return "How AI drafts and replies should sound in this mailbox."
        case .signatures: return "Signatures for new mail and replies in this mailbox."
        case .sync: return "Background sync and the local cache for this mailbox."
        case .agents: return "AI apps that use Baton's mail tools."
        case .updates: return "Startup, updates and privacy."
        }
    }
    /// Pages that change one mailbox rather than the whole app.
    var perMailbox: Bool { [.access, .writingStyle, .signatures, .sync].contains(self) }
}
@MainActor final class Model: ObservableObject {
    @Published var accounts = [Row]()
    @Published var upgradePlan: Row?
    @Published var label = UserDefaults.standard.string(forKey: "selected") ?? ""
    @Published var report = Row()
    @Published var clients = 0
    @Published var hostNames = [String]()
    @Published var page = Page.mail
    @Published var setup = !UserDefaults.standard.bool(forKey: "setupComplete")
    let setupPointer = SetupPointer()
    let trayPointer = SetupPointer()
    @Published var trayOpen = false
    @Published var syncingInbox = false
    enum MailShortcut { case all, unread, drafts }
    @Published var mailFolder = "inbox"
    @Published var mailFolders = [Row]()
    @Published var colors = Row()
    @Published var composer: Composition?
    var revealDraft: Int?
    @Published var mailNavigation = UUID()
    @Published var motionPaused = false
    private(set) var lastStep = 0
    @Published var step = 0 { willSet { lastStep = step } }
    @Published var loaded = false
    @Published var busy = ""
    @Published var error = ""
    @Published var notice = ""
    @Published var code = ""
    @Published var reviews = [Row]()
    @Published var settingsRequest = Row()
    @Published var reviewing = ""
    @Published var listening = false
    @Published var edit: Edit?
    @Published var refreshID = UUID()
    @Published var focusSearch = false
    @Published var update = Row()
    @Published var updating = false
    @Published var updateStatus = ""
    @Published var loginItem = SMAppService.mainApp.status == .enabled
    let channel = ReviewChannel()
    var openWindow: () -> Void = {}
    var badge: () -> Void = {}
    var refreshing = false
    var refreshPending = false
    var selected: Row { accounts.first { $0.text("account") == label } ?? [:] }
    var identity: String { selected.text("identity") }
    var imapProvider: IMAPProvider? { IMAPProvider(rawValue:selected.text("provider")) }
    var isIMAP: Bool { imapProvider != nil }
    func supports(_ destination: Page) -> Bool {
        !identity.isEmpty || ![Page.sync, .signatures, .writingStyle].contains(destination)
    }
    var target: Row { ["account":label, "identity":identity] }
    var address: String { selected.text("address", label.isEmpty ? "No account" : label) }
    var health: String {
        if identity.isEmpty { return "Sign in required" }
        if report.flag("paused") { return "Paused" }
        let state = report.row("health").text("state")
        if state == "healthy" { return report.row("worker").text("mode") == "streaming" ? "Live sync" : "Connected" }
        return state.isEmpty ? "Checking…" : state.replacingOccurrences(of:"_",with:" ").capitalized
    }
    var checked: String {
        let epoch = report.row("worker").int("checked_at")
        guard epoch > 0 else { return "No recent check" }
        let now = Date()
        let lastCheck = Date(timeIntervalSince1970:Double(epoch))
        if now.timeIntervalSince(lastCheck) < 5 { return "Checked just now" }
        return "Checked " + RelativeDateTimeFormatter().localizedString(for:lastCheck, relativeTo:now)
    }
    var auto: Bool {
        get { UserDefaults.standard.bool(forKey:"automaticUpdates") }
        set { objectWillChange.send(); UserDefaults.standard.set(newValue, forKey:"automaticUpdates") }
    }
    var updateChannel: String {
        get { UserDefaults.standard.string(forKey:"updateChannel") == "beta" ? "beta" : "stable" }
        set {
            guard !updating, ["stable", "beta"].contains(newValue), newValue != updateChannel else { return }
            UserDefaults.standard.set(newValue, forKey:"updateChannel")
            UserDefaults.standard.removeObject(forKey:"checked")
            update = [:]
            updateStatus = ""
        }
    }
    func show(_ destination: Page, search: Bool = false) {
        if setup && (destination == .reviews || destination == .updates) { setup = false }
        page = supports(destination) ? destination : .mail
        error = ""; notice = ""; focusSearch = search
        openWindow()
    }
    func openMail(_ shortcut:MailShortcut, search:Bool = false) {
        openFolder(shortcut == .unread ? "unread" : (shortcut == .drafts ? "drafts" : "all"), search:search)
    }
    func openFolder(_ folder:String, search:Bool = false, reveal:Int? = nil) {
        mailFolder = folder
        revealDraft = reveal
        mailNavigation = UUID()
        show(.mail,search:search)
    }
    func start() {
        channel.listen { [weak self] row in self?.event(row) }
        Task {
            do { try await reload() } catch { self.error = error.localizedDescription }
            loaded = true
            if accounts.isEmpty { setup = true }
            if setup { try? await reviewUpgrade() }
            if setup { openWindow() }
            await refresh()
        }
    }
    func reload(_ preferred: String? = nil) async throws {
        accounts = try await Bridge.request("accounts").rows("accounts")
        let choice = preferred ?? label
        select(accounts.contains { $0.text("account") == choice } ? choice : accounts.first?.text("account") ?? "")
    }
    func select(_ value: String) {
        mailFolder = "inbox"; revealDraft = nil
        mailFolders = []; mailNavigation = UUID()
        label = value
        if !supports(page) { page = .mail }
        UserDefaults.standard.set(value, forKey:"selected")
        report = [:]; notice = ""; error = ""; refreshID = UUID()
        Task { await refresh() }
    }
    func refresh() async {
        guard !refreshing else { refreshPending = true; return }
        refreshing = true
        let original = identity
        defer {
            refreshing = false
            if refreshPending || original != identity { refreshPending = false; Task { await refresh() } }
        }
        do {
            if !original.isEmpty {
                let result = try await Bridge.request("status", target)
                if original == identity {
                    if result.row("worker").int("checked_at") != report.row("worker").int("checked_at") {
                        refreshID = UUID()
                    }
                    report = result
                }
            }
            let connections = try await Bridge.request("connections")
            clients = connections.int("clients")
            hostNames = connections.strings("hosts")
        } catch {
            if original == identity { self.error = error.localizedDescription }
        }
    }
    func perform(_ message: String, _ task: @escaping @MainActor () async throws -> Void) {
        guard busy.isEmpty else { return }
        busy = message; error = ""; notice = ""
        Task {
            defer { busy = ""; code = "" }
            do { try await task() }
            catch {
                if !code.isEmpty { try? await reload() }
                self.error = error.localizedDescription
            }
        }
    }
    func sync(_ op: String) {
        let args = target
        perform(op == "sync-now" ? "Refreshing Inbox…" : "Changing sync…") {
            self.syncingInbox = op == "sync-now"
            defer { self.syncingInbox = false }
            _ = try await Bridge.request(op, args)
            self.refreshID = UUID()
            await self.refresh()
            self.notice = op == "sync-now" ? "Inbox refreshed." : "Sync preferences saved."
        }
    }
    func event(_ row: Row) {
        let id = row.text("id")
        switch row.text("event") {
        case "ready": listening = true
        case "settings":
            settingsRequest = row
            NSApp.requestUserAttention(.informationalRequest)
        case "review":
            let item = row.adding(["received":Date().timeIntervalSince1970])
            reviews.append(item)
            // Open Approvals in place of a separate system prompt, without stealing a review already open.
            if reviewing.isEmpty || !reviews.contains(where: { $0.text("id") == reviewing }) { reviewing = id }
            if page != .reviews { show(.reviews) } else { openWindow() }
            let content = UNMutableNotificationContent()
            content.title = item.reviewKind == "send" ? "Review an outgoing email" : "Approval needed"
            content.body = item.text("host") + " " + item.reviewTitle + "."
            content.sound = .default
            UNUserNotificationCenter.current().add(UNNotificationRequest(identifier:id, content:content, trigger:nil))
            NSApp.requestUserAttention(.informationalRequest)
        case "closed": remove(id)
        default:
            listening = false; settingsRequest = [:]
            for item in reviews { remove(item.text("id")) }
        }
        badge()
    }
    func reviewSettings() {
        let request = settingsRequest
        settingsRequest = [:]; badge()
        perform("Checking accounts…") {
            let label = request.text("account")
            try await self.reload(label)
            if request.text("page") == "connect" || self.accounts.isEmpty {
                self.step = 0; self.setup = true; self.openWindow()
                self.notice = label.isEmpty ? "" : "Suggested profile name: " + label
            } else if !label.isEmpty && self.label != label {
                self.show(.accounts)
                self.error = "Account changed. Select the intended mailbox."
            } else {
                self.setup = false
                switch request.text("page") {
                case "access": self.show(.access)
                case "sync": self.show(.sync)
                default: self.show(.accounts)
                }
            }
        }
    }
    func remove(_ id: String) {
        reviews.removeAll { $0.text("id") == id }
        if reviewing == id { reviewing = reviews.first?.text("id") ?? "" }
        UNUserNotificationCenter.current().removeDeliveredNotifications(withIdentifiers:[id])
        badge()
    }
    /// Answer one review. A revision returns the edit to the worker, which saves it and asks again.
    func decide(_ item: Row, decision: String, extra: Row = [:]) {
        let id = item.text("id")
        guard reviews.contains(where: { $0.text("id") == id }) else { return }
        channel.send(extra.adding(["id":id, "decision":decision]))
        remove(id)
        let send = item.reviewKind == "send"
        switch decision {
        case "revise": notice = "Saving your edit. The new version will appear here for review."
        case "reject": notice = send ? "Declined. The draft was kept and nothing was sent." : "Declined. Nothing changed."
        default:
            if item.text("host") != "Baton" {
                notice = send ? "Approved. \(item.text("host")) will report delivery." : "Approved. \(item.text("host")) will report the result."
            }
        }
    }
    func loginAtStart(_ on: Bool) {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
            loginItem = SMAppService.mainApp.status == .enabled
            if SMAppService.mainApp.status == .requiresApproval { SMAppService.openSystemSettingsLoginItems() }
        } catch { self.error = error.localizedDescription }
    }
    func check(_ install: Bool = false, automatic: Bool = false) {
        if updating || !busy.isEmpty || !reviews.isEmpty || !settingsRequest.isEmpty || edit != nil || composer != nil { return }
        let selectedChannel = updateChannel
        if automatic && (!auto || setup || NSApp.isActive || (!install && Date().timeIntervalSince1970 - UserDefaults.standard.double(forKey:"checked") < 86400)) { return }
        updating = true
        if !install { UserDefaults.standard.set(Date().timeIntervalSince1970, forKey:"checked") }
        updateStatus = install ? "Verifying download…" : "Checking for updates…"
        Task {
            var handOff = false
            defer { if !handOff { updating = false } }
            do {
                let result = try await Bridge.request(install ? "install-update" : "check-update",
                                                      ["channel":selectedChannel, "expected":update.text("version")])
                if result.flag("staged") {
                    guard selectedChannel == updateChannel, reviews.isEmpty, settingsRequest.isEmpty,
                          busy.isEmpty, edit == nil, composer == nil, !automatic || (auto && !setup && !NSApp.isActive) else {
                        discardUpdate(result)
                        throw Problem("Update postponed until the app is idle.")
                    }
                    try launchInstaller(result, selectedChannel)
                    NSApp.terminate(nil)
                    return
                }
                update = result
                updateStatus = result.text("status")
                UserDefaults.standard.set(Date().timeIntervalSince1970, forKey:"checked")
                if result.flag("available") && automatic {
                    updating = false
                    handOff = true
                    check(true, automatic: true)
                }
            } catch { update = [:]; updateStatus = error.localizedDescription }
        }
    }
}
struct Edit: Identifiable {
    let row: Row
    var id: String { row.text("id") }
}
