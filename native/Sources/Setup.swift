import SwiftUI
import UserNotifications
import UniformTypeIdentifiers

struct Card<Content: View>: View {
    let content: Content
    init(@ViewBuilder _ content: () -> Content) { self.content = content() }
    var body: some View {
        VStack(alignment:.leading,spacing:15) { content }.padding(20).frame(maxWidth:.infinity,alignment:.leading)
            .background(Color.paper,in:RoundedRectangle(cornerRadius:15))
            .overlay(RoundedRectangle(cornerRadius:15).stroke(.primary.opacity(0.08)))
    }
}
struct Hint: View {
    let text: String
    init(_ text:String) { self.text = text }
    var body: some View { Text(text).foregroundStyle(.secondary).lineSpacing(3).fixedSize(horizontal:false,vertical:true) }
}
struct Primary: View {
    let title: String
    let action: () -> Void
    init(_ title:String, action:@escaping () -> Void) { self.title = title; self.action = action }
    var body: some View { Button(title, action:action).buttonStyle(.borderedProminent).controlSize(.large) }
}
struct Wizard: View {
    @EnvironmentObject var m: Model
    @Environment(\.accessibilityReduceMotion) private var systemReduced
    private var reduced: Bool { systemReduced || m.motionPaused }
    @State private var newProvider: IMAPProvider?
    private let names = ["Mailbox","Agent access","Signature","Background sync","Connected apps","Finish"]
    let titles = ["Connect your mailbox","Choose what agents can do","Make drafts yours","Choose what stays on this Mac","Connect your AI apps","Your mailbox is ready"]
    let hints = [
        "Choose an existing mailbox or connect a new one. New profiles start private.",
        "Choose the permissions shared by managed MCP clients. You can change them at any time.",
        "Set separate defaults for new messages and replies. Agents can use them automatically.",
        "Browse mail offline and search locally. You control how much history to keep available.",
        "Choose which apps can use Baton’s MCP server. Each app can reach all shared accounts.",
        "Look for the envelope in your menu bar to browse cached mail, check sync and review send requests."]
    var body: some View {
        GeometryReader { bounds in
            HStack(spacing:0) {
                SetupRail(step:m.step, pointer:m.setupPointer, reduced:reduced,
                          toggle:systemReduced ? nil : { m.motionPaused.toggle() },height:bounds.size.height,
                          names:names, position:m.step)
                VStack(spacing:0) {
                    ScrollView {
                        page(step:m.step, backwards:m.lastStep > m.step)
                    }.id(m.step)
                    Divider()
                    HStack {
                        if m.step > 0 { Button("Back") { m.step -= 1; newProvider = m.imapProvider; m.error = ""; m.notice = "" } }
                        else if !m.accounts.isEmpty { Button("Use existing settings") { m.finish() } }
                        Spacer()
                        if m.step > 0 && m.step < 5 {
                            Button(m.step == 1 && m.selected.text("status") == "private"
                                   ? "Keep private and continue" : "Keep current settings and continue") { m.next() }.buttonStyle(.link)
                        }
                    }.padding(.horizontal,30).frame(height:62).disabled(!m.busy.isEmpty)
                }
            }
            .frame(width:bounds.size.width,height:bounds.size.height)
            .onContinuousHover { phase in
                if !reduced { m.setupPointer.track(phase,in:bounds.size) }
            }
            .onDisappear { m.setupPointer.track(.ended,in:bounds.size) }
        }
    }

    private func page(step:Int, backwards:Bool) -> some View {
        VStack(alignment:.leading,spacing:20) {
            Text("STEP \(step+1) OF \(names.count)").font(.caption.bold()).tracking(1.6).foregroundStyle(Color.teal)
                .modifier(SetupEntrance(reduced:reduced,index:0,backwards:backwards))
            Text(titles[step]).font(.system(size:30,weight:.bold,design:.rounded))
                .modifier(SetupEntrance(reduced:reduced,index:1,backwards:backwards))
            Hint(hints[step]).modifier(SetupEntrance(reduced:reduced,index:2,backwards:backwards))
            Banner()
            if !m.code.isEmpty { Card { SignInCode() } }
            VStack(alignment:.leading,spacing:20) {
                switch step {
                case 0: Login(provider:$newProvider)
                case 1: Access().id(m.label)
                case 2: Signatures()
                case 3: Sync()
                case 4: Hosts()
                default: Finish()
                }
            }.disabled(!m.busy.isEmpty)
             .modifier(SetupEntrance(reduced:reduced,index:3,backwards:backwards))
        }.frame(maxWidth:608,alignment:.leading).padding(36).padding(.top,20).frame(maxWidth:.infinity)
    }
}
extension Model {
    func next() { step += 1; error = ""; notice = "" }
    func finish() {
        UserDefaults.standard.set(true, forKey:"setupComplete")
        setup = false; step = 0; show(.mail)
    }
}
struct SignInCode: View {
    @EnvironmentObject var m: Model
    @State var copied = false
    var body: some View {
        VStack(alignment:.leading,spacing:12) {
            Text(m.code).textSelection(.enabled).fixedSize(horizontal:false, vertical:true)
            HStack {
                if let code = m.code.split(whereSeparator:{ !$0.isLetter && !$0.isNumber }).map(String.init)
                    .first(where:{ $0.range(of:"^[A-Z0-9]{8,12}$", options:.regularExpression) != nil }) {
                    Text(code).font(.title3.monospaced().bold()).textSelection(.enabled)
                    Button(copied ? "Copied" : "Copy code") {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(code,forType:.string)
                        copied = true
                    }
                }
                Link("Open Microsoft sign-in", destination:URL(string:"https://microsoft.com/devicelogin")!)
            }
            Hint("Only enter the code for the sign-in you started here. Do not share it with an agent.")
        }
    }
}
struct Login: View {
    @EnvironmentObject var m: Model
    @Binding var provider: IMAPProvider?
    @State private var reconnect: Row?
    @State var label = "work"
    @State var client = ""
    @State var tenant = ""
    @State var device = true
    @State var adding = false
    var body: some View {
        if !m.accounts.isEmpty {
            Card {
                Text("Already on this Mac").font(.headline)
                ForEach(m.accounts.indices,id:\.self) { i in
                    let row = m.accounts[i]
                    HStack {
                        Image(systemName:"person.crop.circle").font(.title2)
                        VStack(alignment:.leading) {
                            Text(row.text("address",row.text("account"))).bold()
                            let name = IMAPProvider(rawValue:row.text("provider"))?.name ?? "Microsoft 365"
                            Hint(name + " • " + row.text("account") + " • " + row.text("status").replacingOccurrences(of:"_",with:" "))
                        }
                        Spacer()
                        if !row.text("identity").isEmpty {
                            Button("Use account") { m.select(row.text("account")); m.next() }
                        } else if let saved = IMAPProvider(rawValue:row.text("provider")) {
                            Button("Sign in") { reconnect = row; provider = saved; adding = false }
                        } else { Button("Sign in") { signIn(row.text("account"), true) } }
                    }
                }
                Button("Add another mailbox") { reconnect = nil; adding = true }.buttonStyle(.link)
            }
        }
        if let reconnect, let saved = IMAPProvider(rawValue:reconnect.text("provider")) {
            IMAPLogin(provider:saved,reconnect:reconnect).id(reconnect.text("account"))
        } else if m.accounts.isEmpty || adding {
            Picker("Mail provider",selection:$provider) {
                Text("Microsoft 365").tag(IMAPProvider?.none)
                ForEach(IMAPProvider.allCases,id:\.self) { option in
                    Text(option.name).tag(Optional(option))
                }
            }.pickerStyle(.segmented)
            if let provider { IMAPLogin(provider:provider).id(provider) }
            else { microsoft }
        }
    }
    private var validClient: Bool { client.clean.isEmpty || UUID(uuidString:client.clean) != nil }
    private var microsoft: some View {
        Card {
            Text("Microsoft 365").font(.headline)
            LabeledContent("Profile name") { TextField("work",text:$label).frame(maxWidth:260) }
            if !validClient {
                Text("Enter a valid application UUID in Advanced settings or clear it to use Microsoft Outlook.")
                    .foregroundStyle(.orange)
            } else {
                Hint(client.clean.isEmpty
                     ? "Baton uses the Microsoft Outlook client ID. You can use your own in Advanced settings."
                     : "Baton will use your custom Microsoft application ID.")
            }
            DisclosureGroup("Advanced settings") {
                VStack(alignment:.leading,spacing:10) {
                    LabeledContent("Application (client) ID") {
                        TextField("Microsoft Outlook (default)",text:$client).frame(maxWidth:320)
                    }
                    Hint("Use an authorized public client ID. Leave it blank for Outlook. Never enter a secret or password.")
                    TextField("Directory ID (optional)", text:$tenant)
                    Toggle("Sign in with a device code",isOn:$device)
                }.padding(.top,8)
            }
            Primary("Sign in with Microsoft") { signIn(label.clean.lowercased(), false) }
                .disabled(!validClient || label.clean.isEmpty || label.clean.lowercased() == "default")
            if label.clean.lowercased() == "default" { Hint("The default profile is reserved for the CLI. Choose another name.") }
        }.textFieldStyle(.roundedBorder)
    }
    func signIn(_ name: String, _ reconnect: Bool) {
        m.perform("Waiting for Microsoft…") {
            var request: Row = ["account":name,"reconnect":reconnect]
            if !reconnect {
                request["client_id"] = client.clean
                request["tenant"] = tenant.clean
                request["device"] = device
            }
            _ = try await Bridge.request("login",request) { m.code = $0 }
            try await m.reload(name)
            m.next()
        }
    }
}
struct Finish: View {
    @EnvironmentObject var m: Model
    var body: some View {
        Card {
            Label(m.address, systemImage:"checkmark.circle.fill").font(.headline).foregroundStyle(Color.teal)
            LabeledContent("Agent access",value:m.selected.text("access","none").capitalized)
            LabeledContent("Send requests",value:m.selected.flag("send") ? "Approval required" : "Off")
            LabeledContent("Background sync",value:m.health)
            Divider()
            Preferences()
        }
        HStack {
            Primary("Open cached mail") { m.finish() }
            Button(m.isIMAP ? "Refresh Inbox" : "Sync Inbox now") { m.sync("sync-now") }
        }
    }
}
struct Accounts: View {
    @EnvironmentObject var m: Model
    @State var disconnect = false
    @State private var reconnect = false
    var body: some View {
        Card {
            ForEach(m.accounts.indices,id:\.self) { i in
                let row = m.accounts[i]
                Button {
                    m.select(row.text("account"))
                } label: {
                    HStack {
                        Image(systemName:row.text("account") == m.label ? "checkmark.circle.fill":"circle").foregroundStyle(Color.teal)
                        Text(row.text("address",row.text("account"))).bold()
                        Spacer()
                        if let provider = IMAPProvider(rawValue:row.text("provider")) {
                            Text(provider.name).foregroundStyle(.secondary)
                        }
                        Text(row.text("account")).foregroundStyle(.secondary)
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain)
            }
            Divider()
            HStack {
                Primary("Add mailbox…") { m.step = 0; m.setup = true }
                if !m.label.isEmpty {
                    if m.isIMAP {
                        Button(reconnect ? "Cancel sign-in" : "Sign in again…") { reconnect.toggle() }
                    } else {
                        Button("Sign in again…") { m.perform("Waiting for Microsoft…") {
                            _ = try await Bridge.request("login", ["account":m.label,"device":true,"reconnect":true]) { m.code = $0 }
                            try await m.reload()
                            m.notice = "Sign-in complete."
                        } }
                    }
                    if m.selected.text("status") != "private" {
                        Button("Stop sharing…",role:.destructive) { disconnect = true }
                    }
                }
            }
            if !m.code.isEmpty { SignInCode() }
            if m.isIMAP {
                Hint("You can change agent permissions, signatures and background sync separately. Stopping sharing keeps the encrypted cache and local sync settings.")
            } else {
                Hint("Stop sharing revokes access through managed MCP connections. It keeps your local sign-in, cache, background sync and any separately pinned CLI connections.")
            }
            Button("Reload account settings") {
                m.perform("Refreshing accounts…") { try await m.reload() }
            }.buttonStyle(.link)
        }.confirmationDialog("Stop sharing \(m.address) with managed agents?", isPresented:$disconnect) {
            Button("Stop sharing",role:.destructive) {
                m.perform("Removing access…") {
                    _ = try await Bridge.request("disconnect",m.target)
                    try await m.reload()
                }
            }
        }
        if let provider = m.imapProvider, reconnect {
            IMAPLogin(provider:provider,reconnect:m.selected) { reconnect = false }.id(m.label)
        }
    }
}
struct Access: View {
    @EnvironmentObject var m: Model
    @State var level = "read"
    @State var send = false
    @State var downloads = false
    @State var aliases = ""
    var body: some View {
        Card {
            Text(m.address).font(.headline)
            if m.selected.text("status") == "account_changed" {
                Hint("The mailbox changed. Reconnect the original mailbox or stop sharing this profile before granting access.")
            }
            if m.selected.text("status") == "private" {
                Hint("This profile is private. Skip this step to keep it out of managed MCP clients.")
            }
            Picker("Access",selection:$level) {
                Text("Read mail").tag("read"); Text("Read and draft").tag("drafts"); Text("Manage mail").tag("writes")
            }.pickerStyle(.segmented).labelsHidden()
            if level == "writes" {
                switch m.imapProvider {
                case .gmail: Hint("Includes drafts, moves, moving mail to Trash, labels and flags.")
                case .yahoo: Hint("Includes drafts, moves, moving mail to Trash, supported keywords, flags and folders.")
                case nil: Hint("Includes drafts, moves, deletions, categories, flags and folders.")
                }
            } else {
                Hint(level == "drafts" ? "Agents can read, prepare replies, edit drafts and attach files." : "Agents can read mail, search and inspect attachments.")
            }
            Divider()
            Toggle("Allow agents to save attachments to disk",isOn:$downloads)
            Toggle("Allow send requests with confirmation",isOn:$send)
                .disabled(level == "read").onChange(of:level) { if level == "read" { send = false } }
            if send {
                Hint("App connections require one approval in this app for each send. Other managed connections share these permissions and keep their own confirmation method.")
                Button("Enable approval notifications") { requestNotifications() }
            }
            TextField("Optional aliases, separated by commas",text:$aliases).textFieldStyle(.roundedBorder)
            Hint("Changes apply across managed clients on this Mac, including the stable CLI. Pinned connections have independent access.")
        }.onAppear {
            level = ["read","drafts","writes"].contains(m.selected.text("access")) ? m.selected.text("access") : "read"
            send = m.selected.flag("send"); downloads = m.selected.flag("downloads")
            aliases = m.selected.strings("aliases").joined(separator:", ")
        }
        Primary(m.setup ? "Share and continue" : "Save permissions") {
            m.perform("Saving access…") {
                _ = try await Bridge.request("permissions",m.target.adding(["previous":m.selected, "aliases":aliases.fields,
                            "access":level,"send":send && level != "read","downloads":downloads]))
                try await m.reload()
                if m.setup { m.next() } else { m.notice = "Agent access saved." }
            }
        }
    }
    func requestNotifications() {
        Task {
            do {
                let yes = try await UNUserNotificationCenter.current().requestAuthorization(options:[.alert,.sound])
                m.notice = yes ? "Approval notifications enabled." : "Enable notifications in System Settings. Requests also appear in the menu bar."
            } catch { m.error = error.localizedDescription }
        }
    }
}
struct SettingsPage: View {
    @EnvironmentObject var m: Model
    let page: Page
    var body: some View {
        Group {
            switch page {
            case .accounts: Accounts()
            case .access: Access().id(m.label)
            case .writingStyle: WritingStyle(account:m.label,identity:m.identity).id([m.label,m.identity])
            case .signatures: Signatures().id(m.label)
            case .sync: Sync().id(m.label)
            case .agents: Hosts()
            case .updates: Updates()
            default: EmptyView()
            }
        }.disabled(!m.busy.isEmpty)
    }
}
