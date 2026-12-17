import SwiftUI
import UserNotifications

@main @MainActor final class AppDelegate: NSObject, NSApplicationDelegate, NSPopoverDelegate, UNUserNotificationCenterDelegate {
    private var item: NSStatusItem!
    private let panel = NSPopover()
    private var previousRequests = 0
    private var window: NSWindow?
    private let model = Model()
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        app.setActivationPolicy(.accessory)
        withExtendedLifetime(delegate) { app.run() }
    }
    func applicationDidFinishLaunching(_ notification: Notification) {
        if CommandLine.arguments.contains("--self-test") {
            Task {
                do {
                    let result = try await Bridge.request("preview", ["entry":["markdown":"**Test**"]])
                    guard result.text("html").contains("Test") else { exit(1) }
                    print("Native UI and packaged mail runtime ready")
                    if CommandLine.arguments.contains("--check-channel") {
                        guard ProcessInfo.processInfo.environment["EXCHANGE_MAIL_STATE_DIR"] != nil else { exit(2) }
                        model.channel.listen { row in
                            if row.text("event") == "ready" { print("Private review channel ready"); exit(0) }
                            exit(3)
                        }
                        return
                    }
                    exit(0)
                } catch { exit(1) }
            }
            return
        }
        #if DEBUG
        if CommandLine.arguments.contains("--snapshot") { snapshots(model); return }
        #endif
        let bundle = Bundle.main.bundleURL
        if bundle.path.contains("/AppTranslocation/") ||
            (try? bundle.resourceValues(forKeys:[.volumeIsReadOnlyKey]).volumeIsReadOnly) == true {
            let alert = NSAlert()
            alert.messageText = "Move Baton to Applications"
            alert.informativeText = "Drag the app to Applications or your own Applications folder, then open that copy. Agent connections and sync jobs need a permanent path."
            alert.addButton(withTitle:"Show in Finder")
            alert.addButton(withTitle:"Quit")
            NSApp.activate(ignoringOtherApps:true)
            if alert.runModal() == .alertFirstButtonReturn {
                NSWorkspace.shared.activateFileViewerSelecting([bundle])
            }
            NSApp.terminate(nil)
            return
        }
        let menu = NSMenu()
        let appMenu = NSMenu()
        appMenu.addItem(withTitle:"Quit Baton", action:#selector(NSApplication.terminate(_:)), keyEquivalent:"q")
        menu.addItem(withTitle:"", action:nil, keyEquivalent:"").submenu = appMenu
        let edit = NSMenu(title:"Edit")
        for (name, action, key) in [("Undo","undo:","z"),("Redo","redo:","Z"),("Cut","cut:","x"),
                                    ("Copy","copy:","c"),("Paste","paste:","v"),("Select All","selectAll:","a")] {
            edit.addItem(withTitle:name,action:Selector(action),keyEquivalent:key)
        }
        menu.addItem(withTitle:"", action:nil, keyEquivalent:"").submenu = edit
        let view = NSMenu(title:"Window")
        view.addItem(withTitle:"Mail",action:#selector(showMail),keyEquivalent:"1").target = self
        view.addItem(withTitle:"Approvals",action:#selector(showApprovals),keyEquivalent:"2").target = self
        view.addItem(withTitle:"Search mail",action:#selector(findMail),keyEquivalent:"f").target = self
        view.addItem(withTitle:"Settings…",action:#selector(preferences),keyEquivalent:",").target = self
        view.addItem(.separator())
        view.addItem(withTitle:"Close window",action:#selector(NSWindow.performClose(_:)),keyEquivalent:"w")
        menu.addItem(withTitle:"", action:nil, keyEquivalent:"").submenu = view
        NSApp.mainMenu = menu
        UNUserNotificationCenter.current().delegate = self
        item = NSStatusBar.system.statusItem(withLength:NSStatusItem.variableLength)
        item.button?.target = self
        item.button?.action = #selector(toggle)
        panel.behavior = .transient
        panel.delegate = self
        let tray = NSHostingController(rootView:Tray().environmentObject(model).tint(.tide))
        tray.sizingOptions = [.preferredContentSize]
        panel.contentViewController = tray
        model.openWindow = { [weak self] in self?.present() }
        model.badge = { [weak self] in self?.badge() }
        badge()
        model.start()
        Timer.scheduledTimer(withTimeInterval: 30, repeats: true) { [weak self] _ in
            Task { @MainActor in
                await self?.model.refresh()
                self?.model.check(automatic:true)
            }
        }
    }
    func badge() {
        let count = model.reviews.count + (model.settingsRequest.isEmpty ? 0 : 1)
        let icon = count > 0 ? "envelope.badge.fill" : (model.trayOpen ? "envelope.open" : "envelope")
        item.button?.image = NSImage(systemSymbolName:icon, accessibilityDescription:"Baton")
        if count > previousRequests && !motionOff, let button = item.button {
            // One small nod when a request arrives. The hit area stays put.
            button.wantsLayer = true
            let nod = CAKeyframeAnimation(keyPath:"transform.translation.y")
            nod.values = [0, 2, -1, 1, 0]
            nod.duration = 0.42
            button.layer?.add(nod, forKey:"approval")
        }
        previousRequests = count
        item.button?.title = count > 0 ? " \(count)" : ""
        item.button?.toolTip = count > 0 ? "Requests awaiting review" : "Baton"
    }
    @objc func findMail() { if !model.setup { model.openMail(.all, search:true) } }
    @objc func preferences() {
        guard !model.setup else { return }
        let last = UserDefaults.standard.string(forKey:"settingsPage").flatMap(Page.init(rawValue:)) ?? .accounts
        model.show(model.supports(last) ? last : .accounts)
    }
    @objc func showMail() { if !model.setup { model.openFolder(model.mailFolder) } }
    @objc func showApprovals() { if !model.setup { model.show(.reviews) } }
    private var motionOff: Bool {
        model.motionPaused || NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    }
    func popoverDidClose(_ notification: Notification) {
        model.trayOpen = false
        model.trayPointer.track(.ended,in:.zero)
        badge()
    }
    @objc func toggle() {
        if panel.isShown { panel.performClose(nil); return }
        guard let button = item.button else { return }
        panel.animates = !motionOff
        model.trayOpen = true
        badge()
        panel.show(relativeTo:button.bounds, of:button, preferredEdge:.minY)
        Task { await model.refresh() }
    }
    func present() {
        panel.performClose(nil)
        if window == nil {
            let w = NSWindow(contentRect:NSRect(x:0,y:0,width:1130,height:760),
                             styleMask:[.titled,.closable,.miniaturizable,.resizable,.fullSizeContentView],
                             backing:.buffered, defer:false)
            w.title = "Baton"
            w.titleVisibility = .hidden
            w.titlebarAppearsTransparent = true
            w.isReleasedWhenClosed = false
            w.minSize = NSSize(width:970,height:650)
            let host = NSHostingView(rootView: Root().environmentObject(model).tint(.tide))
            host.sizingOptions = []
            w.contentView = host
            w.setContentSize(NSSize(width:1130,height:760))
            w.center()
            w.setFrameAutosaveName("MainWindow")
            if let area = w.screen?.visibleFrame, !area.contains(w.frame) {
                w.setContentSize(NSSize(width:min(1130,area.width),height:min(760,area.height)))
                w.center()
            }
            self.window = w
        }
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps:true)
    }
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        present(); return true
    }
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                             withCompletionHandler completion: @escaping () -> Void) {
        Task { @MainActor in
            let id = response.notification.request.identifier
            if self.model.reviews.contains(where: { $0.text("id") == id }) { self.model.reviewing = id }
            self.model.show(.reviews)
            completion()
        }
    }
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                             withCompletionHandler completion: @escaping (UNNotificationPresentationOptions) -> Void) {
        completion([.banner, .sound])
    }
}
extension Color {
    static let tide = Color(red:0.025, green:0.49, blue:0.50)
    static let sea = Color(red:0.04, green:0.22, blue:0.27)
    static let paper = Color(nsColor:.textBackgroundColor)
    static let canvas = Color(nsColor:.windowBackgroundColor)
}
struct Mark: View {
    var size: CGFloat = 34
    var body: some View {
        Image(systemName:"envelope.fill").font(.system(size:size*0.53, weight:.medium))
            .foregroundStyle(.white).frame(width:size,height:size)
            .background(LinearGradient(colors:[.cyan,.tide,.sea], startPoint:.topLeading, endPoint:.bottomTrailing),
                        in:RoundedRectangle(cornerRadius:size*0.26))
    }
}
struct Identity: View {
    @EnvironmentObject var m: Model
    var body: some View {
        Menu {
            Section("Mailboxes") {
                ForEach(m.accounts.indices, id:\.self) { i in
                    let a = m.accounts[i]
                    Toggle(a.text("address",a.text("account")), isOn:Binding(get:{ a.text("account") == m.label },
                                                                             set:{ if $0 { m.select(a.text("account")) } }))
                }
            }
            Divider()
            Button("Add or manage mailboxes…") { m.show(.accounts) }
        } label: {
            HStack(spacing:9) {
                Avatar(name:m.address, size:28)
                    .overlay(alignment:.bottomTrailing) {
                        Circle().fill(healthTint).frame(width:9,height:9)
                            .overlay(Circle().stroke(Color.canvas,lineWidth:2))
                    }
                VStack(alignment:.leading,spacing:1) {
                    Text(m.address).font(.callout.weight(.medium)).lineLimit(1).truncationMode(.middle)
                    Text(m.health).font(.caption).foregroundStyle(m.report.row("health").flag("stale") ? Color.orange : .secondary).lineLimit(1)
                }
                Spacer(minLength:0)
                Image(systemName:"chevron.up.chevron.down").font(.caption2.weight(.semibold)).foregroundStyle(.tertiary)
            }.padding(.horizontal,8).padding(.vertical,6).contentShape(Rectangle())
        }.menuStyle(.button).buttonStyle(.plain).menuIndicator(.hidden).disabled(!m.busy.isEmpty)
            .help("Switch mailbox")
    }
    private var healthTint: Color {
        if m.identity.isEmpty { return .orange }
        if m.report.flag("paused") || m.report.row("health").flag("stale") { return .orange }
        return .green
    }
}
struct Banner: View {
    @EnvironmentObject var m: Model
    var body: some View {
        let failed = !m.error.isEmpty
        if failed || !m.notice.isEmpty || !m.busy.isEmpty {
            HStack(spacing:9) {
                if !m.busy.isEmpty { ProgressView().controlSize(.small) }
                else { Image(systemName:failed ? "exclamationmark.triangle.fill":"checkmark.circle.fill")
                    .foregroundStyle(failed ? Color.orange : .tide) }
                Text(m.busy.isEmpty ? (failed ? m.error : m.notice) : m.busy).fixedSize(horizontal:false,vertical:true)
                Spacer()
                if m.busy.isEmpty { Button { m.error = ""; m.notice = "" } label: { Image(systemName:"xmark") }.buttonStyle(.plain) }
            }.font(.callout).padding(12).background((failed ? Color.orange : .tide).opacity(0.1),in:RoundedRectangle(cornerRadius:10))
        }
    }
}
struct Root: View {
    @EnvironmentObject var m: Model
    @Environment(\.accessibilityReduceMotion) private var systemReduced
    var body: some View {
        HStack(spacing:0) {
            if m.setup, let plan = m.upgradePlan { HomebrewUpgrade(plan:plan) } else if m.setup { Wizard() } else {
                MailSidebar().frame(width:218).background(.thinMaterial)
                Divider()
                VStack(spacing:0) {
                    Banner().padding(.horizontal,18)
                    if m.page == .reviews { Approvals() }
                    else if m.page == .mail && !m.identity.isEmpty { MailView(folder:m.mailFolder).id(m.label + m.mailNavigation.uuidString) }
                    else {
                        ScrollView {
                            VStack(alignment:.leading,spacing:22) {
                                HStack(alignment:.center,spacing:12) {
                                    PageHeader(symbol:m.page.icon,title:m.page.rawValue,subtitle:m.page.subtitle)
                                    Spacer(minLength:8)
                                    if m.page.perMailbox && !m.identity.isEmpty {
                                        StatusPill(m.address,tint:.tide,symbol:"person.crop.circle").lineLimit(1)
                                            .help("Settings on this page apply to \(m.address) only")
                                    }
                                }
                                if m.identity.isEmpty && ![Page.accounts,.updates,.agents].contains(m.page) {
                                    Text("Connect a mailbox to continue.").foregroundStyle(.secondary)
                                    Button("Connect a mailbox…") { m.step = 0; m.setup = true }
                                } else {
                                    SettingsPage(page:m.page).id(m.label + m.page.rawValue)
                                }
                            }.frame(maxWidth:680,alignment:.leading).padding(.horizontal,32).padding(.top,14).padding(.bottom,32)
                                .frame(maxWidth:.infinity)
                        }.id(m.page).transition(.opacity.combined(with:.offset(y:8)))
                    }
                }.padding(.top,30).frame(maxWidth:.infinity,maxHeight:.infinity)
                    .animation(systemReduced || m.motionPaused ? nil : .easeOut(duration:0.22), value:m.page)
            }
        }.background(Color.canvas).ignoresSafeArea()
            .sheet(item:$m.composer) { draft in Composer(draft:draft).environmentObject(m) }
            .sheet(item:$m.edit) { edit in DraftEditor(item:edit.row).environmentObject(m) }
    }
}
