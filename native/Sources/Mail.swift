import SwiftUI
import WebKit
import PDFKit

/// Render only the passive fragment rebuilt by desktop_review.Preview.
struct Rich: NSViewRepresentable {
    let html: String
    var allowImages = false
    class Guard: NSObject, WKNavigationDelegate {
        var last = ""
        func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                     decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
            decisionHandler(action.request.url?.absoluteString == "about:blank" ? .allow : .cancel)
        }
    }
    func makeCoordinator() -> Guard { Guard() }
    func makeNSView(context: Context) -> WKWebView {
        let config = WKWebViewConfiguration()
        config.websiteDataStore = .nonPersistent()
        config.defaultWebpagePreferences.allowsContentJavaScript = false
        config.preferences.javaScriptCanOpenWindowsAutomatically = false
        let web = WKWebView(frame:.zero,configuration:config)
        web.navigationDelegate = context.coordinator
        return web
    }
    func updateNSView(_ web:NSViewType,context:Context) {
        guard context.coordinator.last != html else { return }
        context.coordinator.last = html
        web.loadHTMLString("""
        <!doctype html><html><head><meta name="referrer" content="no-referrer">
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data: \(allowImages ? "https:" : ""); style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
        <style>body{font:15px -apple-system,Arial;color:#18202a;background:white;overflow-wrap:anywhere;margin:16px}
        pre{white-space:pre-wrap}img{max-width:100%}table{max-width:100%}a{color:#075dac}</style>
        </head><body>\(html)</body></html>
        """,baseURL:nil)
    }
}
private let preciseDates: ISO8601DateFormatter = {
    let f = ISO8601DateFormatter(); f.formatOptions = [.withInternetDateTime,.withFractionalSeconds]; return f
}()
private let plainDates = ISO8601DateFormatter()
/// The time a row was received, sent or (for drafts) last edited.
func mailMoment(_ row:Row) -> (date:Date?, raw:String) {
    let fallback = row.text("received",row.text("sent",row.text("created")))
    let value = row.draftMail ? row.text("modified",fallback) : fallback
    return (preciseDates.date(from:value) ?? plainDates.date(from:value), value)
}
func mailDate(_ row:Row) -> String {
    let moment = mailMoment(row)
    guard let date = moment.date else { return String(moment.raw.prefix(10)) }
    return date.formatted(date:.abbreviated,time:.shortened)
}
/// "11:23 AM", "Yesterday", "Tuesday", "Dec 3" or a short date, like Mail's message list.
func mailShortDate(_ row:Row) -> String {
    let moment = mailMoment(row)
    guard let date = moment.date else { return String(moment.raw.prefix(10)) }
    return MailDate.short(date)
}
extension Dictionary where Key == String, Value == Any {
    var draftMail:Bool { flag("is_draft") || text("folder") == "drafts" }
    var correspondent:String {
        if draftMail || text("folder") == "sentitems" {
            if let address = strings("to").first {
                return "To: " + row("recipient_names").row("to").text(address,address)
            }
            return draftMail ? "Draft" : "Sent message"
        }
        return text("from_name",text("from","No sender"))
    }
}

struct Categories: View {
    @EnvironmentObject var m:Model
    let labels:[String]
    var compact = false
    func color(_ name:String) -> Color {
        let value = m.colors.text(name)
        let base:Color
        switch value.replacingOccurrences(of:"dark-",with:"") {
        case "red": base = .red
        case "green","olive": base = .green
        case "orange": base = .orange
        case "yellow": base = .yellow
        case "blue": base = .blue
        case "purple": base = .purple
        case "brown": base = .brown
        case "teal": base = .teal
        case "cranberry": base = .pink
        case "steel": base = .indigo
        default: base = .gray
        }
        return value.hasPrefix("dark-") ? Color(nsColor:NSColor(base).blended(withFraction:0.25,of:.black) ?? NSColor(base)) : base
    }
    var body:some View {
        HStack(spacing:5) {
            ForEach(labels.indices.prefix(compact ? 2 : labels.count),id:\.self) { i in
                let c = color(labels[i])
                HStack(spacing:4) {
                    Circle().fill(c).frame(width:7,height:7)
                    Text(labels[i]).lineLimit(1)
                }.font(.caption.weight(.medium)).padding(.vertical,3).padding(.horizontal,7)
                    .background(c.opacity(0.13),in:RoundedRectangle(cornerRadius:5))
            }
            if compact && labels.count > 2 { Text("+\(labels.count - 2)").font(.caption) }
        }.help(labels.joined(separator:", "))
    }
}
struct MessageCell:View {
    let row:Row
    var unread:Bool { !row.draftMail && row["is_read"] as? Bool == false }
    var body:some View {
        HStack(alignment:.top,spacing:8) {
            Circle().fill(unread ? Color.tide : .clear).frame(width:7,height:7).padding(.top,13)
                .accessibilityHidden(!unread).accessibilityLabel("Unread")
            Group {
                if row.draftMail { IconTile(symbol:"doc.text", size:30) }
                else { Avatar(name:row.correspondent, size:30) }
            }.padding(.top,2)
            VStack(alignment:.leading,spacing:3) {
                HStack(alignment:.firstTextBaseline,spacing:6) {
                    Text(row.correspondent).fontWeight(unread ? .semibold : .medium).lineLimit(1)
                    Spacer(minLength:4)
                    Text(mailShortDate(row)).font(.caption).monospacedDigit()
                        .foregroundStyle(unread ? Color.tide : .secondary).help(mailDate(row))
                }
                HStack(spacing:5) {
                    Text(row.text("subject","(No subject)")).font(.callout).fontWeight(unread ? .semibold : .regular).lineLimit(1)
                    Spacer(minLength:2)
                    Group {
                        if row.flag("is_replied") { Image(systemName:"arrowshape.turn.up.left").accessibilityLabel("Replied") }
                        if row.flag("has_attachments") { Image(systemName:"paperclip").accessibilityLabel("Attachment") }
                        if row.flag("is_flagged") { Image(systemName:"flag.fill").foregroundStyle(.orange).accessibilityLabel("Flagged") }
                    }.font(.caption).foregroundStyle(.secondary)
                }
                if !row.text("preview").isEmpty {
                    Text(row.text("preview")).font(.callout).foregroundStyle(.secondary).lineLimit(2)
                }
                if !row.strings("categories").isEmpty { Categories(labels:row.strings("categories"),compact:true).padding(.top,2) }
            }
        }.padding(.vertical,9).padding(.trailing,8).frame(maxWidth:.infinity,alignment:.leading)
            .contentShape(Rectangle())
    }
}
struct MailView: View {
    @EnvironmentObject var m: Model
    let folder:String
    @State private var messages = [Row]()
    @State private var query = ""
    @State private var unread:Bool
    @State private var offset = 0
    @State private var more = false
    @State private var selection: Int?
    @State private var loading = true
    @State private var refreshing = false
    @State private var problem = ""
    @State private var syncProblem = ""
    @State private var window:[Int]?
    @State private var cachedDrafts = false
    @State private var revision = UUID()
    @FocusState var searching:Bool
    init(folder:String) {
        self.folder = folder
        _unread = State(initialValue:folder == "unread")
    }
    var scope:String {
        switch folder {
        case "flagged": return "all"
        case "unread": return "inbox"
        default: return folder
        }
    }
    var canSync:Bool { scope != "all" && scope != "unknown" }
    var queryKey: String { "\(query)|\(unread)|\(offset)|\(m.refreshID)|\(revision)" }
    var body: some View {
        VStack(spacing:0) {
            HStack(spacing:12) {
                Text(folder == "unread" && !unread ? "Inbox" : m.folderTitle).font(.title2.bold()).lineLimit(1)
                if refreshing { ProgressView().controlSize(.small) }
                Spacer()
                HStack {
                    Image(systemName:"magnifyingglass").foregroundStyle(.secondary)
                    TextField("Search cached mail",text:$query).textFieldStyle(.plain).focused($searching)
                    if !query.isEmpty { Button { query = "" } label: {Image(systemName:"xmark.circle.fill")}.buttonStyle(.plain) }
                }.padding(8).frame(minWidth:146,maxWidth:310).background(.primary.opacity(0.06),in:RoundedRectangle(cornerRadius:9))
                Button { Task { await refreshFolder() } } label: { Image(systemName:"arrow.clockwise") }
                    .disabled(refreshing || !m.busy.isEmpty).help(canSync ? "Sync recent mail in this folder" : "Refresh cached results")
                Button { m.composer = Composition(target:m.target) } label: { Label("Compose",systemImage:"square.and.pencil") }
                    .buttonStyle(.borderedProminent).keyboardShortcut("n").controlSize(.large)
            }.padding(.horizontal,18).padding(.vertical,12)
            Divider()
            GeometryReader { proxy in
                HStack(spacing:0) {
                    messageList.frame(width:min(435,max(286,proxy.size.width * 0.36)),height:proxy.size.height)
                    Divider()
                    Group {
                        if let selection {
                            Reader(local:selection) { row, changed in
                                if changed && row.int("local_id") != selection && self.selection == selection {
                                    self.selection = nil
                                }
                                update(row,changed)
                            }.id(selection)
                        } else {
                            ContentUnavailableView(folder == "drafts" ? "Select a draft" : "Select a message",
                               systemImage:folder == "drafts" ? "doc.text" : "envelope.open",
                               description:Text(folder == "drafts" ? "Review, edit or send a draft from here." : "Opening mail leaves its read status unchanged."))
                        }
                    }.frame(maxWidth:.infinity,maxHeight:.infinity)
                }.frame(width:proxy.size.width,height:proxy.size.height,alignment:.leading)
            }.background(Color.paper)
        }
        .onChange(of:query) { reset() }.onChange(of:unread) { reset() }
        .onChange(of:cachedDrafts) { reset() }
        .onChange(of:m.focusSearch,initial:true) { if m.focusSearch { searching = true; m.focusSearch = false } }
        .task {
            if canSync && (scope != "inbox" || m.report.row("worker").flag("running") == false) {
                await refreshFolder()
            }
        }
        .task(id:queryKey) { await search() }
    }
    var messageList:some View {
        VStack(spacing:0) {
            HStack {
                if folder == "drafts" && window != nil {
                    Picker("Drafts",selection:$cachedDrafts) {
                        Text("Recent").tag(false); Text("Cached").tag(true)
                    }.labelsHidden().pickerStyle(.segmented).help("Recent shows the latest drafts from the server. Cached includes older local copies.")
                } else if folder == "drafts" {
                    Text(refreshing ? "Checking drafts…" : "Cached drafts").foregroundStyle(.secondary)
                    Spacer()
                } else {
                    Text("Cached mail").foregroundStyle(.secondary).font(.callout)
                    Spacer()
                    Toggle(isOn:$unread) { Label("Unread",systemImage:"line.3.horizontal.decrease.circle") }.toggleStyle(.button)
                }
            }.padding(12)
            Divider()
            if !syncProblem.isEmpty { Text(syncProblem).font(.caption).foregroundStyle(.orange).padding(10) }
            if !problem.isEmpty { Hint(problem).padding(); Spacer() }
            else if messages.isEmpty {
                ContentUnavailableView(loading || refreshing ? "Loading…" : folder == "drafts" ? "No drafts" : "No messages",
                    systemImage:"tray", description:Text(emptyText))
            } else {
                List(selection:$selection) {
                    ForEach(messages.indices,id:\.self) { i in
                        let row = messages[i]
                        MessageCell(row:row)
                            .tag(row.int("local_id")).listRowInsets(EdgeInsets(top:0,leading:4,bottom:0,trailing:4))
                    }
                }.listStyle(.inset).scrollContentBackground(.hidden).id(offset)
            }
            Divider()
            HStack {
                Button { offset -= 50 } label: { Image(systemName:"chevron.left") }.disabled(offset == 0 || loading).help("Previous page")
                Spacer()
                if loading { ProgressView().controlSize(.small) }
                else { Text(messages.isEmpty ? "0 messages" : "\(offset+1)–\(offset+messages.count)").font(.caption) }
                Spacer()
                Button { offset += 50 } label: { Image(systemName:"chevron.right") }.disabled(!more || loading).help("Next page")
            }.padding(10)
        }
    }
    var emptyText:String {
        if loading || refreshing { return "" }
        if !query.isEmpty || unread { return "Try another search or filter." }
        if folder == "drafts" { return "Compose a message to save a new draft." }
        if folder == "flagged" { return "Flags appear as messages are refreshed." }
        return "Refresh this folder or adjust Sync & storage."
    }
    func reset() { offset = 0; selection = nil; more = false; messages = []; revision = UUID() }
    func refreshFolder() async {
        guard !refreshing else { return }
        refreshing = true; syncProblem = ""
        defer { refreshing = false }
        let target = m.target, navigation = m.mailNavigation
        if canSync {
            do {
                let page = try await Bridge.request("refresh-folder",target.adding(["folder":scope]))
                guard !Task.isCancelled, navigation == m.mailNavigation else { return }
                if folder == "drafts" {
                    window = page["ids"] as? [Int]
                    if let reveal = m.revealDraft, window?.contains(reveal) == false { cachedDrafts = true }
                }
            } catch {
                guard !Task.isCancelled else { return }
                window = nil
                syncProblem = "Showing cached mail. " + error.localizedDescription
            }
        }
        revision = UUID()
        await m.refresh()
    }
    func search() async {
        loading = true; problem = ""
        defer { if !Task.isCancelled { loading = false } }
        do {
            try await Task.sleep(for:.milliseconds(180))
            var args = m.target.adding(["folder":scope,"query":query,"unread":unread,"offset":offset,"flagged":folder == "flagged"])
            if let window, !cachedDrafts { args["window"] = window }
            let result = try await Bridge.request("search",args)
            guard !Task.isCancelled else { return }
            messages = result.rows("messages"); more = result.flag("more")
            if messages.isEmpty && offset > 0 { offset -= 50; return }
            if !messages.contains(where:{$0.int("local_id") == selection}) { selection = nil }
            if let reveal = m.revealDraft, messages.contains(where:{$0.int("local_id") == reveal}) {
                selection = reveal; m.revealDraft = nil
            }
            #if DEBUG
            if CommandLine.arguments.contains("--snapshot") { selection = 4 }
            #endif
        } catch { if !Task.isCancelled { problem = error.localizedDescription } }
    }
    func update(_ row:Row, _ changed:Bool) {
        if let i = messages.firstIndex(where:{ $0.int("local_id") == row.int("local_id") }) {
            for key in ["is_read","is_flagged","categories","to","recipient_names","is_draft","subject","has_attachments"] {
                if let v = row[key] { messages[i][key] = v }
            }
        }
        if changed || (folder == "drafts" && !row.draftMail) || (folder == "flagged" && row["is_flagged"] as? Bool == false) {
            revision = UUID()
        }
    }
}
struct Reader: View {
    @EnvironmentObject var m:Model
    let local:Int
    let onChange:(Row,Bool) -> Void
    @State private var row = Row()
    @State private var loading = true
    @State private var live = false
    @State private var notice = ""
    @State private var file:Attachment?
    @State private var plain = false
    @State private var recipients = false
    @State private var allowImages = false
    @State private var askImages = false
    @State private var askKeyword = false
    @State private var keyword = ""
    var draft:Bool { row.draftMail }
    var editable:Bool { live && draft && !row.text("draft_revision").isEmpty }
    var audience:Bool { ["to","cc","bcc"].contains { !row.strings($0).isEmpty } }
    var body:some View {
        VStack(alignment:.leading,spacing:11) {
            HStack {
                if draft {
                    Label("Draft",systemImage:"doc.text").foregroundStyle(Color.tide).bold()
                    Spacer()
                    Button("Edit…") {
                        m.edit = Edit(row:row.adding(m.target).adding(["revision":row.text("draft_revision"),"manual":true]))
                    }.disabled(!editable)
                    Button { action("send",["revision":row.text("draft_revision")]) } label: {
                        Label("Review & send…",systemImage:"paperplane.fill")
                    }.buttonStyle(.borderedProminent).disabled(!editable || !audience)
                } else if !row.isEmpty {
                    ControlGroup {
                        Button { reply(false) } label: { Label("Reply",systemImage:"arrowshape.turn.up.left") }.help("Reply")
                        Button { reply(true) } label: { Label("Reply all",systemImage:"arrowshape.turn.up.left.2") }.help("Reply all")
                    }.fixedSize()
                    Spacer()
                    HStack(spacing:14) { messageActions }.buttonStyle(.borderless).font(.body)
                } else { Spacer() }
                if loading { ProgressView().controlSize(.small) }
                Button { Task { await read(false) } } label: { Image(systemName:"arrow.clockwise") }
                    .buttonStyle(.borderless).help("Reload message from the server")
            }.disabled(loading || !m.busy.isEmpty)
            if !row.isEmpty {
                Text(row.text("subject","(No subject)")).font(.title2.bold()).textSelection(.enabled).lineLimit(3).padding(.top,4)
                HStack(alignment:.center,spacing:10) {
                    if draft { IconTile(symbol:"doc.text", size:36) } else { Avatar(name:sender, size:36) }
                    VStack(alignment:.leading,spacing:2) {
                        Text(draft ? (audience ? row.correspondent : "No recipients") : sender)
                            .fontWeight(.semibold).textSelection(.enabled).lineLimit(1)
                        if !draft && !row.text("from").isEmpty && row.text("from") != sender {
                            Text(row.text("from")).font(.caption).foregroundStyle(.secondary).textSelection(.enabled).lineLimit(1)
                        }
                    }
                    Spacer()
                    Text(mailDate(row)).font(.caption).foregroundStyle(.secondary)
                }
                if audience || !row.text("from").isEmpty || !row.strings("reply_to").isEmpty {
                    DisclosureGroup("Addresses",isExpanded:$recipients) {
                        ScrollView {
                            VStack(alignment:.leading,spacing:4) {
                                if !row.text("from").isEmpty { Text("From: " + row.text("from")) }
                                ForEach(["to","cc","bcc","reply_to"],id:\.self) { key in
                                    if !row.strings(key).isEmpty {
                                        Text(key.uppercased() + "  " + row.strings(key).joined(separator:", "))
                                    }
                                }
                            }.textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)
                        }.frame(height:84)
                    }.fixedSize(horizontal:false,vertical:true)
                }
                if !row.strings("categories").isEmpty {
                    ScrollView(.horizontal) { Categories(labels:row.strings("categories")) }.fixedSize(horizontal:false,vertical:true)
                }
                if !row.rows("attachments").isEmpty {
                    ScrollView(.horizontal) {
                        HStack {
                            ForEach(row.rows("attachments").indices,id:\.self) { i in
                                let f = row.rows("attachments")[i]
                                Button { Task { await open(f) } } label: {
                                    Label(f.text("name","File"),systemImage:f.flag("cached") ? "paperclip":"icloud.and.arrow.down")
                                }.disabled(loading).help(f.flag("cached") ? "Preview or save" : "Download and preview")
                            }
                        }
                    }.fixedSize(horizontal:false,vertical:true)
                }
            }
            if draft && live && !audience { Hint("Add a recipient in \(m.imapProvider?.name ?? "Outlook") before sending this draft.") }
            if !notice.isEmpty { Text(notice).foregroundStyle(.secondary).font(.callout).textSelection(.enabled) }
            Divider()
            if row.flag("truncated") || row.flag("partial") { Hint("This copy may be incomplete.") }
            if !plain && row.int("remote_count") > 0 && !allowImages {
                Button("Load remote images…") { askImages = true }
                    .confirmationDialog("Load remote images for this message?",isPresented:$askImages) {
                        Button("Load images") { allowImages = true }
                        Button("Cancel",role:.cancel) {}
                    } message: { Text("Image hosts may learn your IP address and that you opened this email.") }
            }
            BodyPane(row:row,plain:$plain,allowImages:allowImages)
        }.padding(18).frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading)
            .task { await read(true) }.sheet(item:$file) { item in FileView(file:item) }
    }
    @ViewBuilder var messageActions:some View {
        if live && row["categories"] is [String] { categoryMenu }
        if let read = row["is_read"] as? Bool {
            Button { action("mark",["is_read":!read]) } label: { Image(systemName:read ? "envelope.badge" : "envelope.open") }
                .help(read ? "Mark unread" : "Mark read")
        }
        if let flag = row["is_flagged"] as? Bool {
            Button { action("flag",["flagged":!flag]) } label: {
                Image(systemName:flag ? "flag.fill":"flag").foregroundStyle(flag ? Color.orange : .secondary)
            }.help(flag ? "Clear flag" : "Flag message")
        } else {
            Button { action("flag",["flagged":true]) } label: { Image(systemName:"flag.badge.ellipsis") }
                .help("Flag message (current flag unknown)")
        }
    }
    var sender:String { row.text("from_name",row.text("from","No sender")) }
    @ViewBuilder var categoryMenu:some View {
        let assigned = row.strings("categories")
        let names = Set(m.colors.keys).union(assigned).sorted()
        if !names.isEmpty || m.imapProvider == .yahoo {
            Menu {
                ForEach(names,id:\.self) { name in
                    Button { action("category",["category":name,"add":!assigned.contains(name)]) } label: {
                        Label(name,systemImage:assigned.contains(name) ? "checkmark" : "tag")
                    }
                }
                if m.imapProvider == .yahoo {
                    if !names.isEmpty { Divider() }
                    Button("Add keyword…") { keyword = ""; askKeyword = true }
                }
            } label: { Image(systemName:"tag") }.menuIndicator(.hidden).fixedSize()
                .help(m.imapProvider == .gmail ? "Change labels" : m.isIMAP ? "Change keywords" : "Change categories")
                .alert("Add keyword",isPresented:$askKeyword) {
                    TextField("Keyword",text:$keyword)
                    Button("Cancel",role:.cancel) {}
                    Button("Add") { action("category",["category":keyword.clean,"add":true]) }
                        .disabled(keyword.clean.range(of:"^[A-Za-z][A-Za-z0-9_.-]{0,63}$",options:.regularExpression) == nil)
                } message: { Text("Start with a letter. Use up to 64 letters, numbers, periods, hyphens or underscores.") }
        }
    }
    func reply(_ all:Bool) { m.composer = Composition(target:m.target,parent:local,replyAll:all) }
    func read(_ cached:Bool) async {
        loading = true; notice = ""; live = false; allowImages = false
        let args = m.target.adding(["local_id":local])
        defer { loading = false }
        if cached {
            if let cachedRow = try? await Bridge.request("read",args), !Task.isCancelled { row = cachedRow }
            try? await Task.sleep(for:.milliseconds(180))
        }
        guard !Task.isCancelled else { return }
        do {
            let fresh = try await Bridge.request("fetch",args)
            guard !Task.isCancelled else { return }
            row = fresh; live = true
            onChange(fresh,false)
        } catch {
            notice = (row.isEmpty ? "" : "Showing cached copy. ") + error.localizedDescription
        }
    }
    func action(_ op:String, _ values:Row) {
        let args = m.target.adding(["local_id":local]).adding(values)
        m.perform(op == "send" ? "Waiting for your approval in Approvals…" : "Updating message…") {
            let result = try await Bridge.request(op,args)
            guard args.text("identity") == m.identity else { return }
            if op == "send" {
                if m.page == .reviews { m.page = .mail }
                switch result.text("outcome") {
                case "sent_copy_confirmed": m.notice = "Sent. Verified in Sent Items."
                case "smtp_accepted":
                    m.notice = result.flag("draft_removed") ? "Mail server accepted your message." :
                        "Mail server accepted your message. The draft may still appear in Drafts. Do not send it again."
                default: throw Problem("Check Sent Items before trying again.")
                }
                live = false
                m.refreshID = UUID()
            } else {
                if op == "category", m.isIMAP, values.flag("add") {
                    m.colors[values.text("category")] = "gray"
                }
                if result.int("local_id") > 0 && result.int("local_id") != local {
                    live = false
                    m.refreshID = UUID()
                    m.notice = "Message updated. Select its new copy to continue."
                }
                row = row.adding(result)
                onChange(row,true)
            }
            await m.refresh()
        }
    }
    func open(_ f:Row) async {
        loading = true; notice = ""
        defer { loading = false }
        do {
            let data = try await Bridge.request("file",m.target.adding(["local_id":local,"file":f.text("id"),"fetch":!f.flag("cached")]))
            guard let bytes = Data(base64Encoded:data.text("bytes")) else { throw Problem("Invalid attachment.") }
            file = Attachment(name:f.text("name","Attachment"),data:bytes)
        } catch { notice = error.localizedDescription }
    }
}
struct BodyPane: View {
    let row: Row
    @Binding var plain: Bool
    var allowImages = false
    var blocked:Int { row.int("blocked") - (allowImages ? row.int("remote_count") : 0) }
    var body: some View {
        if !row.text("html").isEmpty {
            HStack {
                Picker("View",selection:$plain) { Text("Formatted").tag(false); Text("Text").tag(true) }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
                if blocked > 0 { Text("\(blocked) blocked").foregroundStyle(.secondary).font(.caption) }
            }
        }
        if plain || row.text("html").isEmpty {
            ScrollView {
                Text(row.text("body",row.text("preview"))).font(.system(size:15)).lineSpacing(4).textSelection(.enabled)
                    .frame(maxWidth:.infinity,alignment:.leading)
            }.frame(maxWidth:.infinity,maxHeight:.infinity)
        } else { Rich(html:allowImages ? row.text("image_html",row.text("html")) : row.text("html"),allowImages:allowImages).id(allowImages).frame(maxWidth:.infinity,maxHeight:.infinity) }
    }
}
struct Attachment: Identifiable {
    let id = UUID()
    let name:String
    let data:Data
}
struct PDF: NSViewRepresentable {
    let data:Data
    func makeNSView(context:Context) -> PDFView {
        let view = PDFView()
        view.document = PDFDocument(data:data); view.autoScales = true
        return view
    }
    func updateNSView(_ nsView:PDFView, context:Context) {}
}
struct FileView: View {
    @Environment(\.dismiss) var dismiss
    @State var error = ""
    let file:Attachment
    var body: some View {
        VStack {
            HStack {
                Text(file.name).lineLimit(1).bold()
                Text(byteSize(file.data.count))
                Spacer()
                Button("Save as…") {
                    let panel = NSSavePanel()
                    panel.nameFieldStringValue = (file.name as NSString).lastPathComponent
                    if panel.runModal() == .OK, let url = panel.url {
                        do {
                            try file.data.write(to:url,options:.atomic)
                            let target = url as NSURL
                            try target.setResourceValue(["LSQuarantineType":"LSQuarantineTypeEmailAttachment","LSQuarantineAgentName":"Baton"], forKey:.quarantinePropertiesKey)
                        } catch { self.error = error.localizedDescription }
                    }
                }
                Button("Done") { dismiss() }
            }
            if !error.isEmpty { Hint(error) }
            if file.data.starts(with:Data("%PDF-".utf8)) { PDF(data:file.data) }
            else if let image = NSImage(data:file.data) { Image(nsImage:image).resizable().scaledToFit() }
            else if file.data.count < 524288, let string = String(data:file.data,encoding:.utf8) {
                ScrollView { Text(string).textSelection(.enabled) }
            } else { ContentUnavailableView("Preview unavailable",systemImage:"doc") }
        }.padding().frame(width:720,height:540)
    }
}
