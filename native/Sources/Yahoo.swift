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
                ? "Your profile starts private. Choose agent permissions and sync after connecting. Baton encrypts cached mail on this Mac."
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
