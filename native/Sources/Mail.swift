import SwiftUI
import WebKit
import PDFKit

/// Render only the passive fragment rebuilt by desktop_review.Preview.
struct Rich: NSViewRepresentable {
    let html: String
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
        <!doctype html><html><head>
        <meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
        <style>body{font:15px -apple-system,Arial;color:#18202a;background:white;overflow-wrap:anywhere;margin:16px}
        pre{white-space:pre-wrap}img{max-width:100%}table{max-width:100%}a{color:#075dac}</style>
        </head><body>\(html)</body></html>
        """,baseURL:nil)
    }
}
func mailDate(_ row:Row) -> String {
    let value = row.text("received",row.text("sent",row.text("created")))
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime,.withFractionalSeconds]
    guard let date = formatter.date(from:value) ?? ISO8601DateFormatter().date(from:value) else { return String(value.prefix(10)) }
    return date.formatted(date:.abbreviated,time:.shortened)
}
struct MailView: View {
    @EnvironmentObject var m: Model
    @State var folders = [Row]()
    @State var messages = [Row]()
    @State var folder = "all"
    @State var query = ""
    @State var unread = false
    @State var offset = 0
    @State var more = false
    @State var selection: Int?
    @State var loading = false
    @State var error = ""
    @FocusState var searching:Bool
    init(shortcut:Model.MailShortcut) {
        _folder = State(initialValue:(shortcut == .unread || shortcut == .inbox) ? "inbox" : shortcut == .drafts ? "drafts" : "all")
        _unread = State(initialValue:shortcut == .unread)
    }
    private func pickerValue(_ row: Row) -> String {
        if m.isIMAP && ["inbox","drafts"].contains(row.text("special_use")) { return row.text("special_use") }
        return row.text("folder_id", row.text("folder"))
    }
    var queryKey: String { "\(folder)|\(query)|\(unread)|\(offset)|\(m.refreshID)" }
    var body: some View {
        VStack(spacing:0) {
            HStack(spacing:14) {
                Text("Cached mail").font(.title2.bold())
                if let provider = m.imapProvider { Label(provider.name,systemImage:"envelope").font(.caption).foregroundStyle(.secondary) }
                Spacer()
                HStack {
                    Image(systemName:"magnifyingglass").foregroundStyle(.secondary)
                    TextField("Search cached mail",text:$query).textFieldStyle(.plain).focused($searching)
                    if !query.isEmpty { Button { query = "" } label: {Image(systemName:"xmark.circle.fill")}.buttonStyle(.plain) }
                }.padding(9).frame(maxWidth:340).background(.primary.opacity(0.06),in:RoundedRectangle(cornerRadius:10))
                Button { m.sync("sync-now") } label: {
                    if m.isIMAP { Label("Refresh Inbox",systemImage:"arrow.clockwise") }
                    else { Image(systemName:"arrow.clockwise") }
                }.disabled(!m.busy.isEmpty).help(m.isIMAP ? "Cache the 20 latest Inbox summaries" : "Sync Inbox now")
            }.padding(.horizontal,20).padding(.bottom,14)
            Divider()
            HStack(spacing:0) {
                VStack(spacing:0) {
                    HStack {
                        Picker("Folder",selection:$folder) {
                            Text("All folders").tag("all")
                            if ["inbox","drafts"].contains(folder) &&
                               !folders.contains(where: { pickerValue($0) == folder }) {
                                Text(folder.capitalized).tag(folder)
                            }
                            ForEach(folders.indices,id:\.self) { i in
                                let f = folders[i]
                                let name = f.text("path",f.text("display_name",f.text("folder").capitalized))
                                Text("\(name) (\(f.int("messages")))").tag(pickerValue(f))
                                    .disabled(m.isIMAP && !f.flag("selectable"))
                            }
                        }.labelsHidden()
                        Toggle("Unread",isOn:$unread).toggleStyle(.button)
                    }.padding(12)
                    Divider()
                    if !error.isEmpty { Hint(error).padding(); Spacer() }
                    else if messages.isEmpty {
                        ContentUnavailableView(loading ? "Searching…" : "No cached mail",systemImage:"tray",
                            description:Text(!query.isEmpty ? "Try another term or folder." : m.isIMAP
                                ? "Refresh Inbox to cache the latest 20 summaries on this Mac."
                                : "Sync Inbox or adjust the history window in Sync & storage."))
                    } else {
                        List(selection:$selection) {
                            ForEach(messages.indices,id:\.self) { i in
                                let row = messages[i]
                                VStack(alignment:.leading,spacing:5) {
                                    HStack {
                                        if row["is_read"] as? Bool == false { Circle().fill(Color.tide).frame(width:7,height:7) }
                                        Text(row.text("from_name",row.text("from",row.flag("is_draft") ? "Draft" : "No sender"))).font(.headline).lineLimit(1)
                                        Spacer()
                                        if row.flag("has_attachments") { Image(systemName:"paperclip") }
                                    }
                                    Text(row.text("subject","(No subject)")).lineLimit(2)
                                    Text(row.text("preview")).lineLimit(2).foregroundStyle(.secondary).font(.callout)
                                    Text(mailDate(row)).font(.caption).foregroundStyle(.secondary)
                                }.padding(.vertical,7).tag(row.int("local_id"))
                            }
                        }.listStyle(.inset)
                    }
                    Divider()
                    HStack {
                        Button { offset = max(0,offset-50) } label: {Image(systemName:"chevron.left")}.disabled(offset == 0 || loading)
                        Spacer()
                        if loading { ProgressView().controlSize(.small) }
                        else { Text(messages.isEmpty ? "0 messages" : "\(offset+1)–\(offset+messages.count)").font(.caption) }
                        Spacer()
                        Button { offset += 50 } label: {Image(systemName:"chevron.right")}.disabled(!more || loading)
                    }.padding(10)
                }.frame(width:305)
                Divider()
                if let selection { Reader(local:selection).id(selection) }
                else {
                    ContentUnavailableView("Select a message",systemImage:"envelope.open",
                       description:Text("Browsing here leaves read status unchanged."))
                }
            }.background(Color.paper)
        }
        .onChange(of:folder) { reset() }.onChange(of:query) { reset() }.onChange(of:unread) { reset() }
        .onChange(of:m.focusSearch,initial:true) { if m.focusSearch { searching = true; m.focusSearch = false } }
        .task(id:m.refreshID) {
            do {
                let result = try await Bridge.request("folders",m.target)
                if !Task.isCancelled { folders = result.rows("folders") }
            } catch { if !Task.isCancelled { self.error = error.localizedDescription } }
        }
        .task(id:queryKey) {
            loading = true; error = ""
            do {
                try await Task.sleep(for:.milliseconds(220))
                let result = try await Bridge.request("search",m.target.adding(["folder":folder,"query":query,"unread":unread,"offset":offset]))
                guard !Task.isCancelled else { return }
                messages = result.rows("messages"); more = result.flag("more")
                if !messages.contains(where:{$0.int("local_id") == selection}) { selection = nil }
                #if DEBUG
                if CommandLine.arguments.contains("--snapshot") { selection = 4 }
                #endif
            } catch { if !Task.isCancelled { self.error = error.localizedDescription } }
            if !Task.isCancelled { loading = false }
        }
    }
    func reset() { offset = 0; selection = nil; more = false; messages = [] }
}
struct Reader: View {
    @EnvironmentObject var m: Model
    let local:Int
    @State var row = Row()
    @State var loading = false
    @State var notice = ""
    @State var file: Attachment?
    @State var plain = false
    private var hasBody: Bool { row["body"] is String }
    private var action: String {
        if !hasBody { return "Fetch message" }
        return row.text("html").isEmpty ? "Load formatted copy" : "Refresh"
    }
    var body: some View {
        VStack(alignment:.leading,spacing:12) {
            Text(row.text("subject","(No subject)")).font(.title2.bold()).textSelection(.enabled).lineLimit(3)
            if !row.text("from_name").isEmpty { Text(row.text("from_name")).bold() }
            Text(row.text("from")).textSelection(.enabled).lineLimit(1)
            if m.imapProvider == .gmail && !row.strings("categories").isEmpty {
                Label(row.strings("categories").joined(separator:" · "),systemImage:"tag")
                    .font(.callout).foregroundStyle(.secondary).textSelection(.enabled).lineLimit(2)
            }
            if ["to","cc","bcc","reply_to"].contains(where:{ !row.strings($0).isEmpty }) {
                DisclosureGroup("Recipients") {
                    ForEach(["to","cc","bcc","reply_to"],id:\.self) { key in
                        if !row.strings(key).isEmpty {
                            Text(key.uppercased() + "  " + row.strings(key).joined(separator:", ")).textSelection(.enabled).lineLimit(3)
                        }
                    }
                }.fixedSize(horizontal:false,vertical:true)
            }
            HStack {
                Text(mailDate(row)).font(.caption).foregroundStyle(.secondary)
                Spacer()
                if loading { ProgressView().controlSize(.small) }
                Button(action) { Task { await read(true) } }.disabled(loading)
            }
            if !row.rows("attachments").isEmpty {
                ScrollView(.horizontal) {
                    HStack {
                        ForEach(row.rows("attachments").indices,id:\.self) { i in
                            let f = row.rows("attachments")[i]
                            Button {
                                Task { await open(f) }
                            } label: { Label(f.text("name","File"),systemImage:f.flag("cached") ? "paperclip":"icloud.and.arrow.down") }
                                .disabled(loading).help(f.flag("cached") ? "Preview or save" : "Download and preview")
                        }
                    }
                }.fixedSize(horizontal:false, vertical:true)
            }
            if !notice.isEmpty { Hint(notice) }
            Divider()
            if row.flag("truncated") || row.flag("partial") { Hint("This copy may be incomplete.") }
            if !hasBody { Hint("Only a summary is cached. Fetch the message to read the full text.") }
            BodyPane(row:row,plain:$plain)
        }.padding(20).frame(maxWidth:.infinity,maxHeight:.infinity,alignment:.topLeading)
            .task { await read(false) }.sheet(item:$file) { item in FileView(file:item) }
    }
    func read(_ live:Bool) async {
        loading = true; notice = ""
        defer { loading = false }
        do { row = try await Bridge.request(live ? "fetch":"read",m.target.adding(["local_id":local])) }
        catch { notice = error.localizedDescription }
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
    var body: some View {
        if !row.text("html").isEmpty {
            HStack {
                Picker("View",selection:$plain) { Text("Formatted").tag(false); Text("Text").tag(true) }
                    .pickerStyle(.segmented).labelsHidden().fixedSize()
                if row.int("blocked") > 0 { Hint("\(row.int("blocked")) images blocked") }
            }
        }
        if plain || row.text("html").isEmpty {
            ScrollView {
                Text(row.text("body",row.text("preview"))).font(.system(size:15)).lineSpacing(4).textSelection(.enabled)
                    .frame(maxWidth:.infinity,alignment:.leading)
            }.frame(maxWidth:.infinity,maxHeight:.infinity)
        } else { Rich(html:row.text("html")).frame(maxWidth:.infinity,maxHeight:.infinity) }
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
