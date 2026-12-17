import SwiftUI

func discardUpdate(_ result: Row) {
    let path = URL(fileURLWithPath:result.text("stage")).standardizedFileURL
    if path.lastPathComponent.hasPrefix(".exchange-update-") &&
       path.deletingLastPathComponent().path == Bundle.main.bundleURL.deletingLastPathComponent().path {
        try? FileManager.default.removeItem(at:path)
    }
}

@MainActor func launchInstaller(_ result:Row, _ selection:String) throws {
    let helper = Process()
    helper.executableURL = Bridge.runtime
    helper.arguments = ["-I","-B","-m","exchange_mail.desktop_update",result.text("stage"),String(getpid()),selection]
    helper.standardOutput = FileHandle.nullDevice
    helper.standardError = FileHandle.nullDevice
    try helper.run()
}

#if DEBUG
func sample(_ op:String) -> Row {
    switch op {
    case "folders":
        let names = ["Archive", "Clients", "Events", "Invoices", "Junk Email", "Projects", "Design", "Deleted Items"]
        let rows:[Row] = names.enumerated().map { i,name in
            ["folder_id":"test-\(i)","display_name":name,"path":name == "Design" ? "Projects/Design" : name,"messages":(i+1)*9]
        }
        return ["folders":rows]
    case "category-colors": return ["colors":["Design":"purple","This week":"teal"]]
    case "refresh-folder": return ["ids":[4,3,2,1]]
    case "search" where CommandLine.arguments.contains("--drafts"):
        return ["messages":[["local_id":4,"folder":"drafts","subject":"Re: Revised design options","preview":"Thanks for the mockups. Let’s use the second option.","to":["morgan@example.org"]]]]
    case "search":
        return ["messages":[
            ["local_id":4,"is_read":false,"categories":["Design","This week"],"is_flagged":true,"subject":"Revised design options","from_name":"Morgan Li","received":"2026-12-16T17:23:00Z","has_attachments":true,"preview":"The second layout has a lot more room for the project timeline."],
            ["local_id":3,"is_read":false,"subject":"Planning session","from_name":"Casey Park","received":"2026-12-16T14:32:00Z","preview":"Would Thursday work for you?"],
            ["local_id":2,"is_read":true,"subject":"Q4 budget","from_name":"Jules Carr","received":"2026-12-15T16:06:00Z","preview":"I have attached the latest numbers for your review."],
            ["local_id":1,"is_read":true,"subject":"Welcome aboard","from_name":"Sam Rivera","received":"2026-12-14T19:00:00Z","preview":"Welcome to our team."]]]
    case "fetch" where CommandLine.arguments.contains("--drafts"):
        return ["local_id":4,"is_draft":true,"draft_revision":"example","folder":"drafts","subject":"Re: Revised design options","to":["morgan@example.org"],"body":"Thanks for the mockups. Let’s use the second option."]
    case "read", "fetch":
        return ["local_id":4,"is_read":false,"is_flagged":true,"categories":["Design","This week"],"subject":"Revised design options","from_name":"Morgan Li","received":"2026-12-16T17:23:00Z","from":"morgan@example.org","to":["alex@example.org"],"body":"Hi Alex,\n\nThe second layout has a lot more room for the project timeline. I’ve put both versions in the attached PDF.\n\nWhich do you prefer?\n\nMorgan","attachments":[["name":"Design review.pdf","cached":true]]]
    case "hosts": return ["hosts":[["host":"codex","status":"registered"],["host":"claude-code","status":"detected"],["host":"claude-desktop","status":"registered"]]]
    case "status": return ["health":["state":"healthy"],"settings":["mode":"inbox","days":30],"inbox":117,"unread":8,"drafts":3,"worker":["mode":"streaming","checked_at":Int(Date().timeIntervalSince1970)-12]]
    case "writing-style": return ["enabled":true,"preferred_format":"plain",
        "summary":"Start with the decision. Keep routine replies short.",
        "guide":"## Team replies\nSkip the greeting in an active thread. Use one short paragraph.\n\n## Client updates\nExplain what changed and give the next step."]
    case "signatures": return ["new":["markdown":"**Alex Morgan**\nDesign lead\n[Website](https://example.org)"]]
    case "preview": return ["html":"<b>Alex Morgan</b><br>Design lead<br>Website"]
    default: return [:]
    }
}
@MainActor func snapshots(_ model:Model) {
    let destination = URL(fileURLWithPath:CommandLine.arguments.last!)
    let trayMovie = CommandLine.arguments.contains("--tray")
    let movie = CommandLine.arguments.contains("--motion") || trayMovie
    model.motionPaused = CommandLine.arguments.contains("--still")
    let size = CommandLine.arguments.contains("--wide") ? NSSize(width:1700,height:760) : CommandLine.arguments.contains("--compact") ? NSSize(width:970,height:650) : NSSize(width:1100,height:730)
    let window = NSWindow(contentRect:NSRect(origin:.zero,size:size),styleMask:.borderless,backing:.buffered,defer:false)
    let view = NSHostingView(rootView:Root().environmentObject(model).tint(.tide))
    view.sizingOptions = []
    window.contentView = view
    window.setContentSize(size)
    if CommandLine.arguments.contains("--dark") { window.appearance = NSAppearance(named:.darkAqua) }
    window.setFrameOrigin(NSPoint(x:-5000,y:-5000))
    window.orderFrontRegardless()
    model.setup = true
    _ = Task {
        for i in 0..<(CommandLine.arguments.contains("--upgrade") ? 1 : trayMovie ? 4 : movie ? 6 : 10) {
            if i == (trayMovie ? 0 : 1) {
                model.label = "work"
                model.loaded = true
                model.report = sample("status")
                model.listening = true
                model.clients = 2
                model.hostNames = ["Claude","Codex"]
                model.accounts = [["account":"work","address":"alex@example.org","access":"read","identity":"fixture"]]
            }
            if CommandLine.arguments.contains("--upgrade") {
                model.upgradePlan = ["items":["codex","claude-code","claude-desktop","sync:work"].map { ["name":$0,"token":"fixture"] }]
            } else if trayMovie {
                model.setup = false
                switch i {
                case 0:
                    model.trayOpen = true
                    model.reviews = [["id":"fixture"]]
                    let tray = NSHostingView(rootView:Tray().environmentObject(model).tint(.tide).background(Color.canvas))
                    tray.sizingOptions = []
                    window.contentView = tray
                    window.setContentSize(NSSize(width:338,height:490))
                case 1:
                    model.syncingInbox = true
                case 2:
                    model.syncingInbox = false
                    model.report["unread"] = 11
                    model.report["worker"] = ["mode":"streaming","checked_at":Int(Date().timeIntervalSince1970)]
                default:
                    model.reviews.append(["id":"fixture2"])
                    model.report["drafts"] = 4
                }
            } else if i < 6 { model.step = i } else {
                if i == 8 && CommandLine.arguments.contains("--drafts") { model.mailFolder = "drafts" }
                model.setup = false; model.page = i == 6 ? .updates : i == 7 ? .reviews : .mail
                if i == 6 && CommandLine.arguments.contains("--writing-style") { model.page = .writingStyle }
                if i == 6, let at = CommandLine.arguments.firstIndex(of:"--page"), CommandLine.arguments.indices.contains(at+1),
                   let page = Page.allCases.first(where: { "\($0)" == CommandLine.arguments[at+1] }) { model.page = page }
                model.reviews = sampleReviews()
                model.reviewing = model.reviews.first?.text("id") ?? ""
            }
            if i == 9 {
                model.trayOpen = true
                window.contentView = NSHostingView(rootView:Tray().environmentObject(model).tint(.tide).background(Color.canvas))
                window.setContentSize(NSSize(width:338,height:520))
            }
            if movie {
                // Exercise the same hover path as a mouse, without moving the user's cursor.
                guard let capture = window.contentView else { exit(2) }
                let start = Date()
                for frame in (i*60)..<((i+1)*60) {
                    let t = Double(frame)/30
                    let wait = Double(frame % 60)/30 - Date().timeIntervalSince(start)
                    try await Task.sleep(for:.seconds(max(0.01,wait)))
                    let bounds = capture.bounds
                    let location = CGPoint(x:bounds.width*(0.5+0.46*sin(t*1.5)), y:bounds.height*(0.5+0.4*sin(t*2.25)))
                    (trayMovie ? model.trayPointer : model.setupPointer).track(.active(location),in:bounds.size)
                    let scale = trayMovie ? 2 : 1
                    guard let rep = NSBitmapImageRep(bitmapDataPlanes:nil,pixelsWide:Int(bounds.width)*scale,
                            pixelsHigh:Int(bounds.height)*scale,bitsPerSample:8,samplesPerPixel:4,hasAlpha:true,
                            isPlanar:false,colorSpaceName:.deviceRGB,bytesPerRow:0,bitsPerPixel:0) else { exit(2) }
                    rep.size = bounds.size
                    capture.cacheDisplay(in:bounds,to:rep)
                    let file = destination.appendingPathComponent(String(format:"frame-%04d.jpg",frame))
                    try rep.representation(using:.jpeg,properties:[.compressionFactor:0.94])?.write(to:file)
                }
                continue
            }
            try await Task.sleep(for:.milliseconds(750))
            guard let view = window.contentView else { exit(2) }
            let bounds = view.bounds
            if let rep = view.bitmapImageRepForCachingDisplay(in:bounds) {
                view.cacheDisplay(in:bounds,to:rep)
                try rep.representation(using:.png,properties:[:])?.write(to:destination.appendingPathComponent("step-\(i).png"))
            }
        }
        exit(0)
    }
}
/// Synthetic approval requests for `--review send|delete|style|samples|none|many`.
func sampleReviews() -> [Row] {
    let args = CommandLine.arguments
    let kind = args.firstIndex(of:"--review").flatMap { args.indices.contains($0+1) ? args[$0+1] : nil } ?? "send"
    let now = Date().timeIntervalSince1970
    let base:Row = ["host":"Claude Code","account":"work","expires":now+84,"received":now-31]
    let send = base.adding(["id":"send","kind":"send","subject":"Project update for Thursday","sender":"alex@example.org",
        "to":["casey@example.org"],"cc":["jordan@example.org"],"revision":"r1","local_id":7,"quote":false,
        "details":"Cc: jordan@example.org\nBcc: none\nReply-To: none\nAttachments: 1\n  File: agenda.pdf (48211 reported bytes)\nLink: https://example.org/plan",
        "intro":"Hi Casey,\n\nThanks for the update! I've attached the agenda for Thursday.\n\nAlex",
        "body":"Hi Casey,\n\nThanks for the update! I've attached the agenda for Thursday.\n\nAlex",
        "html":"<p>Hi Casey,</p><p>Thanks for the update! I've attached the <b>agenda</b> for Thursday.</p><p>Alex</p>"])
    let delete = base.adding(["id":"delete","kind":"delete","action":"delete_messages","provider":"Outlook","title":"Move to Deleted Items?",
        "summary":"0 folders · 3 messages move to Deleted Items. Nothing is permanently deleted.",
        "items":[["title":"Weekly newsletter","detail":"news@example.org · Inbox","icon":"envelope"],
                 ["title":"Your receipt","detail":"store@example.org · Inbox","icon":"envelope"],
                 ["title":"Lunch?","detail":"sam@example.org · Archive","icon":"envelope"]],"more":0])
    let style = base.adding(["id":"style","kind":"style","action":"save","replaces":true,"changed":["guide","summary"],
        "proposed":["enabled":true,"preferred_format":"markdown","summary":"Warm, brief and direct.",
                    "guide":"# Replies\n- Lead with the answer.\n- Keep paragraphs short.\n- Sign off with \"Thanks, Alex\"."]])
    let samples = base.adding(["id":"samples","kind":"samples","title":"Share redacted Sent excerpts?",
        "summary":"Sample the Sent mail from 2025-12-18 through 2026-12-17 in this account. Up to 40 redacted excerpts and writing statistics will go to your connected AI agent. No profile will be saved and no email will be sent."])
    switch kind {
    case "none": return []
    case "delete": return [delete]
    case "style": return [style]
    case "samples": return [samples]
    case "many": return [send, delete.adding(["host":"Codex"]), style]
    default: return [send]
    }
}
#endif