import SwiftUI

extension Model {
    func reviewUpgrade() async throws {
        let plan = try await Bridge.request("upgrade-preview")
        upgradePlan = plan.rows("items").isEmpty ? nil : plan
    }
}

struct HomebrewUpgrade: View {
    @EnvironmentObject var m: Model
    @Environment(\.accessibilityReduceMotion) private var systemReduced
    let plan: Row
    @State private var excluded = Set<String>()
    @State private var automatic = UserDefaults.standard.object(forKey:"automaticUpdates") as? Bool ?? true
    private var rows: [Row] { plan.rows("items") }
    private var selected: [Row] { rows.filter { !excluded.contains($0.text("name")) } }
    private var reduced: Bool { systemReduced || m.motionPaused }
    private func title(_ name:String) -> String {
        switch name {
        case "codex": return "Codex"
        case "claude-code": return "Claude Code"
        case "claude-desktop": return "Claude Desktop"
        default: return "Background sync · " + String(name.dropFirst(5))
        }
    }

    var body: some View {
        GeometryReader { geo in
            HStack(spacing:0) {
                VStack(alignment:.leading,spacing:18) {
                    HStack(spacing:12) { Mark(size:36); Text("Baton").font(.title3.bold()) }
                    Spacer()
                    LetterScene(step:4,pointer:m.setupPointer,reduced:reduced)
                        .frame(height:min(275,geo.size.height*0.39)).allowsHitTesting(false)
                    Text("Already here").font(.title2.bold())
                    ForEach(["Accounts and sign-in","Mail and attachments","Permissions and signatures"],id:\.self) { name in
                        Label(name,systemImage:"checkmark.circle.fill").font(.callout)
                    }
                    Spacer()
                    HStack {
                        Label("Encrypted on this Mac", systemImage:"lock.fill")
                        Spacer()
                        if !systemReduced {
                            Button { m.motionPaused.toggle() } label: {
                                Image(systemName:reduced ? "play.circle":"pause.circle").font(.title3)
                            }.buttonStyle(.plain).accessibilityLabel(reduced ? "Resume motion":"Pause motion")
                        }
                    }.foregroundStyle(.white.opacity(0.85))
                }.padding(.horizontal,30).padding(.top,50).padding(.bottom,28)
                    .foregroundStyle(.white).frame(width:292,height:geo.size.height)
                    .background(LinearGradient(colors:[.sea,.tide],startPoint:.topLeading,endPoint:.bottomTrailing))
                VStack(spacing:0) {
                    ScrollView {
                        VStack(alignment:.leading,spacing:18) {
                            Text("WELCOME BACK").font(.caption.bold()).tracking(1.6).foregroundStyle(Color.teal)
                            Text("Upgrade from Homebrew").font(.system(size:30,weight:.bold,design:.rounded))
                                .modifier(SetupEntrance(reduced:reduced,index:0,backwards:false))
                            Hint("Use your existing mail and settings in the menu bar app. Your Homebrew CLI stays installed.")
                            Banner()
                            Card {
                                Text("Move to Baton").font(.headline)
                                ForEach(rows.indices,id:\.self) { i in
                                    let name = rows[i].text("name")
                                    Toggle(isOn:Binding(get:{ !excluded.contains(name) },set:{ on in
                                        if on { excluded.remove(name) } else { excluded.insert(name) }
                                    })) {
                                        Label(title(name),systemImage:name.hasPrefix("sync:") ? "arrow.triangle.2.circlepath":"cable.connector")
                                    }
                                }
                                Divider()
                                Toggle(m.updateChannel == "beta" ? "Automatically install beta and stable updates when idle" : "Automatically install stable updates when idle",isOn:$automatic)
                            }.modifier(SetupEntrance(reduced:reduced,index:1,backwards:false))
                            if selected.contains(where:{ !$0.text("name").hasPrefix("sync:") }) {
                                Hint("Quit selected AI apps first. Reopen them after upgrading. Their “outlook” connection keeps its permissions. Review sends here in the menu bar.")
                            }
                            if selected.contains(where:{ $0.text("name").hasPrefix("sync:") }) {
                                Hint("Selected sync jobs restart with the same folders, history and attachment settings.")
                            }
                            if !plan.strings("skipped").isEmpty {
                                Text("Left unchanged").bold()
                                Hint(plan.strings("skipped").map(title).joined(separator:", ") + " — custom, inactive or unavailable.")
                            }
                        }.frame(maxWidth:590,alignment:.leading).padding(32).padding(.top,15).frame(maxWidth:.infinity)
                    }
                    Divider()
                    HStack(spacing:14) {
                        Button("Skip migration") { m.upgradePlan = nil; m.error = "" }
                        Button("Refresh") { m.perform("Checking…") { try await m.reviewUpgrade() } }.buttonStyle(.link)
                        Spacer()
                        Primary("Upgrade selected") { upgrade() }.disabled(selected.isEmpty || !m.reviews.isEmpty)
                    }.padding(.horizontal,26).frame(height:74)
                }.disabled(!m.busy.isEmpty)
            }.onContinuousHover { phase in
                if !reduced { m.setupPointer.track(phase,in:geo.size) }
            }.onDisappear { m.setupPointer.track(.ended,in:geo.size) }
        }
    }

    private func upgrade() {
        let items = selected
        m.perform("Moving settings…") {
            let result = try await Bridge.request("upgrade-apply", ["items":items])
            m.auto = automatic
            m.upgradePlan = nil
            if m.accounts.contains(where:{ !$0.text("identity").isEmpty }) { m.finish() }
            let hosts = result.strings("moved").filter { !$0.hasPrefix("sync:") }.map(title)
            m.notice = hosts.isEmpty ? "Background sync moved." : "Upgrade complete. Reopen " + hosts.joined(separator:", ") + " to connect."
            await m.refresh()
        }
    }
}
