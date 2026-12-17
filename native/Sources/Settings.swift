import SwiftUI
import UniformTypeIdentifiers

struct Preferences: View {
    @EnvironmentObject var m: Model
    var body: some View {
        Toggle("Open Baton at login", isOn:Binding(get:{m.loginItem},set:{m.loginAtStart($0)}))
        Picker("Update channel", selection:$m.updateChannel) {
            Text("Stable").tag("stable")
            Text("Beta").tag("beta")
        }.pickerStyle(.segmented).disabled(m.updating)
        Hint(m.updateChannel == "stable"
             ? (AppBuild.isBeta ? "This beta stays installed until a newer stable release is available." : "Only stable releases will be offered.")
             : "Get stable releases and preview builds. Previews may contain bugs.")
        Toggle("Automatically install updates when idle",isOn:$m.auto)
        Hint(m.auto ? "Checks daily while Baton is running. The app reopens after updating." : "Check for updates manually in General & updates.")
    }
}
struct Updates: View {
    @EnvironmentObject var m: Model
    var body: some View {
        Card {
            HStack(spacing:14) {
                Mark(size:52)
                VStack(alignment:.leading,spacing:4) {
                    Text("Baton").font(.title2.bold())
                    Hint(AppBuild.label + "  •  Apple silicon")
                }
            }
            Divider()
            Preferences()
            Divider()
            if !m.updateStatus.isEmpty { Text(m.updateStatus).textSelection(.enabled) }
            if !m.update.text("notes").isEmpty { Hint(m.update.text("notes")) }
            HStack {
                Button("Check for updates") { m.check() }
                if m.update.flag("available") {
                    Primary("Update and reopen") { m.check(true) }
                }
                if m.updating { ProgressView().controlSize(.small) }
            }.disabled(m.updating || !m.reviews.isEmpty || !m.settingsRequest.isEmpty || !m.busy.isEmpty)
            if !m.reviews.isEmpty || !m.settingsRequest.isEmpty { Hint("Review pending requests before updating.") }
        }
        Card {
            Text("Privacy & access").font(.headline)
            Hint("Baton shares the CLI’s Keychain, encrypted cache and preferences. Opening mail fetches a formatted copy without marking it read. Remote images are blocked unless you load them for that message.")
            Button("Run setup again…") { m.perform("Checking Homebrew…") { try await m.reviewUpgrade(); m.step = 0; m.setup = true } }
        }
    }
}
struct Hosts: View {
    @EnvironmentObject var m: Model
    @State var rows = [Row]()
    @State var selected = Set<String>()
    let names = ["codex":"Codex","claude-code":"Claude Code","claude-desktop":"Claude Desktop"]
    var body: some View {
        Card {
            HStack {
                Circle().fill(m.listening ? Color.tide : .orange).frame(width:9,height:9)
                Text(m.listening ? "Approval service connected" : "Waiting for the approval service").font(.headline)
                Spacer()
                Text("\(m.clients) MCP sessions").foregroundStyle(.secondary)
            }
            if !m.hostNames.isEmpty {
                let counts = Dictionary(grouping:m.hostNames,by:{ $0 }).mapValues { $0.count }
                Hint(counts.keys.sorted().map { "\($0) × \(counts[$0] ?? 0)" }.joined(separator:"   •   "))
            }
            ForEach(rows.indices,id:\.self) { i in
                let host = rows[i].text("host")
                let state = rows[i].text("status")
                Divider()
                HStack {
                    Toggle(names[host] ?? host,isOn:Binding(get:{selected.contains(host)},set:{ on in
                        if on { selected.insert(host) } else { selected.remove(host) }
                    })).disabled(state == "registered" || state == "check configuration")
                    Spacer()
                    switch state {
                    case "registered": StatusPill("Set up", tint:.green, symbol:"checkmark.circle.fill")
                    case "check configuration": StatusPill("Check configuration", tint:.orange, symbol:"exclamationmark.triangle.fill")
                    case "detected": StatusPill("Ready to connect", tint:.tide, symbol:"plus.circle")
                    default: StatusPill(state == "not detected" ? "Not installed" : state.capitalized)
                    }
                }
            }
            Hint("Baton registers as “outlook” in your AI apps. Restart selected apps once. For existing Homebrew connections, choose Run setup again in General & updates.")
        }.task {
            do { rows = try await Bridge.request("hosts").rows("hosts") }
            catch { m.error = error.localizedDescription }
        }
        Primary("Connect selected apps") {
            m.perform("Registering MCP…") {
                rows = try await Bridge.request("register",["hosts":Array(selected)]).rows("hosts")
                selected.removeAll()
                if m.setup { m.next() }
                m.notice = "Registered. Restart the selected apps to connect."
            }
        }.disabled(selected.isEmpty)
    }
}
struct Sync: View {
    @EnvironmentObject var m: Model
    @State var mode = "on_demand"
    @State var days = 30
    @State var files = false
    @State var folders = [String]()
    @State var extra = ""
    @State var choices = [String]()
    @State var info = Row()
    @State var ready = false
    var body: some View {
        if !m.setup {
            Card {
                HStack {
                    Text(m.health).font(.headline)
                    Spacer()
                    Button("Refresh Inbox") { m.sync("sync-now") }
                    if m.report.flag("paused") { Button("Resume") { m.sync("resume") } }
                    else if m.report.row("settings").text("mode","on_demand") != "on_demand" {
                        Button("Pause") { m.sync("pause") }
                    }
                }
                Hint(m.checked)
                let cache = info.row("cache")
                if !cache.isEmpty {
                    HStack {
                        metric("Messages",cache.int("messages").formatted())
                        metric("Bodies",cache.int("bodies").formatted())
                        metric("Attachments",cache.int("files").formatted())
                        metric("Payload",byteSize(cache.int("payload_bytes")))
                    }
                    DisclosureGroup("Sync details") {
                        Text(m.report.text("display")).font(.callout.monospaced()).textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)
                    }
                }
            }
        }
        Card {
            Text("Background sync").font(.headline)
            ChoiceCards(choices:[
                Choice(id:"on_demand",title:"On demand",detail:"Fetch mail only when you or an agent asks.",symbol:"hand.tap"),
                Choice(id:"inbox",title:"Inbox",detail:"Keep the Inbox current in the background.",symbol:"tray"),
                Choice(id:"extended",title:"Inbox + folders",detail:"Also keep the folders you choose current.",symbol:"folder.badge.plus"),
            ],selection:$mode)
            if mode == "extended" {
                if m.imapProvider == .gmail {
                    Hint("Gmail labels appear as folders. A message with several labels can appear in more than one folder.")
                }
                HStack {
                    Menu("Add folder") {
                        ForEach(choices,id:\.self) { f in Button(f) { add(f) } }
                    }.fixedSize()
                    TextField("Or enter a folder path",text:$extra).textFieldStyle(.roundedBorder).onSubmit { add(extra) }
                    Button("Add") { add(extra) }.disabled(extra.clean.isEmpty)
                }
                ForEach(folders, id:\.self) { f in
                    HStack { Image(systemName:"folder"); Text(f); Spacer()
                        Button("Remove") { folders.removeAll { $0 == f } }.buttonStyle(.link) }
                }
            }
            if mode != "on_demand" {
                Picker("Download history",selection:$days) {
                    ForEach([7,30,90,365,0],id:\.self) { value in
                        Text(value == 0 ? "All available history" : "Last \(value) days").tag(value)
                    }
                }
                if let provider = m.imapProvider {
                    Hint("Baton listens for \(provider.name) Inbox changes and checks for missed notifications. Additional folders refresh about every 90 seconds.")
                }
                Toggle("Cache attachment contents automatically",isOn:$files)
                Hint("Starts a login job that runs even when Baton is closed. Large folders and attachments can use significant storage and network data.")
            } else { Hint("Only fetch mail when requested. Existing cached mail stays available.") }
            Hint("Saving replaces this account’s sync job across all installations. Reducing history does not erase cached mail.")
        }.task {
            let target = m.target
            do {
                info = try await Bridge.request(m.setup ? "status" : "storage",target)
                let config = info.row("settings")
                mode = config.text("mode","on_demand")
                if config["days"] != nil { days = config.int("days") }
                files = config.flag("attachments")
                folders = Array(config.strings("folders").dropFirst())
                choices = try await Bridge.request("folders",target).rows("folders").compactMap {
                    if m.isIMAP && !$0.flag("selectable") { return nil }
                    let name = $0.text("path",$0.text("display_name",$0.text("folder")))
                    return ["inbox","unknown",""].contains(name.lowercased()) ? nil : name
                }
                let defaults: [String]
                switch m.imapProvider {
                case .gmail: defaults = ["sentitems","drafts"]
                case .yahoo: defaults = ["archive","sentitems","drafts"]
                case nil: defaults = ["Archive","Sent Items","Drafts"]
                }
                choices = Array(Set(choices + (m.isIMAP && !choices.isEmpty ? [] : defaults))).sorted()
                ready = true
            } catch { if !Task.isCancelled { m.error = error.localizedDescription } }
        }
        Primary(m.setup ? "Save and continue" : "Apply sync settings") {
            m.perform("Applying sync preferences…") {
                if !extra.clean.isEmpty { add(extra) }
                _ = try await Bridge.request("sync-settings", m.target.adding(["mode":mode,"days":days,"folders":folders,"attachments":files]))
                await m.refresh()
                if m.setup { m.next() } else { m.notice = "Sync preferences saved." }
            }
        }.disabled(!ready)
    }
    func metric(_ label:String, _ value:String) -> some View {
        VStack(alignment:.leading) { Text(value).font(.title3.bold()); Text(label).font(.caption).foregroundStyle(.secondary) }.frame(maxWidth:.infinity,alignment:.leading)
    }
    func add(_ name:String) {
        if !name.clean.isEmpty && !folders.contains(name.clean) { folders.append(name.clean) }
        extra = ""
    }
}
func byteSize(_ size:Int) -> String { ByteCountFormatter.string(fromByteCount:Int64(size), countStyle:.file) }

struct Signatures: View {
    @EnvironmentObject var m: Model
    @State var all = Row()
    @State var slot = "new"
    @State var markdown = ""
    @State var logo = ""
    @State var hosted = ""
    @State var width = 80
    @State var alt = "Logo"
    @State var link = ""
    @State var both = false
    @State var preview = ""
    @State var warning = ""
    @State var ready = false
    @State var clearing = false
    var entry: Row {
        var result:Row = ["markdown":markdown]
        if !logo.isEmpty || !hosted.isEmpty {
            result[logo.isEmpty ? "logo_url" : "logo_png"] = logo.isEmpty ? hosted : logo
            result["logo_alt"] = alt; result["logo_width"] = width
            if !link.clean.isEmpty { result["logo_link"] = link.clean }
        }
        return result
    }
    var body: some View {
        Card {
            Picker("Signature",selection:$slot) { Text("New mail").tag("new"); Text("Replies").tag("reply") }
                .pickerStyle(.segmented).labelsHidden().onChange(of:slot) { load() }
            HStack(alignment:.top, spacing:14) {
                VStack(alignment:.leading) {
                    Text("Markdown").font(.callout.bold())
                    TextEditor(text:$markdown).font(.body.monospaced()).padding(6)
                        .overlay(RoundedRectangle(cornerRadius:8).stroke(.secondary.opacity(0.3)))
                }
                VStack(alignment:.leading) {
                    Text("Preview").font(.callout.bold())
                    if preview.isEmpty { Hint(warning.isEmpty ? "Start typing to preview your signature." : warning) }
                    else { Rich(html:preview).clipShape(RoundedRectangle(cornerRadius:8)) }
                }.frame(maxWidth:.infinity)
            }.frame(height:155)
            Hint("Try **Your Name** and [Website](https://example.org). Keep replies short. Embedded PNG logos work offline.")
            HStack {
                Button("Choose PNG…") { choose() }
                if !logo.isEmpty || !hosted.isEmpty {
                    Text(logo.isEmpty ? "Hosted • preview blocked":"Embedded").font(.caption)
                    Stepper("\(width) px",value:$width,in:1...600)
                    Button("Remove") { logo = ""; hosted = "" }
                }
            }
            if !logo.isEmpty || !hosted.isEmpty {
                TextField("Image description",text:$alt)
                TextField("Logo link (optional)",text:$link)
            }
            Toggle("Apply to both new messages and replies",isOn:$both)
        }.textFieldStyle(.roundedBorder)
        .task {
            do { all = try await Bridge.request("signatures",m.target); load(); ready = true }
            catch { if !Task.isCancelled { m.error = error.localizedDescription } }
        }
        .task(id: try? JSONSerialization.data(withJSONObject:entry,options:.sortedKeys)) {
            preview = ""; warning = ""
            guard !markdown.clean.isEmpty else { return }
            do {
                try await Task.sleep(for:.milliseconds(280))
                let row = try await Bridge.request("preview",["entry":entry])
                if !Task.isCancelled { preview = row.text("html") }
            } catch { if !Task.isCancelled { warning = error.localizedDescription } }
        }
        HStack {
            Primary(m.setup ? "Save and continue" : "Save signature") { save(false) }.disabled(!ready || preview.isEmpty)
            if all[slot] != nil { Button("Clear signature…") { clearing = true } }
        }.confirmationDialog("Clear selected signature defaults?",isPresented:$clearing) {
            Button("Clear", role:.destructive) { save(true) }
        }
    }
    func load() {
        let value = all.row(slot)
        markdown = value.text("markdown"); logo = value.text("logo_png"); hosted = value.text("logo_url")
        link = value.text("logo_link"); alt = value.text("logo_alt","Logo"); width = max(1,value.int("logo_width") == 0 ? 80 : value.int("logo_width"))
        both = false
    }
    func choose() {
        let panel = NSOpenPanel(); panel.allowedContentTypes = [.png]
        if panel.runModal() == .OK, let file = panel.url {
            guard let bytes = try? Data(contentsOf:file,options:.mappedIfSafe), bytes.count <= 256*1024 else {
                m.error = "Choose a PNG logo up to 256 KiB."; return
            }
            logo = bytes.base64EncodedString(); hosted = ""
        }
    }
    func save(_ clear:Bool) {
        var request = m.target.adding(["slot":both ? "both" : slot])
        if !clear { request["entry"] = entry }
        m.perform("Updating defaults…") {
            all = try await Bridge.request("signature",request)
            load()
            if m.setup { m.next() } else { m.notice = "Signature defaults updated." }
        }
    }
}
