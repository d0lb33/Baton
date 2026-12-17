import SwiftUI

struct MailFolder: Identifiable {
    let id, name, path: String
    let count: Int
    let depth: Int
    init?(_ row:Row) {
        guard row["selectable"] as? Bool != false else { return nil }
        let role = row["special_use"] == nil ? row.text("folder") : row.text("special_use")
        if ["drafts","inbox","sentitems"].contains(role) { return nil }
        id = row.text("folder_id", role)
        guard !id.isEmpty else { return nil }
        name = row.text("display_name",role == "unknown" ? "Unsorted" : role.capitalized)
        path = row.text("path",name)
        depth = min(3,max(0,path.components(separatedBy:"/").count - 1))
        count = row.int("messages")
    }
    var icon:String {
        switch name.lowercased() {
        case "archive": return "archivebox"
        case "deleted items", "trash": return "trash"
        case "junk email", "junk": return "exclamationmark.octagon"
        default: return "folder"
        }
    }
}
extension Model {
    var folderTitle:String {
        let names = ["inbox":"Inbox","unread":"Unread in Inbox","drafts":"Drafts","sentitems":"Sent Items",
                     "all":isIMAP ? "All cached mail" : "All Mail","flagged":"Flagged"]
        return names[mailFolder] ?? mailFolders.compactMap(MailFolder.init).first { $0.id == mailFolder }?.name ?? "Folder"
    }
}
struct MailSidebar: View {
    @EnvironmentObject var m:Model
    @State private var filter = ""
    @State private var refreshing = false
    @State private var generation = UUID()
    @State private var colorsAccount = ""
    var directories:[MailFolder] {
        m.mailFolders.compactMap(MailFolder.init).filter { filter.isEmpty || $0.path.localizedCaseInsensitiveContains(filter) }
    }
    @Environment(\.accessibilityReduceMotion) private var systemReduced
    @AppStorage("settingsPage") private var lastSettings = Page.accounts.rawValue
    /// Settings pages replace the folder list, like System Settings, instead of hiding behind a menu.
    private var settingsMode: Bool { ![Page.mail, .reviews].contains(m.page) }
    var body: some View {
        VStack(alignment:.leading,spacing:10) {
            HStack(spacing:9) {
                Mark(size:30)
                Text("Baton").font(.headline)
                if let provider = m.imapProvider { Text(provider.name).font(.caption).foregroundStyle(.secondary) }
            }
                .padding(.horizontal,9).padding(.bottom,6)
            ZStack(alignment:.top) {
                if settingsMode {
                    settingsList.transition(.asymmetric(insertion:.move(edge:.trailing).combined(with:.opacity),
                                                        removal:.move(edge:.trailing).combined(with:.opacity)))
                } else {
                    mailList.transition(.asymmetric(insertion:.move(edge:.leading).combined(with:.opacity),
                                                    removal:.move(edge:.leading).combined(with:.opacity)))
                }
            }.frame(maxHeight:.infinity,alignment:.top).clipped()
            Divider()
            nav("Approvals","checkmark.shield",m.page == .reviews,m.reviews.count) { m.show(.reviews) }
            if !settingsMode {
                Button { m.show(Page(rawValue:lastSettings).flatMap { m.supports($0) ? $0 : nil } ?? .accounts) } label: {
                    HStack(spacing:9) {
                        Image(systemName:"gearshape").frame(width:18).foregroundStyle(Color.tide)
                        Text("Settings")
                        Spacer()
                        if m.update.flag("available") { StatusPill("Update", tint:.orange) }
                    }.padding(.horizontal,8).frame(height:32).contentShape(Rectangle())
                }.buttonStyle(.plain).help("Accounts, access, sync and updates (⌘,)")
            }
            Divider()
            Identity()
        }.padding(.horizontal,12).padding(.top,40).padding(.bottom,14)
            .frame(maxWidth:.infinity,maxHeight:.infinity)
            .animation(systemReduced || m.motionPaused ? nil : .snappy(duration:0.3), value:settingsMode)
            .onChange(of:m.page) { if settingsMode { lastSettings = m.page.rawValue } }
            .task(id:m.label + m.refreshID.uuidString) {
                if !m.identity.isEmpty { await load(false) }
            }
            .onChange(of:m.label) { filter = "" }
            .task(id:m.identity) {
                m.colors = [:]; colorsAccount = ""
                guard !m.identity.isEmpty, !m.isIMAP else { return }
                if let response = try? await Bridge.request("category-colors",m.target), !Task.isCancelled {
                    m.colors = response.row("colors")
                }
            }
    }
    private var settingsList: some View {
        VStack(alignment:.leading,spacing:2) {
            Button { m.openFolder(m.mailFolder) } label: {
                Label("Mail",systemImage:"chevron.left").font(.callout.weight(.medium)).foregroundStyle(Color.tide)
                    .padding(.horizontal,8).frame(height:28).contentShape(Rectangle())
            }.buttonStyle(.plain).keyboardShortcut("[", modifiers:.command).help("Back to mail")
            Text("SETTINGS").font(.caption.bold()).foregroundStyle(.secondary).padding(.horizontal,9).padding(.top,8).padding(.bottom,4)
            ForEach(Page.allCases.filter { ![.mail, .reviews].contains($0) && m.supports($0) }, id:\.self) { page in
                nav(page.rawValue, page.icon, m.page == page, 0) { m.show(page) }
                    .overlay(alignment:.trailing) {
                        if page == .updates && m.update.flag("available") {
                            Circle().fill(.orange).frame(width:7,height:7).padding(.trailing,12)
                        }
                    }
            }
            Spacer(minLength:0)
        }.frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading)
    }
    @ViewBuilder private var mailList: some View {
        VStack(alignment:.leading,spacing:10) {
            if !m.identity.isEmpty {
                VStack(spacing:2) {
                    mailbox("inbox","Inbox","tray",m.report.int("unread"))
                    mailbox("drafts","Drafts","doc.text",m.report.int("drafts"))
                    mailbox("sentitems","Sent Items","paperplane")
                    mailbox("flagged","Flagged","flag")
                    mailbox("all",m.isIMAP ? "All cached mail" : "All Mail","tray.full")
                }
                Divider()
                HStack {
                    Text("FOLDERS").font(.caption.bold()).foregroundStyle(.secondary)
                    Spacer()
                    if refreshing { ProgressView().controlSize(.small) }
                    else {
                        Button { Task { await load(true) } } label: { Image(systemName:"arrow.triangle.2.circlepath") }
                            .buttonStyle(.plain).foregroundStyle(.secondary).help("Refresh folders from the server")
                    }
                }.padding(.horizontal,9)
                HStack {
                    Image(systemName:"magnifyingglass").foregroundStyle(.secondary)
                    TextField("Find folder",text:$filter).textFieldStyle(.plain)
                    if !filter.isEmpty { Button { filter = "" } label: { Image(systemName:"xmark.circle.fill") }.buttonStyle(.plain) }
                }.padding(7).background(.primary.opacity(0.05),in:RoundedRectangle(cornerRadius:7))
                ScrollView {
                    LazyVStack(spacing:1) {
                        ForEach(directories) { f in
                            mailbox(f.id,filter.isEmpty ? f.name : f.path,f.icon,f.count,
                                    depth:filter.isEmpty ? f.depth : 0).help("\(f.path) · \(f.count) cached")
                        }
                        if directories.isEmpty {
                            if filter.isEmpty {
                                Button("Load folders") { Task { await load(true) } }.disabled(refreshing).padding()
                            } else { Text("No matching folders").foregroundStyle(.secondary).padding(.vertical) }
                        }
                    }
                }.frame(maxHeight:.infinity)
            } else {
                VStack(alignment:.leading,spacing:8) {
                    Text("No mailbox connected").font(.callout.weight(.medium))
                    Text("Connect Outlook, Gmail or Yahoo to browse mail here.").font(.caption).foregroundStyle(.secondary)
                    Button("Connect a mailbox…") { m.step = 0; m.setup = true }.controlSize(.small)
                }.padding(9)
                Spacer()
            }
        }.frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading)
    }
    func mailbox(_ key:String, _ title:String, _ icon:String, _ count:Int = 0, depth:Int = 0) -> some View {
        nav(title,icon,m.page == .mail && (key == m.mailFolder || key == "inbox" && m.mailFolder == "unread"),count,depth) {
            m.openFolder(key)
        }
    }
    func nav(_ title:String,_ icon:String,_ active:Bool,_ count:Int,_ depth:Int = 0,_ action:@escaping () -> Void) -> some View {
        Button(action:action) {
            HStack(spacing:9) {
                Image(systemName:icon).frame(width:18).foregroundStyle(icon == "flag" ? Color.orange : Color.tide)
                Text(title).lineLimit(1).truncationMode(.middle).fontWeight(active ? .semibold : .regular)
                Spacer(minLength:1)
                if count > 0 {
                    Text(count.formatted()).monospacedDigit().font(.caption).foregroundStyle(.secondary)
                        .padding(.horizontal,5).padding(.vertical,2).background(.primary.opacity(0.06),in:Capsule())
                }
            }.padding(.leading,CGFloat(depth)*12).padding(.horizontal,8).frame(height:32)
                .background(active ? Color.tide.opacity(0.15) : .clear,in:RoundedRectangle(cornerRadius:8))
                .contentShape(Rectangle())
        }.buttonStyle(.plain)
    }
    func load(_ live:Bool) async {
        let target = m.identity, token = UUID()
        generation = token; refreshing = true
        defer { if generation == token { refreshing = false } }
        do {
            let result = try await Bridge.request("folders",m.target.adding(["live":live]))
            guard !Task.isCancelled, generation == token, m.identity == target else { return }
            m.mailFolders = result.rows("folders")
            // Keyword discovery scans the cache. Avoid repeating it on every worker heartbeat.
            if m.isIMAP, live || (colorsAccount != target && !m.mailFolders.isEmpty),
               let response = try? await Bridge.request("category-colors",m.target),
               !Task.isCancelled, generation == token, m.identity == target {
                colorsAccount = target
                m.colors = response.row("colors")
            }
        } catch {
            if !Task.isCancelled && m.identity == target { m.error = error.localizedDescription }
        }
    }
}
