import SwiftUI

struct Composition: Identifiable {
    let id = UUID()
    let target:Row
    var parent:Int? = nil
    var replyAll = false
}

struct Composer: View {
    @EnvironmentObject var m:Model
    let draft:Composition
    @State private var to = ""
    @State private var cc = ""
    @State private var bcc = ""
    @State private var subject = ""
    @State private var content = ""
    @State private var plan = Row()
    @State private var problem = ""
    @State private var saving = false
    @State private var uncertain = false
    var replying:Bool { draft.parent != nil }
    var body:some View {
        VStack(alignment:.leading,spacing:14) {
            HStack {
                Text(replying ? (draft.replyAll ? "Reply all" : "Reply") : "New draft").font(.title2.bold())
                Spacer()
                Text(m.address).foregroundStyle(.secondary)
            }
            if replying {
                if plan.isEmpty && problem.isEmpty { ProgressView("Checking recipients…") }
                if !plan.isEmpty {
                    ScrollView {
                        VStack(alignment:.leading,spacing:4) {
                            Text("To: " + plan.strings("to").joined(separator:", "))
                            if !plan.strings("cc").isEmpty { Text("Cc: " + plan.strings("cc").joined(separator:", ")) }
                            Text(plan.text("subject")).bold()
                        }.textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)
                    }.frame(height:86)
                }
            } else {
                Grid(alignment:.leading,horizontalSpacing:14,verticalSpacing:9) {
                    GridRow { Text("To"); TextField("Comma-separated addresses",text:$to) }
                    GridRow { Text("Cc"); TextField("Optional",text:$cc) }
                    GridRow { Text("Bcc"); TextField("Optional",text:$bcc) }
                    GridRow { Text("Subject"); TextField("Subject",text:$subject) }
                }.textFieldStyle(.roundedBorder)
            }
            TextEditor(text:$content).font(.body).padding(10).background(Color.paper,in:RoundedRectangle(cornerRadius:10))
            Hint(replying ? "Markdown supported. The original thread and reply signature are included when available." :
                 "Markdown supported. Your new mail signature is added when configured.")
            if !problem.isEmpty { Text(problem).foregroundStyle(.orange) }
            HStack {
                Button("Cancel") { m.composer = nil }.keyboardShortcut(.cancelAction)
                Spacer()
                Text("Save first, then review in Drafts.").foregroundStyle(.secondary)
                Primary(saving ? "Saving…" : "Save draft") { Task { await save() } }
                    .disabled(uncertain || content.clean.isEmpty || (replying ? plan.isEmpty : subject.clean.isEmpty))
            }
        }.padding(24).frame(width:650,height:530).disabled(saving).interactiveDismissDisabled(saving)
            .task {
                guard let parent = draft.parent else { return }
                do {
                    plan = try await Bridge.request("reply-plan",draft.target.adding(["local_id":parent,"reply_all":draft.replyAll]))
                } catch { problem = error.localizedDescription }
            }
    }
    func save() async {
        guard !saving, !uncertain else { return }
        saving = true
        defer { saving = false }
        var args = draft.target.adding(["body":content,"request_id":draft.id.uuidString])
        if let parent = draft.parent {
            args = args.adding(["local_id":parent,"reply_all":draft.replyAll,"plan":plan])
        } else { args = args.adding(["subject":subject,"to":to.fields,"cc":cc.fields,"bcc":bcc.fields]) }
        do {
            let result = try await Bridge.request(replying ? "reply" : "compose",args)
            m.composer = nil
            guard draft.target.text("identity") == m.identity else { return }
            m.openFolder("drafts",reveal:result.int("local_id"))
            m.notice = "Saved to Drafts."
            await m.refresh()
        } catch {
            problem = error.localizedDescription
            uncertain = problem.localizedCaseInsensitiveContains("unconfirmed") || problem.contains("stopped unexpectedly")
        }
    }
}
