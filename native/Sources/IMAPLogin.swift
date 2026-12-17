import SwiftUI

enum IMAPProvider: String, CaseIterable {
    case gmail, yahoo

    var name: String { self == .gmail ? "Gmail" : "Yahoo Mail" }
    var issuer: String { self == .gmail ? "Google" : "Yahoo" }
    var placeholder: String { self == .gmail ? "Gmail or Google Workspace address" : "name@yahoo.com or name@ymail.com" }
}

/// Credentials stay in the form until submitted through the private helper pipe.
struct IMAPLogin: View {
    @EnvironmentObject var m: Model
    let provider: IMAPProvider
    var reconnect: Row?
    var onSuccess: () -> Void = {}
    @State private var label = ""
    @State private var email = ""
    @State private var password = ""
    private var suggested: String { provider == .gmail ? "gmail" : "personal" }
    private var profile: String { reconnect?.text("account") ?? label.clean.lowercased() }
    private var address: String { reconnect?.text("address",email.clean) ?? email.clean }
    private var reserved: Bool {
        reconnect == nil && (profile == "default" || m.accounts.contains { $0.text("account") == profile })
    }

    var body: some View {
        Card {
            Label(provider.name,systemImage:"envelope").font(.headline)
            if let reconnect {
                LabeledContent("Profile",value:profile)
                if !reconnect.text("address").isEmpty {
                    LabeledContent("Email address",value:address)
                } else {
                    LabeledContent("Original email address") { emailField }
                }
            } else {
                LabeledContent("Profile name") { TextField(suggested,text:$label).frame(maxWidth:280) }
                if reserved { Hint("Choose an unused profile name. The default profile belongs to the CLI.") }
                LabeledContent("Email address") { emailField }
            }
            LabeledContent("App password") {
                SecureField("\(provider.issuer) app password",text:$password).frame(maxWidth:280)
            }
            if provider == .gmail {
                Hint("Use a 16-character app password from Gmail or Google Workspace. Google requires 2-Step Verification. Some organizations disable app passwords.")
                HStack {
                    Link("Create a Google app password",destination:URL(string:"https://myaccount.google.com/apppasswords")!)
                    Link("Google help",destination:URL(string:"https://support.google.com/accounts/answer/185833")!)
                }
            } else {
                Link("Create a Yahoo app password",destination:URL(string:"https://help.yahoo.com/kb/account/SLN15241.html")!)
            }
            Hint("Name the app password Baton. Never enter your regular \(provider.issuer) password or share credentials with an agent.")
            Divider()
            Hint(reconnect == nil
                ? "Your profile starts private. Choose agent permissions and sync after connecting. Baton encrypts cached mail on this Mac."
                : "Use the same email address. Signing in again keeps this profile’s existing sharing settings.")
            Primary(reconnect == nil ? "Connect \(provider.name)" : "Reconnect \(provider.name)") { connect() }
                .disabled(profile.isEmpty || reserved || address.isEmpty || password.clean.isEmpty)
        }.textFieldStyle(.roundedBorder)
            .onAppear { if reconnect == nil && label.isEmpty { label = suggested } }
            .onDisappear { password = "" }
            .onReceive(NotificationCenter.default.publisher(for:NSWindow.willCloseNotification)) { note in
                if (note.object as? NSWindow)?.title == "Baton" { password = "" }
            }
    }

    private var emailField: some View {
        TextField(provider.placeholder,text:$email).frame(maxWidth:280)
            .autocorrectionDisabled()
    }

    private func connect() {
        let name = profile
        let args: Row = ["provider":provider.rawValue, "account":name, "email":address.lowercased(),
                         "password":password.replacingOccurrences(of:" ", with:""), "reconnect":reconnect != nil]
        password = ""
        m.perform("Connecting to \(provider.name)…") {
            _ = try await Bridge.request("imap-login",args)
            try await m.reload(name)
            guard m.label == name, m.imapProvider == provider, !m.identity.isEmpty else {
                throw Problem("Couldn’t verify the connected mailbox. Reload accounts and try again.")
            }
            onSuccess()
            if m.setup { m.next() } else { m.notice = "\(provider.name) sign-in complete." }
        }
    }
}
