import SwiftUI

extension Row {
    var reviewKind: String { text("kind", "send") }
    var reviewTitle: String {
        switch reviewKind {
        case "delete": return text("action") == "delete_category" ? "wants to delete a category" : "wants to move mail to Trash"
        case "style": return text("action") == "clear" ? "wants to clear your writing style" : "wants to save a writing style"
        case "samples": return "wants to read a sample of your Sent mail"
        default: return "wants to send an email"
        }
    }
    var reviewSymbol: String {
        switch reviewKind {
        case "delete": return "trash.fill"
        case "style": return "pencil.and.scribble"
        case "samples": return "text.magnifyingglass"
        default: return "paperplane.fill"
        }
    }
    var reviewTint: Color {
        switch reviewKind {
        case "delete": return .red
        case "style": return .purple
        case "samples": return .indigo
        default: return .tide
        }
    }
}

struct Approvals: View {
    @EnvironmentObject var m: Model
    private var selected: Row? { m.reviews.first { $0.text("id") == m.reviewing } }
    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text("Approvals").font(.title2.bold())
                if !m.reviews.isEmpty { StatusPill("\(m.reviews.count) waiting", tint: .orange) }
                Spacer()
            }
            .padding(.horizontal, 24).frame(height: 52)
            if m.reviews.count > 1 {
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 8) {
                        ForEach(m.reviews.indices, id: \.self) { i in RequestChip(item: m.reviews[i]) }
                    }.padding(.horizontal, 24).padding(.vertical, 2).padding(.bottom, 8)
                }
            }
            Divider()
            if let row = selected {
                Review(item: row).id(m.reviewing)
                    .transition(.asymmetric(insertion: .move(edge: .trailing).combined(with: .opacity), removal: .opacity))
            } else {
                AmbientEmpty(icon: "checkmark.shield.fill",
                             title: m.listening ? "Nothing waiting for you" : "Reconnecting to Baton…",
                             message: "When an AI app wants to send an email, move mail to Trash or change your writing style, it opens here first. Nothing happens until you approve.")
            }
        }
        .animation(.snappy(duration: 0.28), value: m.reviewing)
    }
}

private struct RequestChip: View {
    @EnvironmentObject var m: Model
    let item: Row
    var body: some View {
        let selected = m.reviewing == item.text("id")
        Button { m.reviewing = item.text("id") } label: {
            HStack(spacing: 7) {
                IconTile(symbol: item.reviewSymbol, tint: item.reviewTint, size: 20)
                Text(item.text("host")).fontWeight(.medium)
                Text(item.text("account")).foregroundStyle(.secondary)
            }
            .padding(.horizontal, 10).padding(.vertical, 6)
            .background(selected ? Color.tide.opacity(0.14) : Color.cardFill, in: Capsule())
            .overlay(Capsule().strokeBorder(selected ? Color.tideText.opacity(0.6) : Color.hairline))
            .contentShape(Capsule())
        }.buttonStyle(.plain).focusEffectDisabled()
            .accessibilityLabel("\(item.text("host")), \(item.reviewTitle), \(item.text("account"))")
            .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

struct Review: View {
    let item: Row
    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(spacing: 12) {
                IconTile(symbol: item.reviewSymbol, tint: item.reviewTint, size: 34)
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.text("host")).font(.headline) + Text(" " + item.reviewTitle).font(.headline).foregroundColor(.secondary)
                    Label(item.text("account"), systemImage: "person.crop.circle").font(.callout).foregroundStyle(.secondary)
                }
                Spacer()
                Countdown(item: item)
            }
            .padding(.horizontal, 24).padding(.vertical, 14)
            Divider()
            switch item.reviewKind {
            case "delete": DeleteReview(item: item)
            case "style": StyleReview(item: item)
            case "samples": SamplesReview(item: item)
            default: SendReview(item: item)
            }
        }
    }
}

private struct Countdown: View {
    let item: Row
    var body: some View {
        let expires = Date(timeIntervalSince1970: item.double("expires"))
        let total = max(1, expires.timeIntervalSince1970 - item.double("received", item.double("expires") - 115))
        TimelineView(.periodic(from: .now, by: 1)) { context in
            let left = max(0, expires.timeIntervalSince(context.date))
            let urgent = left < 20
            HStack(spacing: 7) {
                ZStack {
                    Circle().stroke(Color.primary.opacity(0.1), lineWidth: 3)
                    Circle().trim(from: 0, to: min(1, left / total))
                        .stroke(urgent ? Color.orange : Color.tideText, style: StrokeStyle(lineWidth: 3, lineCap: .round))
                        .rotationEffect(.degrees(-90))
                }.frame(width: 18, height: 18)
                Text(Duration.seconds(left.rounded()).formatted(.time(pattern: .minuteSecond)))
                    .monospacedDigit().foregroundStyle(urgent ? Color.orange : Color.secondary)
            }
            .help("Declines automatically when time runs out")
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("Expires in \(Int(left)) seconds")
        }
    }
}

/// A footer with an inline confirmation instead of a system sheet.
private struct DecisionBar<Leading: View>: View {
    let confirmTitle: String
    let question: String
    let destructive: Bool
    let onConfirm: () -> Void
    @ViewBuilder let leading: Leading
    @State private var asking = false
    var body: some View {
        VStack(spacing: 0) {
            Divider()
            HStack(spacing: 10) {
                if asking {
                    Image(systemName: destructive ? "exclamationmark.triangle.fill" : "checkmark.shield.fill")
                        .foregroundStyle(destructive ? Color.red : Color.tideText)
                    Text(question).lineLimit(2).fixedSize(horizontal: false, vertical: true)
                    Spacer()
                    Button("Cancel") { withAnimation(.snappy) { asking = false } }.keyboardShortcut(.cancelAction)
                    Button(confirmTitle, role: destructive ? .destructive : nil) { onConfirm() }
                        .buttonStyle(.borderedProminent).tint(destructive ? .red : .tide)
                } else {
                    leading
                    Spacer()
                    Button(confirmTitle + "…") { withAnimation(.snappy) { asking = true } }
                        .buttonStyle(.borderedProminent).tint(destructive ? .red : .tide)
                }
            }
            .controlSize(.large)
            .padding(.horizontal, 24).padding(.vertical, 14)
            .background(asking ? (destructive ? Color.red : Color.tide).opacity(0.07) : .clear)
        }
    }
}

private struct SendReview: View {
    @EnvironmentObject var m: Model
    let item: Row
    @State private var plain = false
    @State private var editing = false
    @State private var subject = ""
    @State private var text = ""
    @State private var details = false
    @FocusState private var focused: Bool

    private var lines: [String] { item.text("details").split(separator: "\n", omittingEmptySubsequences: true).map(String.init) }
    private func recipients(_ label: String) -> String {
        lines.first { $0.hasPrefix(label + ": ") }.map { String($0.dropFirst(label.count + 2)) }.flatMap { $0 == "none" ? nil : $0 } ?? ""
    }
    /// "  File: name (123 reported bytes)" becomes ("name · 123 bytes", inline).
    private var files: [(name: String, inline: Bool)] {
        lines.filter { $0.hasPrefix("  ") }.map { line in
            let entry = line.trimmingCharacters(in: .whitespaces)
            let inline = entry.hasPrefix("Inline: ")
            var name = String(entry.drop(while: { $0 != ":" }).dropFirst(2))
            if let open = name.range(of: " (", options: .backwards), name.hasSuffix(" reported bytes)"),
               let bytes = Int64(name[open.upperBound...].dropLast(" reported bytes)".count)) {
                name = String(name[..<open.lowerBound]) + " · " + ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
            }
            return (name, inline)
        }
    }
    private var destinations: [String] {
        lines.filter { line in !line.hasPrefix("  ") && !["Cc: ", "Bcc: ", "Reply-To: ", "Attachments: "].contains { line.hasPrefix($0) } }
    }
    private var audience: String {
        let everyone = item.strings("to") + item.strings("cc") + item.strings("bcc")
        return everyone.count <= 2 ? everyone.joined(separator: " and ") : "\(everyone.count) recipients"
    }

    var body: some View {
        VStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 10) {
                HStack(alignment: .firstTextBaseline) {
                    if editing {
                        TextField("Subject", text: $subject).textFieldStyle(.plain).font(.title2.bold())
                    } else {
                        Text(item.text("subject")).font(.title2.bold()).textSelection(.enabled)
                    }
                    Spacer()
                    if item.int("edits") > 0 { StatusPill("Edited by you", tint: .tideText, symbol: "pencil") }
                }
                Grid(alignment: .leadingFirstTextBaseline, horizontalSpacing: 10, verticalSpacing: 5) {
                    field("From", item.text("sender"))
                    field("To", item.strings("to").joined(separator: ", "))
                    field("Cc", recipients("Cc"))
                    field("Bcc", recipients("Bcc"))
                    field("Reply-To", recipients("Reply-To"))
                }
                if !files.isEmpty || !destinations.isEmpty {
                    HStack(spacing: 8) {
                        ForEach(Array(files.prefix(4).enumerated()), id: \.offset) { _, file in
                            Label(file.name, systemImage: file.inline ? "photo" : "paperclip")
                                .font(.caption).lineLimit(1).padding(.horizontal, 8).padding(.vertical, 4)
                                .background(Color.primary.opacity(0.06), in: Capsule())
                        }
                        if files.count > 4 { Text("+\(files.count - 4) more").font(.caption).foregroundStyle(.secondary) }
                        if !destinations.isEmpty {
                            Button { details.toggle() } label: {
                                Label(destinations.count == 1 ? "1 link or image" : "\(destinations.count) links and images", systemImage: "link").font(.caption)
                            }.buttonStyle(.link).popover(isPresented: $details) {
                                ScrollView {
                                    Text(destinations.joined(separator: "\n")).font(.callout.monospaced()).textSelection(.enabled)
                                        .frame(maxWidth: .infinity, alignment: .leading).padding(14)
                                }.frame(width: 460, height: 260)
                            }
                        }
                    }
                }
            }
            .padding(.horizontal, 24).padding(.vertical, 16)
            Divider()
            if editing {
                VStack(alignment: .leading, spacing: 8) {
                    TextEditor(text: $text).font(.system(size: 14)).focused($focused)
                        .scrollContentBackground(.hidden).padding(10)
                        .background(Color.cardFill, in: RoundedRectangle(cornerRadius: 10))
                        .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Color.hairline))
                    Hint(item.flag("quote") ? "Edit your reply. The quoted conversation, recipients and attachments stay as they are. Saving uses plain text, then shows the new version here before anything is sent."
                                            : "Saving uses plain text and keeps recipients and attachments. You'll see the new version here before anything is sent.")
                }.padding(18)
            } else {
                BodyPane(row: item, plain: $plain).padding(.horizontal, 8).padding(.top, 6)
            }
            if editing {
                VStack(spacing: 0) {
                    Divider()
                    HStack {
                        Button("Discard changes") { withAnimation(.snappy) { editing = false } }
                        Spacer()
                        Text("The agent will see your final text.").font(.callout).foregroundStyle(.secondary)
                        Button("Save and preview") {
                            m.decide(item, decision: "revise", extra: ["subject": subject, "body": text])
                        }
                        .buttonStyle(.borderedProminent).tint(.tide).keyboardShortcut("s")
                        .disabled(subject.clean.isEmpty || text.clean.isEmpty
                                  || (subject == item.text("subject") && text == item.text("intro")))
                    }.controlSize(.large).padding(.horizontal, 24).padding(.vertical, 14)
                }
            } else {
                DecisionBar(confirmTitle: "Send", question: "Send this exact email once to \(audience)?", destructive: false,
                            onConfirm: { m.decide(item, decision: "send") }) {
                    Button("Reject", role: .destructive) { m.decide(item, decision: "reject") }
                    Button {
                        subject = item.text("subject"); text = item.text("intro")
                        withAnimation(.snappy) { editing = true }
                        focused = true
                    } label: { Label("Edit", systemImage: "pencil") }
                    if item.int("blocked") > 0 {
                        Label("Remote content blocked", systemImage: "lock.fill").font(.caption).foregroundStyle(.secondary).padding(.leading, 6)
                    }
                }
            }
        }
    }

    @ViewBuilder private func field(_ label: String, _ value: String) -> some View {
        if !value.isEmpty {
            GridRow {
                Text(label).foregroundStyle(.secondary).gridColumnAlignment(.trailing)
                Text(value).textSelection(.enabled).lineLimit(3)
            }
        }
    }
}

private struct DeleteReview: View {
    @EnvironmentObject var m: Model
    let item: Row
    var body: some View {
        let items = item.rows("items")
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text(item.text("title")).font(.title2.bold())
                    Hint(item.text("summary"))
                    Card {
                        VStack(alignment: .leading, spacing: 0) {
                            ForEach(items.indices, id: \.self) { i in
                                HStack(spacing: 12) {
                                    Image(systemName: items[i].text("icon", "envelope")).foregroundStyle(.secondary).frame(width: 20)
                                    VStack(alignment: .leading, spacing: 2) {
                                        Text(items[i].text("title")).lineLimit(1)
                                        Text(items[i].text("detail")).font(.callout).foregroundStyle(.secondary).lineLimit(1)
                                    }
                                }.padding(.vertical, 8)
                                if i < items.count - 1 { Divider() }
                            }
                            if item.int("more") > 0 {
                                Text("and \(item.int("more")) more").foregroundStyle(.secondary).padding(.top, 8)
                            }
                        }
                    }
                }.padding(24).frame(maxWidth: 760, alignment: .leading).frame(maxWidth: .infinity, alignment: .leading)
            }
            let category = item.text("action") == "delete_category"
            DecisionBar(confirmTitle: category ? "Delete category" : "Move to \(item.text("provider") == "Outlook" ? "Deleted Items" : "Trash")",
                        question: category ? "Delete this category from your mailbox?" : "Move \(items.count + item.int("more")) item\(items.count + item.int("more") == 1 ? "" : "s") once?",
                        destructive: true, onConfirm: { m.decide(item, decision: "approve") }) {
                Button("Keep") { m.decide(item, decision: "reject") }
            }
        }
    }
}

private struct StyleReview: View {
    @EnvironmentObject var m: Model
    let item: Row
    @State private var profile = WritingProfile()
    @State private var proposed = WritingProfile()
    private var clearing: Bool { item.text("action") == "clear" }
    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if clearing {
                        Text("Clear the writing style?").font(.title2.bold())
                        Hint("This removes the saved guide, summary and format preference for \(item.text("account")). Existing drafts, signatures and mail permissions stay unchanged.")
                    } else {
                        Text(item.flag("replaces") ? "Update your writing style" : "Save a writing style").font(.title2.bold())
                        Hint("Agents with draft access will follow this in future drafts. Edit anything before saving. The agent is told if you change it.")
                        Card {
                            SwitchRow(title: "Use for AI drafts and replies", isOn: $profile.enabled)
                            Picker("Preferred format", selection: $profile.format) {
                                Text("Plain text").tag("plain"); Text("Markdown").tag("markdown"); Text("HTML").tag("html")
                            }.pickerStyle(.segmented)
                            TextField("Summary", text: $profile.summary, axis: .vertical).lineLimit(2...4).textFieldStyle(.roundedBorder)
                        }
                        Card("Guide", icon: "text.alignleft") {
                            TextEditor(text: $profile.guide).font(.body.monospaced()).scrollContentBackground(.hidden)
                                .frame(minHeight: 220).padding(6)
                                .overlay(RoundedRectangle(cornerRadius: 8).strokeBorder(Color.hairline))
                            if let problem = profile.validation { Label(problem, systemImage: "exclamationmark.circle").foregroundStyle(.orange) }
                        }
                    }
                }.padding(24).frame(maxWidth: 760, alignment: .leading).frame(maxWidth: .infinity, alignment: .leading)
            }
            DecisionBar(confirmTitle: clearing ? "Clear style" : "Save style",
                        question: clearing ? "Clear this writing style?" : (profile == proposed ? "Save this writing style?" : "Save your edited writing style?"),
                        destructive: clearing, onConfirm: {
                            m.decide(item, decision: "approve", extra: clearing || profile == proposed ? [:] : ["edited": profile.entry])
                        }) {
                Button("Decline") { m.decide(item, decision: "reject") }
                if !clearing && profile != proposed {
                    Button("Revert edits") { profile = proposed }
                }
            }
            .disabled(!clearing && profile.validation != nil)
        }
        .onAppear { proposed = WritingProfile(item.row("proposed")); profile = proposed }
    }
}

private struct SamplesReview: View {
    @EnvironmentObject var m: Model
    let item: Row
    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    Text(item.text("title")).font(.title2.bold())
                    Card {
                        Label { Text(item.text("summary")).fixedSize(horizontal: false, vertical: true) } icon: {
                            Image(systemName: "eye.slash").foregroundStyle(Color.tideText)
                        }
                    }
                    Hint("Only redacted excerpts and writing statistics go to the agent. You can review the style it proposes before anything is saved.")
                }.padding(24).frame(maxWidth: 760, alignment: .leading).frame(maxWidth: .infinity, alignment: .leading)
            }
            DecisionBar(confirmTitle: "Share sample", question: "Share these redacted excerpts once?", destructive: false,
                        onConfirm: { m.decide(item, decision: "approve") }) {
                Button("Decline") { m.decide(item, decision: "reject") }
            }
        }
    }
}

struct DraftEditor: View {
    @EnvironmentObject var m: Model
    let item: Row
    @State var subject = ""
    @State var bodyText = ""
    @State var error = ""
    @State var saving = false
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                IconTile(symbol: "pencil", tint: .tide, size: 32)
                Text("Edit draft").font(.title2.bold())
            }
            Hint(item.flag("manual") ? "Saving replaces the text you wrote with plain text. Recipients and quoted replies stay in place." : "The send request was declined. Saving replaces the text you wrote with plain text. Quoted history and recipients stay in place. Ask the agent to request a new approval.")
            TextField("Subject", text: $subject).textFieldStyle(.roundedBorder).font(.title3)
            TextEditor(text: $bodyText).font(.system(size: 14)).scrollContentBackground(.hidden).padding(10)
                .background(Color.cardFill, in: RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Color.hairline))
            if !error.isEmpty { Label(error, systemImage: "exclamationmark.triangle.fill").foregroundStyle(.orange) }
            HStack {
                Button("Cancel") { m.edit = nil }.keyboardShortcut(.cancelAction)
                Spacer()
                Primary(saving ? "Saving…" : "Save draft") {
                    saving = true
                    Task {
                        do {
                            let result = try await Bridge.request("edit", ["account": item.text("account"), "identity": item.text("identity"),
                                "revision": item.text("revision"), "local_id": item.int("local_id"), "expected_subject": item.text("subject"),
                                "subject": subject, "body": bodyText, "quote": item.flag("quote")])
                            if item.flag("manual"), item.text("identity") == m.identity {
                                let saved = result.int("local_id")
                                m.openFolder("drafts", reveal: saved > 0 ? saved : item.int("local_id"))
                                m.notice = "Draft saved."
                            } else { m.notice = "Draft saved. A new send request is required." }
                            m.edit = nil
                        } catch { self.error = error.localizedDescription; saving = false }
                    }
                }.disabled(subject.clean.isEmpty || bodyText.clean.isEmpty).keyboardShortcut("s")
            }.disabled(saving)
        }.padding(24).frame(width: 680, height: 520).interactiveDismissDisabled(saving)
            .onAppear { subject = item.text("subject"); bodyText = item.text("intro") }
    }
}
