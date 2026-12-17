import SwiftUI

struct Approvals: View {
    @EnvironmentObject var m: Model
    var body: some View {
        VStack(alignment:.leading,spacing:16) {
            HStack {
                Text("Send approvals").font(.title.bold())
                Spacer()
                if !m.reviews.isEmpty {
                    Picker("Request",selection:$m.reviewing) {
                        ForEach(m.reviews.indices,id:\.self) { i in
                            let r = m.reviews[i]
                            Text("#\(i+1)  " + r.text("host") + " • " + r.text("account")).tag(r.text("id"))
                        }
                    }.frame(maxWidth:350)
                }
            }
            if let row = m.reviews.first(where: { $0.text("id") == m.reviewing }) {
                Review(item:row).id(m.reviewing)
            } else {
                ContentUnavailableView(m.listening ? "No pending sends" : "Reconnecting…",systemImage:"checkmark.shield",
                     description:Text("Requests from connected AI apps appear here. Closing the app declines pending requests."))
            }
        }.padding(24)
    }
}
struct Review: View {
    @EnvironmentObject var m: Model
    let item:Row
    @State var plain = false
    @State var confirm = false
    var body: some View {
        VStack(alignment:.leading,spacing:13) {
            HStack {
                Label(item.text("host") + " • " + item.text("account"),systemImage:"person.crop.circle")
                Spacer()
                Text("Expires in")
                Text(timerInterval:Date()...max(Date().addingTimeInterval(1), Date(timeIntervalSince1970:Double(item.int("expires")))),countsDown:true)
                    .monospacedDigit().frame(width:54)
            }.foregroundStyle(.secondary)
            ScrollView {
                VStack(alignment:.leading,spacing:6) {
                    Text(item.text("subject")).font(.title2.bold())
                    Text("From: " + item.text("sender"))
                    Text("To: " + (item.strings("to").isEmpty ? "none" : item.strings("to").joined(separator:", ")))
                    Text(item.text("details")).font(.callout)
                }.textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)
            }.frame(height:155)
            Divider()
            BodyPane(row:item,plain:$plain)
            Divider()
            HStack {
                Button("Reject",role:.destructive) { m.decide(item,send:false) }
                Button("Edit draft…") { m.decide(item,send:false); m.edit = Edit(row:item) }
                Spacer()
                Text("Remote content blocked").font(.caption).foregroundStyle(.secondary)
                Primary("Send once…") { confirm = true }
            }.controlSize(.large)
        }.confirmationDialog("Authorize this exact draft once?",isPresented:$confirm) {
            Button("Send once") { m.decide(item,send:true) }
            Button("Cancel",role:.cancel) {}
        } message: {
            Text("From " + item.text("sender") + "\nTo: " + item.strings("to").joined(separator:", ") +
                 "\nCc: " + item.strings("cc").joined(separator:", ") + "\nBcc: " + item.strings("bcc").joined(separator:", "))
        }
    }
}
struct DraftEditor: View {
    @EnvironmentObject var m: Model
    let item:Row
    @State var subject = ""
    @State var bodyText = ""
    @State var error = ""
    @State var saving = false
    var body: some View {
        VStack(alignment:.leading,spacing:16) {
            Text("Edit unsent draft").font(.title.bold())
            Hint(item.flag("manual") ? "Saving replaces the authored section with plain text. Recipients and quoted replies stay in place." : "The send request was declined. Saving replaces the authored section with plain text. Quoted history and recipients stay in place. Ask the agent to request a new approval.")
            TextField("Subject",text:$subject).textFieldStyle(.roundedBorder)
            TextEditor(text:$bodyText).padding(8).background(Color.paper)
            if !error.isEmpty { Hint(error) }
            HStack {
                Button("Cancel") { m.edit = nil }
                Spacer()
                Primary(saving ? "Saving…" : "Save draft") {
                    saving = true
                    Task {
                        do {
                            let result = try await Bridge.request("edit",["account":item.text("account"),"identity":item.text("identity"),
                                "revision":item.text("revision"),"local_id":item.int("local_id"),"expected_subject":item.text("subject"),
                                "subject":subject,"body":bodyText,"quote":item.flag("quote")])
                            if item.flag("manual"), item.text("identity") == m.identity {
                                let saved = result.int("local_id")
                                m.openFolder("drafts",reveal:saved > 0 ? saved : item.int("local_id"))
                                m.notice = "Draft saved."
                            } else { m.notice = "Draft saved. A new send request is required." }
                            m.edit = nil
                        } catch { self.error = error.localizedDescription; saving = false }
                    }
                }.disabled(subject.clean.isEmpty || bodyText.clean.isEmpty)
            }.disabled(saving)
        }.padding(24).frame(width:650,height:500).interactiveDismissDisabled(saving)
            .onAppear { subject = item.text("subject"); bodyText = item.text("intro") }
    }
}
