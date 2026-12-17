import SwiftUI
import UniformTypeIdentifiers

private struct WritingProfile: Equatable {
    static let guideLimit = 65_536
    static let summaryLimit = 500
    var enabled: Bool
    var summary, format, guide: String

    init(_ row: Row = [:]) {
        enabled = row.isEmpty || row.flag("enabled")
        summary = row.text("summary")
        format = row.text("preferred_format","markdown")
        guide = row.text("guide")
    }
    var entry: Row {
        ["enabled":enabled,"summary":summary,"preferred_format":format,"guide":guide]
    }
    // Match Python's character counts even for emoji and combining marks.
    private static func containsControl(_ text:String) -> Bool {
        text.unicodeScalars.contains {
            switch $0.value {
            case 0...8, 11, 12, 14...31, 127...159: return true
            default: return false
            }
        }
    }
    var validation: String? {
        if guide.clean.isEmpty { return "Add a guide before saving." }
        if summary.unicodeScalars.count > Self.summaryLimit { return "Shorten the summary to 500 characters." }
        if guide.unicodeScalars.count > Self.guideLimit { return "Shorten the guide to 65,536 characters." }
        if Self.containsControl(guide) || Self.containsControl(summary) {
            return "Remove control characters from the guide or summary."
        }
        return nil
    }

    static func readGuide(_ url: URL) throws -> String {
        guard url.isFileURL, try url.resourceValues(forKeys:[.isRegularFileKey]).isRegularFile == true else {
            throw Problem("Choose a local Markdown or text file.")
        }
        let input = try FileHandle(forReadingFrom:url)
        defer { try? input.close() }
        // Four bytes per Unicode scalar plus an optional UTF-8 byte order mark.
        let limit = 4 * guideLimit + 3
        var bytes = Data()
        while bytes.count <= limit, let chunk = try input.read(upToCount:limit + 1 - bytes.count), !chunk.isEmpty {
            bytes.append(chunk)
        }
        if bytes.starts(with:[0xef,0xbb,0xbf]) { bytes.removeFirst(3) }
        let tooLong = Problem("Choose a guide with at most 65,536 characters.")
        guard bytes.count <= 4 * guideLimit else { throw tooLong }
        guard let text = String(data:bytes,encoding:.utf8), !containsControl(text), !text.clean.isEmpty else {
            throw Problem("Choose a nonempty Markdown or text file saved as UTF-8.")
        }
        guard text.unicodeScalars.count <= guideLimit else { throw tooLong }
        return text
    }
}

struct WritingStyle: View {
    @EnvironmentObject private var m: Model
    let account, identity: String
    @State private var profile = WritingProfile()
    @State private var saved = WritingProfile()
    @State private var ready = false
    @State private var preview = false
    @State private var clearing = false
    @State private var problem = ""
    @State private var status = ""

    private var target: Row { ["account":account,"identity":identity] }
    private var active: Bool {
        !identity.isEmpty && m.identity == identity && m.label == account && m.page == .writingStyle && !m.setup
    }
    private var changed: Bool { profile != saved }

    var body: some View {
        VStack(alignment:.leading,spacing:20) {
            if active && ready {
                LearnWritingStyle(account:account,identity:identity)
                Card {
                    HStack {
                        Toggle("Use for AI drafts and replies",isOn:$profile.enabled).toggleStyle(.switch)
                        Spacer()
                        Text(m.address).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                    }
                    Hint("When enabled, AI apps with draft or write access can read this guide. Keep sensitive details out of it. Manage signatures separately in Signatures.")
                    Picker("Preferred email format",selection:$profile.format) {
                        Text("Plain text").tag("plain")
                        Text("Markdown").tag("markdown")
                        Text("HTML").tag("html")
                    }.pickerStyle(.segmented)
                    HStack {
                        Text("Summary").font(.headline)
                        Text("Optional").foregroundStyle(.secondary)
                        Spacer()
                        counter(profile.summary,WritingProfile.summaryLimit)
                    }
                    TextField("Describe your usual tone and length in one or two sentences.",text:$profile.summary,axis:.vertical)
                        .lineLimit(2...4).textFieldStyle(.roundedBorder)
                }
                Card {
                    HStack {
                        Text("Markdown guide").font(.headline)
                        counter(profile.guide,WritingProfile.guideLimit)
                        Spacer()
                        Button("Import…") { choose() }.help("Import a local UTF-8 Markdown or plain text file")
                        Picker("Guide view",selection:$preview) {
                            Text("Edit").tag(false)
                            Text("AI preview").tag(true)
                        }.labelsHidden().pickerStyle(.segmented).fixedSize()
                    }
                    Group {
                        if preview {
                            previewPane
                        } else {
                            TextEditor(text:$profile.guide).font(.body.monospaced())
                                .scrollContentBackground(.hidden).accessibilityLabel("Markdown writing guide")
                        }
                    }.frame(height:190).padding(8)
                        .overlay(RoundedRectangle(cornerRadius:8).stroke(.secondary.opacity(0.3)))
                    Hint(preview ? "This preview shows the instructions an agent can read, including your unsaved edits." :
                        "Describe greetings, sentence length and wording you prefer. Importing replaces the editor text. Save before switching pages or accounts.")
                }
                HStack {
                    Primary("Save writing style") { write(clear:false) }.disabled(!changed || profile.validation != nil)
                    if !saved.guide.isEmpty {
                        Button("Clear…",role:.destructive) { clearing = true }
                            .confirmationDialog("Clear the writing style for \(m.address)?",isPresented:$clearing,titleVisibility:.visible) {
                                Button("Clear writing style",role:.destructive) { write(clear:true) }
                                Button("Cancel",role:.cancel) {}
                            } message: { Text("This removes the guide, summary and format preference, including unsaved edits. Signatures stay unchanged.") }
                    }
                    Spacer()
                    if changed {
                        Button("Revert") { profile = saved; problem = "" }
                        Text("Unsaved changes").foregroundStyle(.secondary)
                    } else { Text(status).foregroundStyle(.secondary) }
                }
            } else if active && problem.isEmpty { ProgressView("Loading writing style…") }
            if active && ready && changed, let hint = profile.validation {
                Text(hint).foregroundStyle(.orange)
            }
            if active && !problem.isEmpty {
                Text(problem).foregroundStyle(.orange).fixedSize(horizontal:false,vertical:true)
                if !ready { Button("Try again") { Task { await load() } } }
            }
        }.task(id:m.busy.isEmpty) {
            if m.busy.isEmpty && !ready { await load() }
        }
    }

    private var previewPane: some View {
        ScrollView {
            VStack(alignment:.leading,spacing:10) {
                if !profile.enabled { Label("Disabled after saving",systemImage:"eye.slash") }
                Text("Preferred format • " + profile.format).font(.callout.bold())
                if !profile.summary.clean.isEmpty { Text(verbatim:profile.summary) }
                Divider()
                // Preserve the exact Markdown an agent reads. Do not resolve links or remote images.
                if profile.guide.clean.isEmpty { Hint("Write or import a guide to preview it here.") }
                else { Text(verbatim:profile.guide).font(.body.monospaced()) }
            }.textSelection(.enabled).frame(maxWidth:.infinity,alignment:.leading)
        }
    }

    private func counter(_ text:String,_ limit:Int) -> some View {
        let count = text.unicodeScalars.count
        return Text("\(count.formatted()) / \(limit.formatted())").font(.caption.monospacedDigit())
            .foregroundStyle(count > limit ? Color.orange : .secondary)
    }

    private func choose() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.plainText] + ["md","markdown"].compactMap { UTType(filenameExtension:$0) }
        panel.prompt = "Import"
        guard panel.runModal() == .OK, let url = panel.url, active else { return }
        do {
            profile.guide = try WritingProfile.readGuide(url)
            preview = false
            problem = ""
        } catch { problem = error.localizedDescription }
    }

    private func load() async {
        guard active else { return }
        problem = ""
        do {
            let data = try await Bridge.request("writing-style",target)
            guard !Task.isCancelled, active else { return }
            saved = WritingProfile(data)
            profile = saved
            status = data.isEmpty ? "No guide saved" : saved.enabled ? "Enabled" : "Disabled"
            ready = true
        } catch { if !Task.isCancelled && active { problem = error.localizedDescription } }
    }

    private func write(clear:Bool) {
        guard active, ready, clear || profile.validation == nil else { return }
        var args = target.adding(["expected":saved.guide.isEmpty ? Row() : saved.entry])
        if !clear { args["entry"] = profile.entry }
        problem = ""
        m.perform(clear ? "Clearing writing style…" : "Saving writing style…") {
            guard active else { return }
            do {
                let data = try await Bridge.request(clear ? "clear-writing-style" : "set-writing-style",args)
                guard active else { return }
                saved = WritingProfile(data)
                profile = saved
                status = clear ? "Writing style cleared" : saved.enabled ? "Saved and enabled" : "Saved and disabled"
                if clear { preview = false }
            } catch { if active { problem = error.localizedDescription } }
        }
    }
}
