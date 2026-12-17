import SwiftUI

struct Tray: View {
    @EnvironmentObject var m: Model
    @Environment(\.accessibilityReduceMotion) private var systemReduced
    @State private var hover = ""
    @State private var traySize = CGSize.zero
    private var reduced: Bool { systemReduced || m.motionPaused }
    private var syncing: Bool { m.syncingInbox }
    private var active: Bool { m.trayOpen && !reduced }
    private var requests: Int { m.reviews.count }
    private var statusColor: Color {
        if m.report.flag("paused") { return .secondary }
        if m.report.row("health").flag("stale") { return .orange }
        return m.report.row("health").text("state") == "healthy" ? .teal : .secondary
    }

    var body: some View {
        VStack(alignment:.leading,spacing:9) {
            HStack(spacing:10) {
                Mark(size:32)
                Text("Baton").font(.headline)
                if AppBuild.isBeta {
                    Text(AppBuild.label).font(.caption.bold()).monospacedDigit()
                        .foregroundStyle(Color.tide)
                        .padding(.horizontal,8).padding(.vertical,3)
                        .background(Color.teal.opacity(0.12),in:Capsule())
                }
                Spacer()
                if !systemReduced {
                    Button { m.motionPaused.toggle() } label: {
                        Image(systemName:m.motionPaused ? "play.circle" : "pause.circle")
                            .font(.title3).foregroundStyle(.secondary).frame(width:24,height:24)
                    }.buttonStyle(.plain).help(m.motionPaused ? "Resume motion" : "Pause motion")
                        .accessibilityLabel(m.motionPaused ? "Resume motion" : "Pause motion")
                }
            }.padding(.horizontal,6).padding(.bottom,3)
            if !m.loaded { ProgressView().controlSize(.small) }
            else if m.setup || m.accounts.isEmpty {
                link("Continue setup…","arrow.right.circle") { m.setup = true; m.openWindow() }
            } else {
                Identity().padding(.horizontal,6)
                if !m.identity.isEmpty {
                    summary
                    HStack(spacing:7) {
                        Circle().fill(statusColor).frame(width:7,height:7)
                            .overlay {
                                if active && m.health == "Live sync" && !syncing {
                                    TimelineView(.animation(minimumInterval:1.0/24)) { frame in
                                        let t = frame.date.timeIntervalSinceReferenceDate.truncatingRemainder(dividingBy:2) / 2
                                        Circle().stroke(statusColor.opacity(1-t),lineWidth:1.2).scaleEffect(1+1.6*t)
                                    }.allowsHitTesting(false)
                                }
                            }
                        Text(syncing ? "Syncing Inbox…" : m.health).fontWeight(.medium)
                        Spacer()
                        Text(m.isYahoo ? "On demand" : m.checked).foregroundStyle(.secondary)
                    }.font(.caption).padding(.horizontal,8).padding(.vertical,3)
                }
            }
            if requests > 0 {
                link("Review outgoing mail","checkmark.shield.fill",count:requests,accent:true) { m.show(.reviews) }
                    .transition(reduced ? .identity : .opacity.combined(with:.scale(scale:0.96)))
            }
            if !m.settingsRequest.isEmpty {
                HStack {
                    Button("Review agent settings request…") { m.reviewSettings() }.disabled(!m.busy.isEmpty)
                    Spacer()
                    Button { m.settingsRequest = [:]; m.badge() } label: { Image(systemName:"xmark") }.buttonStyle(.plain)
                }.padding(.horizontal,6)
            }
            if m.loaded && !m.setup && !m.accounts.isEmpty {
                VStack(spacing:2) {
                    if !m.identity.isEmpty {
                        link("Search cached mail…","magnifyingglass") { m.openMail(.all,search:true) }
                        link("Browse cached mail","tray.full") { m.openMail(.all) }
                        Divider().padding(.vertical,5)
                        Group {
                            link(m.isYahoo ? "Refresh Inbox" : "Sync Inbox now","arrow.clockwise") { m.sync("sync-now") }
                            if m.isYahoo {
                                Text("Refresh loads the latest 20 summaries.").font(.caption).foregroundStyle(.secondary)
                            } else if m.report.flag("paused") { link("Resume sync","play") { m.sync("resume") } }
                            else if m.report.row("settings").text("mode","on_demand") != "on_demand" {
                                link("Pause sync","pause") { m.sync("pause") }
                            } else {
                                link("Set up background sync…","arrow.triangle.2.circlepath") { m.show(.sync) }
                            }
                        }.disabled(!m.busy.isEmpty)
                    }
                    link("MCP connections","cable.connector",count:m.clients) { m.show(.agents) }
                }
            }
            if !syncing { Banner() }
            Divider()
            HStack {
                Button { m.show(.updates) } label: {
                    Label(m.update.flag("available") ? "Update available…" : "Settings…",systemImage:"gearshape")
                }
                Spacer()
                Button("Quit") { NSApp.terminate(nil) }.keyboardShortcut("q")
            }.padding(.horizontal,8).padding(.vertical,3).buttonStyle(.plain)
        }
        .padding(14).frame(width:338).fixedSize(horizontal:false,vertical:true).background(.regularMaterial)
        .animation(active ? .easeOut(duration:0.18) : nil,value:requests > 0)
        .onGeometryChange(for:CGSize.self) { $0.size } action: { traySize = $0 }
        .onContinuousHover { phase in
            if active { m.trayPointer.track(phase,in:traySize) }
        }
        .onChange(of:m.trayOpen) { if !m.trayOpen { hover = "" } }
    }

    private var summary: some View {
        HStack(spacing:0) {
            counter(m.isYahoo ? "Cached unread" : "Unread in Inbox","unread",.unread)
            Rectangle().fill(.white.opacity(0.24)).frame(width:1,height:38)
            if m.isYahoo { counter("Cached Inbox","inbox",.inbox) }
            else { counter("Drafts","drafts",.drafts) }
            Spacer(minLength:60)
        }.padding(.horizontal,3).frame(height:91)
            .background { Flight(pointer:m.trayPointer, active:active, syncing:syncing) }
            .clipShape(RoundedRectangle(cornerRadius:16))
            .padding(.horizontal,4)
    }

    private func counter(_ label:String,_ key:String,_ destination:Model.MailShortcut) -> some View {
        let number = m.report.int(key)
        let highlighted = hover == key
        return Button { m.openMail(destination) } label: {
            VStack(alignment:.leading,spacing:2) {
                Text(m.report.isEmpty ? "—" : number.formatted())
                    .font(.system(size:27,weight:.semibold,design:.rounded)).monospacedDigit()
                    .contentTransition(reduced ? .identity : .numericText(value:Double(number)))
                    .animation(active ? .snappy(duration:0.36) : nil,value:number)
                Text(label).font(.callout).opacity(0.9)
            }.foregroundStyle(.white).lineLimit(1).minimumScaleFactor(0.7)
                .padding(.leading,14).frame(width:key == "unread" ? 125 : 99,height:73,alignment:.leading)
                .background(.white.opacity(highlighted ? 0.13 : 0),in:RoundedRectangle(cornerRadius:11))
                .contentShape(Rectangle())
        }.buttonStyle(.plain)
            .help((m.isYahoo ? "Show " : "Show cached ") + label.lowercased())
            .onHover { entered in highlight(key,entered) }
    }

    private func highlight(_ key:String,_ entered:Bool) {
        if entered { hover = key } else if hover == key { hover = "" }
    }

    private func link(_ title:String, _ icon:String, count:Int? = nil, accent:Bool = false,
                      action:@escaping () -> Void) -> some View {
        let over = hover == icon
        return Button(action:action) {
            HStack(spacing:10) {
                if syncing && icon == "arrow.clockwise" && active {
                    TimelineView(.animation(minimumInterval:1.0/30)) { frame in
                        Image(systemName:icon).rotationEffect(.degrees(frame.date.timeIntervalSinceReferenceDate
                            .truncatingRemainder(dividingBy:1)*360))
                    }.frame(width:21)
                } else {
                    Image(systemName:icon).frame(width:21)
                        .foregroundStyle(accent || over ? Color.teal : .secondary)
                        .scaleEffect(active && over ? 1.14 : 1)
                }
                Text(title).fontWeight(accent ? .semibold : .regular)
                Spacer()
                if let count {
                    Text(count.formatted()).font(.caption.bold()).monospacedDigit()
                        .contentTransition(reduced ? .identity : .numericText(value:Double(count)))
                        .animation(active ? .snappy(duration:0.3) : nil,value:count)
                        .padding(.horizontal,7).padding(.vertical,2)
                        .background(.primary.opacity(0.09),in:Capsule())
                }
                if over { Image(systemName:"chevron.right").font(.caption2.bold()).foregroundStyle(.secondary) }
            }.frame(height:32).padding(.horizontal,9)
                .background(Color.teal.opacity(over ? 0.18 : accent ? 0.1 : 0),in:RoundedRectangle(cornerRadius:9))
                .contentShape(Rectangle())
                .animation(active ? .snappy(duration:0.18) : nil,value:over)
        }.buttonStyle(.plain).onHover { entered in highlight(icon,entered) }
    }
}

/// The menu's only continuous artwork. Keep the text and click targets stationary.
private struct Flight: View {
    let pointer: SetupPointer
    let active: Bool
    let syncing: Bool
    @State private var start = Date()
    var body: some View {
        TimelineView(.animation(minimumInterval:1.0/30,paused:!active)) { frame in
            let t = active ? max(0,frame.date.timeIntervalSince(start)) : 0
            let pos = active ? pointer.position(at:frame.date) : .zero
            let entry = active ? exp(-t*7) : 0
            let x = 253 + pos.x*13 + 5*sin(t*1.9) - entry*96
            let y = 39 + pos.y*7 + 5*cos(t*1.9) + entry*54
            ZStack(alignment:.topLeading) {
                LinearGradient(colors:[Color(red:0.045,green:0.14,blue:0.24),.sea,Color.tide],
                               startPoint:.topLeading,endPoint:.bottomTrailing)
                Canvas { ctx,size in
                    for n in 0..<27 {
                        let i = Double(n)
                        let px = 12 + Double(n*83 % 286) - pos.x*7 + 3*sin(t+i)
                        let py = 4 + Double(n*47 % 78) - pos.y*4 + 2*cos(t+i)
                        let r = n%3 == 0 ? 2.3 : 1.4
                        ctx.fill(Path(ellipseIn:CGRect(x:px,y:py,width:r,height:r)),
                                 with:.color(.white.opacity((px < 200 ? 0.13 : 0.55) * (0.8+sin(t*2+i)*0.2))))
                    }
                    for layer in 0..<3 {
                        let depth = Double(layer)
                        var wave = Path()
                        wave.move(to:CGPoint(x:-2,y:size.height))
                        for i in stride(from:0,through:310,by:4) {
                            let h = 78 + depth*4 + sin(Double(i)/48+t*0.85+depth)*6
                            wave.addLine(to:CGPoint(x:Double(i),y:h+pos.y*depth*2))
                        }
                        wave.addLine(to:CGPoint(x:310,y:size.height))
                        ctx.fill(wave,with:.color(.mint.opacity(0.12)))
                    }
                    var path = Path()
                    path.move(to:CGPoint(x:174,y:94))
                    path.addCurve(to:CGPoint(x:x-11,y:y+8),
                                  control1:CGPoint(x:193,y:58+pos.y*10),control2:CGPoint(x:220,y:80))
                    ctx.stroke(path,with:.color(.white.opacity(0.65)),
                               style:StrokeStyle(lineWidth:1.5,lineCap:.round,dash:[2,5],dashPhase:-t*(syncing ? 40 : 10)))
                }
                Image(systemName:"paperplane.fill").font(.system(size:29)).foregroundStyle(.white)
                    .rotationEffect(.degrees(6 + sin(t*1.9)*7 + pos.x*8))
                    .shadow(color:.black.opacity(0.22),radius:4,y:4)
                    .position(x:x,y:y)
            }
        }.allowsHitTesting(false).accessibilityHidden(true)
            .onChange(of:active) { if active { start = Date() } }
    }
}
