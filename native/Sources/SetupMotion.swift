import SwiftUI

/// Sample the cursor at the illustration's frame rate. Mouse movement never
/// invalidates form controls, or retargets the timed letter and plane animations.
final class SetupPointer {
    private var origin = CGPoint.zero
    private var target = CGPoint.zero
    private var lastMove = Date.distantPast

    func position(at date:Date) -> CGPoint {
        let lag = exp(-max(0,date.timeIntervalSince(lastMove)) * 12)
        return CGPoint(x:target.x + (origin.x - target.x) * lag,
                       y:target.y + (origin.y - target.y) * lag)
    }

    func track(_ phase:HoverPhase, in size:CGSize) {
        let now = Date()
        origin = position(at:now)
        lastMove = now
        guard case .active(let location) = phase, size.width > 0, size.height > 0 else {
            target = .zero
            return
        }
        target = CGPoint(x:min(1,max(-1,2 * location.x / size.width - 1)),
                         y:min(1,max(-1,2 * location.y / size.height - 1)))
    }
}

struct SetupEntrance: ViewModifier {
    let reduced: Bool
    let index: Int
    let backwards: Bool
    @State private var visible = false

    func body(content: Content) -> some View {
        let settled = reduced || visible
        content
            .opacity(settled ? 1 : 0)
            .offset(x: settled ? 0 : (backwards ? -1 : 1) * CGFloat(28 + index * 14),
                    y: settled ? 0 : 8)
            .onAppear {
                guard !reduced else { visible = true; return }
                withAnimation(.spring(duration:0.48, bounce:0.12).delay(Double(index) * 0.055)) {
                    visible = true
                }
            }
    }
}

struct SetupRail: View {
    let step: Int
    let pointer: SetupPointer
    let reduced: Bool
    let toggle: (() -> Void)?
    let height: CGFloat
    let names: [String]
    let position: Int
    private let pitch: CGFloat = 46

    var body: some View {
        VStack(alignment:.leading,spacing:0) {
            HStack(spacing:12) {
                Mark(size:36)
                VStack(alignment:.leading,spacing:3) {
                    Text("Baton").font(.title3.bold())
                    Text(AppBuild.label.uppercased()).font(.caption2.bold()).tracking(1.4).opacity(0.75)
                }
            }.padding(.horizontal,32).padding(.top,50)
            LetterScene(step:step, pointer:pointer, reduced:reduced)
                .frame(height:min(320,max(162,height - 453)))
                .allowsHitTesting(false).accessibilityHidden(true)
            VStack(alignment:.leading,spacing:0) {
                ForEach(names.indices,id:\.self) { i in
                    HStack(spacing:14) {
                        ZStack {
                            Circle().fill(i <= position ? .white : Color(red:0.1,green:0.34,blue:0.4))
                            if i < position {
                                Image(systemName:"checkmark").font(.caption.bold()).foregroundStyle(Color.sea)
                                    .transition(.scale(scale:0.1).combined(with:.opacity))
                            } else {
                                Text("\(i+1)").font(.callout.bold()).foregroundStyle(i == position ? Color.sea : .white)
                            }
                        }.frame(width:26,height:26).scaleEffect(i == position ? 1.1 : 1)
                        Text(names[i]).fontWeight(i == position ? .semibold : .regular)
                            .opacity(i == position ? 1 : 0.76)
                    }.frame(height:pitch)
                        .accessibilityElement(children:.ignore)
                        .accessibilityLabel(names[i] + (i == position ? ", current" : i < position ? ", complete" : ""))
                }
            }.frame(maxWidth:.infinity,alignment:.leading)
            .background(alignment:.topLeading) {
                ZStack(alignment:.topLeading) {
                    Capsule().fill(.white.opacity(0.18)).frame(width:2,height:pitch * CGFloat(names.count-1))
                    Capsule().fill(.mint).frame(width:2,height:pitch * CGFloat(position))
                    Circle().stroke(.mint.opacity(0.78),lineWidth:1.5)
                        .frame(width:36,height:36).offset(x:-17,y:pitch * CGFloat(position)-18)
                }.offset(x:12,y:pitch/2)
            }
            .background(alignment:.top) {
                RoundedRectangle(cornerRadius:13).fill(.white.opacity(0.105))
                    .frame(height:pitch-2).padding(.horizontal,-15).offset(y:pitch * CGFloat(position)+1)
            }
            .animation(reduced ? nil : .spring(duration:0.46,bounce:0.18),value:step)
            .padding(.horizontal,38)
            Spacer(minLength:20)
            HStack {
                Label("Encrypted on this Mac",systemImage:"lock.fill").font(.callout)
                Spacer()
                if let toggle {
                    Button(action:toggle) {
                        Image(systemName:reduced ? "play.circle" : "pause.circle")
                            .font(.title3).frame(width:26,height:26).contentShape(Rectangle())
                    }.buttonStyle(.plain)
                        .accessibilityLabel(reduced ? "Resume motion" : "Pause motion")
                        .help(reduced ? "Resume motion" : "Pause motion")
                }
            }.foregroundStyle(.white.opacity(0.8)).padding(.horizontal,38).padding(.bottom,24)
        }
        .foregroundStyle(.white)
        .frame(width:282,height:height,alignment:.top)
        .background(LinearGradient(colors:[Color(red:0.035,green:0.12,blue:0.22),.sea,
                                          Color(red:0.015,green:0.31,blue:0.33)],
                                   startPoint:.topLeading,endPoint:.bottomTrailing))
        .clipped()
    }
}

/// An open paper envelope with the back, insert and front folds at different depths.
struct LetterScene: View {
    let step: Int
    let pointer: SetupPointer
    let reduced: Bool
    var icon: String? = nil
    /// Rest without a jump: time resumes where it stopped.
    var frozen = false
    @Environment(\.controlActiveState) private var active
    @State private var start = Date()
    @State private var changed = Date()
    @State private var pausedAt: Date?
    private let icons = ["at","lock.shield.fill","signature","arrow.triangle.2.circlepath","puzzlepiece.extension.fill","checkmark"]

    private var paused: Bool {
        #if DEBUG
        if CommandLine.arguments.contains("--snapshot") { return reduced }
        #endif
        return reduced || frozen || active == .inactive
    }

    var body: some View {
        GeometryReader { bounds in
            TimelineView(.animation(minimumInterval:1.0/30, paused:paused)) { frame in
                let time = reduced ? 0 : frame.date.timeIntervalSince(start)
                let age = reduced ? 10 : max(0,frame.date.timeIntervalSince(changed))
                let mouse = reduced ? CGPoint.zero : pointer.position(at:frame.date)
                let rise = min(1,age / 0.72)
                let lift = 1 - pow(1 - rise, 3) * cos(rise * 6.4)
                ZStack {
                    Circle().fill(RadialGradient(colors:[.mint.opacity(0.49),.cyan.opacity(0.18),.clear],
                                                center:.center,startRadius:0,endRadius:148))
                        .frame(width:300,height:300)
                        .scaleEffect(1 + sin(time*1.2)*0.09)
                        .offset(x:-mouse.x*20,y:-mouse.y*12)
                    Sky(time:time, burst:age, complete:step == 5, foreground:false, mouse:mouse)
                        .offset(x:-mouse.x*10,y:-mouse.y*5)
                    letter(mouse, lift:lift, time:time)
                        .transformEffect(tilt(mouse))
                        .rotationEffect(.degrees(-7 + 2.5*sin(time*1.22) + (1-lift)*12))
                        .offset(x:mouse.x*14, y:mouse.y*9 + sin(time*1.7)*5)
                    Sky(time:time, burst:age, complete:step == 5, foreground:true, mouse:mouse)
                        .offset(x:mouse.x*24,y:mouse.y*14)
                }
                .frame(width:282,height:242)
                .scaleEffect(min(1,bounds.size.height/242))
                .frame(width:bounds.size.width,height:bounds.size.height)
            }
        }
        .onChange(of:step) { changed = Date() }
        .onChange(of:paused) {
            if paused { pausedAt = Date() }
            else if let pausedAt {
                let gap = Date().timeIntervalSince(pausedAt)
                start += gap; changed += gap
                self.pausedAt = nil
            }
        }
    }

    // Orthographic projection around the envelope's center. This also
    // renders in AppKit's bitmap-backed views without a separate 3D layer.
    private func tilt(_ mouse:CGPoint) -> CGAffineTransform {
        let pitch = -mouse.y * 0.26
        let yaw = mouse.x * 0.36
        let shear = sin(pitch)*sin(yaw)
        return CGAffineTransform(a:cos(yaw),b:0,c:shear,d:cos(pitch),
                                 tx:71 * (1-cos(yaw)) - 91*shear,ty:91 * (1-cos(pitch)))
    }

    private func letter(_ mouse: CGPoint, lift: Double, time: Double) -> some View {
        let pocket = RoundedRectangle(cornerRadius:10)
        return ZStack {
            Path { p in
                p.move(to:CGPoint(x:0,y:55))
                p.addLine(to:CGPoint(x:55,y:9))
                p.addQuadCurve(to:CGPoint(x:77,y:9),control:CGPoint(x:66,y:-1))
                p.addLine(to:CGPoint(x:132,y:55))
                p.closeSubpath()
            }.fill(LinearGradient(colors:[.mint,.teal],startPoint:.top,endPoint:.bottom))
                .frame(width:132,height:60).offset(y:-9)
            pocket.fill(Color(red:0.02,green:0.36,blue:0.44)).frame(width:132,height:84).offset(y:55)
            VStack(spacing:9) {
                Image(systemName:icon ?? icons[step]).font(.system(size:29,weight:.semibold))
                    .foregroundStyle(Color.sea).frame(height:32)
                Capsule().fill(Color.tide.opacity(0.32)).frame(width:64,height:4)
                Capsule().fill(Color.tide.opacity(0.18)).frame(width:40,height:4)
            }
            .padding(.bottom,24)
            .frame(width:108,height:125)
            .background(LinearGradient(colors:[.white,Color(red:0.85,green:1,blue:0.98)],
                                       startPoint:.top,endPoint:.bottom),in:RoundedRectangle(cornerRadius:10))
            .shadow(color:Color.sea.opacity(0.27),radius:5,y:4)
            .rotationEffect(.degrees(4 - lift*4))
            .offset(x:mouse.x*3, y:31 - lift * 30 + sin(time*1.7+0.7)*1.7)
            ZStack {
                Path { p in
                    p.move(to:.zero); p.addLine(to:CGPoint(x:132,y:84))
                    p.addLine(to:CGPoint(x:0,y:84)); p.closeSubpath()
                    p.move(to:CGPoint(x:132,y:0)); p.addLine(to:CGPoint(x:132,y:84))
                    p.addLine(to:CGPoint(x:0,y:84)); p.closeSubpath()
                }.fill(LinearGradient(colors:[Color(red:0.38,green:1,blue:0.92),.teal],
                                      startPoint:.topLeading,endPoint:.bottomTrailing))
                Path { p in
                    p.move(to:CGPoint(x:-5,y:84)); p.addLine(to:CGPoint(x:55,y:40))
                    p.addQuadCurve(to:CGPoint(x:77,y:40), control:CGPoint(x:66,y:32))
                    p.addLine(to:CGPoint(x:137,y:84)); p.closeSubpath()
                }.fill(LinearGradient(colors:[Color(red:0.59,green:1,blue:0.97),Color(red:0.13,green:0.8,blue:0.81)],
                                      startPoint:.topLeading,endPoint:.bottomTrailing))
                    .shadow(color:.black.opacity(0.18),radius:3,y:-2)
            }.frame(width:132,height:84).clipShape(pocket)
                .overlay(pocket.stroke(.white.opacity(0.26),lineWidth:1))
                .offset(y:55)
        }.frame(width:142,height:182)
            .shadow(color:Color.black.opacity(0.23),radius:10,y:9)
    }
}

/// The plane follows an ellipse, disappearing behind the letter on its far side.
private struct Sky: View {
    let time: Double
    let burst: Double
    let complete: Bool
    let foreground: Bool
    let mouse: CGPoint

    private func orbit(_ angle: Double) -> CGPoint {
        let x = 110 * cos(angle), y = 53 * sin(angle)
        return CGPoint(x:141 + x*0.93 + y*0.37,y:130 - x*0.37 + y*0.93)
    }
    var body: some View {
        let angle = time * 0.64 - 0.5
        let plane = orbit(angle)
        let ahead = orbit(angle+0.02)
        ZStack(alignment:.topLeading) {
            Canvas { ctx, _ in
                if !foreground {
                    for i in 0..<32 {
                        let n = Double(i)
                        let x = 18 + Double((i*61)%248) + sin(time*0.5+n)*5
                        let y = 17 + Double((i*97)%201) + cos(time*0.72+n)*7
                        let r = i%3 == 0 ? 1.6 : 0.9
                        let star = Path(ellipseIn:CGRect(x:x,y:y,width:r*2,height:r*2))
                        ctx.fill(star,with:.color(.white.opacity(0.49+0.33*sin(time*1.8+n))))
                    }
                    var trail = Path()
                    for i in 0...120 {
                        let point = orbit(Double(i)*Double.pi/60)
                        if i == 0 { trail.move(to:point) } else { trail.addLine(to:point) }
                    }
                    ctx.stroke(trail,with:.color(.white.opacity(0.38)),
                               style:StrokeStyle(lineWidth:1.3,lineCap:.round,dash:[2,6],dashPhase:-time*9))
                } else if burst < 1.5 {
                    let count = complete ? 48 : 15
                    for i in 0..<count {
                        let a = Double(i)*2.4
                        let t = min(1,burst/(0.7+Double(i%7)*0.13))
                        let radius = 49 + (1-pow(1-t,3))*Double(46 + i%6*9)
                        var spark = ctx
                        spark.translateBy(x:141 + cos(a)*radius, y:106 + sin(a)*radius*0.75 + 58*t*t)
                        spark.rotate(by:.radians(a+5*t))
                        spark.opacity = sin(t*Double.pi)
                        spark.fill(Path(roundedRect:CGRect(x:-1.5,y:-3,width:3,height:complete ? 9 : 5),cornerRadius:1.4),
                                   with:.color([Color.mint,.yellow,.cyan,.white][i%4]))
                    }
                }
            }
            if foreground == (sin(angle) >= 0) {
                Image(systemName:"paperplane.fill").font(.system(size:21)).foregroundStyle(.white)
                    .rotationEffect(.radians(atan2(ahead.y-plane.y,ahead.x-plane.x)+Double.pi/4))
                    .shadow(color:.black.opacity(0.26),radius:3,y:2)
                    .position(plane)
                    .offset(x:foreground ? 34*mouse.x*(sin(angle)-1) : 0,
                            y:foreground ? 19*mouse.y*(sin(angle)-1) : 0)
            }
        }.frame(width:282,height:242)
    }
}
