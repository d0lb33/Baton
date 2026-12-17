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
            alert.messageText = "Move Exchange Mail Beta to Applications"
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
        appMenu.addItem(withTitle:"Quit Exchange Mail", action:#selector(NSApplication.terminate(_:)), keyEquivalent:"q")
        menu.addItem(withTitle:"", action:nil, keyEquivalent:"").submenu = appMenu
        let edit = NSMenu(title:"Edit")
        for (name, action, key) in [("Undo","undo:","z"),("Redo","redo:","Z"),("Cut","cut:","x"),
                                    ("Copy","copy:","c"),("Paste","paste:","v"),("Select All","selectAll:","a")] {
            edit.addItem(withTitle:name,action:Selector(action),keyEquivalent:key)
        }
        menu.addItem(withTitle:"", action:nil, keyEquivalent:"").submenu = edit
        let view = NSMenu(title:"Window")
        view.addItem(withTitle:"Search mail",action:#selector(findMail),keyEquivalent:"f").target = self
        view.addItem(withTitle:"Preferences",action:#selector(preferences),keyEquivalent:",").target = self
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
        item.button?.image = NSImage(systemSymbolName:icon, accessibilityDescription:"Exchange Mail Beta")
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
        item.button?.toolTip = count > 0 ? "Requests awaiting review" : "Exchange Mail Beta"
    }
    @objc func findMail() { if !model.setup { model.openMail(.all, search:true) } }
    @objc func preferences() { if !model.setup { model.show(.updates) } }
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
            w.title = "Exchange Mail Beta"
            w.titleVisibility = .hidden
            w.titlebarAppearsTransparent = true
            w.isReleasedWhenClosed = false
            w.minSize = NSSize(width:970,height:650)
            let host = NSHostingView(rootView: Root().environmentObject(model).tint(.tide))
            host.sizingOptions = []
            w.contentView = host
            w.setContentSize(NSSize(width:1130,height:760))
            w.center()
            w.setFrameAutosaveName("MainBeta")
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
            ForEach(m.accounts.indices, id:\.self) { i in
                let a = m.accounts[i]
                Button(a.text("address",a.text("account"))) { m.select(a.text("account")) }
            }
            Divider()
            Button("Manage accounts…") { m.show(.accounts) }
        } label: {
            HStack {
                Image(systemName:"person.crop.circle.fill").font(.title2).foregroundStyle(.secondary)
                VStack(alignment:.leading,spacing:3) {
                    Text(m.address).font(.callout.weight(.medium)).lineLimit(1).truncationMode(.middle)
                    Text(m.health).font(.caption).foregroundStyle(m.report.row("health").flag("stale") ? Color.orange : .secondary)
                }
            }
        }.menuStyle(.borderlessButton).disabled(!m.busy.isEmpty).tint(.primary)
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
    var body: some View {
        HStack(spacing:0) {
            if m.setup, let plan = m.upgradePlan { HomebrewUpgrade(plan:plan) } else if m.setup { Wizard() } else {
                VStack(alignment:.leading,spacing:5) {
                    HStack { Mark(); Text("Exchange Mail").font(.headline) }.padding(.bottom,16)
                    ForEach(Page.allCases, id:\.self) { item in
                        if item == .accounts { Text("SETTINGS").font(.caption2.bold()).foregroundStyle(.secondary).padding(.top,20).padding(.bottom,4) }
                        Button {
                            if item == .mail { m.openMail(.all) } else { m.show(item) }
                        } label: {
                            HStack(spacing:9) {
                                Image(systemName:item.icon).frame(width:20)
                                Text(item.rawValue)
                                Spacer()
                                if item == .reviews && !m.reviews.isEmpty { Text("\(m.reviews.count)").bold() }
                                if item == .updates && m.update.flag("available") { Circle().fill(.orange).frame(width:7,height:7) }
                            }.padding(.horizontal,9).padding(.vertical,9).contentShape(Rectangle())
                                .background(item == m.page ? Color.tide.opacity(0.16) : .clear,in:RoundedRectangle(cornerRadius:9))
                        }.buttonStyle(.plain)
                    }
                    Spacer()
                    Divider().padding(.bottom,8)
                    Identity()
                }.padding(16).padding(.top,24).frame(width:220).background(.thinMaterial)
                Divider()
                VStack(spacing:0) {
                    Banner().padding(.horizontal,18)
                    if m.page == .reviews { Approvals() }
                    else if m.page == .mail && !m.identity.isEmpty { MailView(shortcut:m.mailShortcut).id(m.label + m.mailNavigation.uuidString) }
                    else {
                        ScrollView {
                            VStack(alignment:.leading,spacing:20) {
                                Text(m.page.rawValue).font(.largeTitle.bold())
                                if m.identity.isEmpty && ![Page.accounts,.updates,.agents].contains(m.page) {
                                    Text("Connect a mailbox to continue.").foregroundStyle(.secondary)
                                    Button("Connect Outlook…") { m.step = 0; m.setup = true }
                                } else {
                                    SettingsPage(page:m.page).id(m.label + m.page.rawValue)
                                }
                            }.frame(maxWidth:670,alignment:.leading).padding(32).frame(maxWidth:.infinity)
                        }
                    }
                }.padding(.top,30).frame(maxWidth:.infinity,maxHeight:.infinity)
            }
        }.background(Color.canvas).ignoresSafeArea()
            .sheet(item:$m.edit) { edit in DraftEditor(item:edit.row).environmentObject(m) }
    }
}
