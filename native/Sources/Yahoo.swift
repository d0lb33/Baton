import SwiftUI

/// Credentials stay in the form until submitted through the private helper pipe.
struct YahooLogin: View {
    @EnvironmentObject var m: Model
    var reconnect: Row?
    var onSuccess: () -> Void = {}
    @State private var label = "personal"
    @State private var email = ""
    @State private var password = ""
    private var profile: String { reconnect?.text("account") ?? label.clean.lowercased() }
    private var address: String { reconnect?.text("address",email.clean) ?? email.clean }
    private var reserved: Bool {
        reconnect == nil && (profile == "default" || m.accounts.contains { $0.text("account") == profile })
    }

    var body: some View {
        Card {
            Label("Yahoo Mail",systemImage:"envelope").font(.headline)
            if let reconnect {
                LabeledContent("Profile",value:profile)
                if !reconnect.text("address").isEmpty {
                    LabeledContent("Yahoo address",value:address)
                } else {
                    LabeledContent("Original Yahoo address") { emailField }
                }
            } else {
                LabeledContent("Profile name") { TextField("personal",text:$label).frame(maxWidth:280) }
                if reserved { Hint("Choose an unused profile name. The default profile belongs to the CLI.") }
                LabeledContent("Yahoo address") { emailField }
            }
            LabeledContent("App password") {
                SecureField("Yahoo app password",text:$password).frame(maxWidth:280)
            }
            Hint("Generate an app password for Baton in Yahoo Account Security. Never enter your regular Yahoo password or share credentials with an agent.")
            Link("How to create an app password",destination:URL(string:"https://help.yahoo.com/kb/account/SLN15241.html")!)
            Divider()
            Hint(reconnect == nil
                ? "Baton connects read only. This profile stays private until you choose to share it. Mail is cached locally with encryption."
                : "Use the same Yahoo address. Signing in again keeps this profile’s existing sharing settings.")
            Primary(reconnect == nil ? "Connect Yahoo Mail" : "Reconnect Yahoo Mail") { connect() }
                .disabled(profile.isEmpty || reserved || address.isEmpty || password.clean.isEmpty)
        }.textFieldStyle(.roundedBorder)
            .onDisappear { password = "" }
            .onReceive(NotificationCenter.default.publisher(for:NSWindow.willCloseNotification)) { note in
                if (note.object as? NSWindow)?.title == "Baton" { password = "" }
            }
    }

    private var emailField: some View {
        TextField("name@yahoo.com or name@ymail.com",text:$email).frame(maxWidth:280)
            .autocorrectionDisabled()
    }

    private func connect() {
        let name = profile
        let args: Row = ["account":name, "email":address.lowercased(),
                         "password":password.replacingOccurrences(of:" ", with:""), "reconnect":reconnect != nil]
        password = ""
        m.perform("Connecting to Yahoo…") {
            _ = try await Bridge.request("yahoo-login",args)
            try await m.reload(name)
            guard m.label == name, m.isYahoo, !m.identity.isEmpty else {
                throw Problem("Couldn’t verify the connected mailbox. Reload accounts and try again.")
            }
            onSuccess()
            if m.setup { m.next() } else { m.notice = "Yahoo sign-in complete." }
        }
    }
}

struct YahooAccess: View {
    @EnvironmentObject var m: Model
    private var shared: Bool { m.selected.text("access") == "read" }
    var body: some View {
        Card {
            Text(m.address).font(.headline)
            Label(shared ? "Read-only access" : "Private",systemImage:shared ? "eye" : "lock")
            Hint("Sharing lets connected AI apps search and read Yahoo mail and inspect attachments. Those apps may send mail content to their AI providers.")
            Hint("Baton disables file export, message changes, drafts and sending for Yahoo agents. Connected apps can retain any contents they read.")
            if shared {
                Hint("Use Accounts → Stop sharing to revoke managed agent access.")
                if m.setup { Primary("Continue") { m.next() } }
            } else if m.selected.text("status") == "private" {
                Primary(m.setup ? "Share read-only access and continue" : "Share read-only access") { grant() }
            } else {
                Hint("Review this mailbox in Accounts before changing access.")
            }
        }
    }

    private func grant() {
        let label = m.label
        let args = m.target.adding(["previous":m.selected,"aliases":[String](),
                                    "access":"read","send":false,"downloads":false])
        m.perform("Saving read-only access…") {
            _ = try await Bridge.request("permissions",args)
            try await m.reload(label)
            guard m.label == label, m.isYahoo, shared else {
                throw Problem("Couldn’t verify the new permissions. Review Agent access.")
            }
            if m.setup { m.next() } else { m.notice = "Read-only access saved." }
        }
    }
}
