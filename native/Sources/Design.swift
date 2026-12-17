import AppKit
import SwiftUI

extension Color {
    private static func adaptive(light: NSColor, dark: NSColor) -> Color {
        Color(nsColor: NSColor(name: nil) { appearance in
            appearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? dark : light
        })
    }
    /// Accent text and small glyphs. Readable on cards in light and dark mode.
    static let tideText = adaptive(light: NSColor(red: 0.0, green: 0.40, blue: 0.42, alpha: 1),
                                   dark: NSColor(red: 0.40, green: 0.84, blue: 0.82, alpha: 1))
    /// Raised surfaces sit slightly above the window in both appearances.
    static let cardFill = adaptive(light: .white, dark: NSColor(white: 1, alpha: 0.055))
    static let hairline = adaptive(light: NSColor(white: 0, alpha: 0.08), dark: NSColor(white: 1, alpha: 0.09))
}

struct Card<Content: View>: View {
    private var title: String?
    private var icon: String?
    let content: Content
    init(@ViewBuilder _ content: () -> Content) { self.content = content() }
    init(_ title: String, icon: String? = nil, @ViewBuilder _ content: () -> Content) {
        self.title = title; self.icon = icon; self.content = content()
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            if let title {
                HStack(spacing: 8) {
                    if let icon { Image(systemName: icon).foregroundStyle(Color.tideText) }
                    Text(title).font(.headline)
                }
            }
            content
        }
        .padding(18).frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.cardFill, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).strokeBorder(Color.hairline))
    }
}

struct Hint: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text).font(.callout).foregroundStyle(.secondary).lineSpacing(2)
            .fixedSize(horizontal: false, vertical: true)
    }
}

struct Primary: View {
    let title: String
    let action: () -> Void
    init(_ title: String, action: @escaping () -> Void) { self.title = title; self.action = action }
    var body: some View { Button(title, action: action).buttonStyle(.borderedProminent).controlSize(.large) }
}

/// A small rounded glyph tile, like the icons in System Settings.
struct IconTile: View {
    let symbol: String
    var tint: Color = .tide
    var size: CGFloat = 26
    var body: some View {
        Image(systemName: symbol)
            .font(.system(size: size * 0.48, weight: .semibold))
            .foregroundStyle(.white)
            .frame(width: size, height: size)
            .background(LinearGradient(colors: [tint.opacity(0.78), tint], startPoint: .top, endPoint: .bottom),
                        in: RoundedRectangle(cornerRadius: size * 0.27, style: .continuous))
            .shadow(color: tint.opacity(0.22), radius: 1.5, y: 1)
            .accessibilityHidden(true)
    }
}

struct StatusPill: View {
    let text: String
    var tint: Color = .secondary
    var symbol: String?
    init(_ text: String, tint: Color = .secondary, symbol: String? = nil) {
        self.text = text; self.tint = tint; self.symbol = symbol
    }
    var body: some View {
        HStack(spacing: 4) {
            if let symbol { Image(systemName: symbol).imageScale(.small) }
            Text(text).lineLimit(1)
        }
        .font(.caption.weight(.semibold)).foregroundStyle(tint)
        .padding(.horizontal, 8).padding(.vertical, 3)
        .background(tint.opacity(0.13), in: Capsule())
    }
}

/// Stable initials and color for a sender or account, never derived from untrusted markup.
struct Avatar: View {
    let name: String
    var size: CGFloat = 32
    private static let palette: [Color] = [
        Color(red: 0.05, green: 0.55, blue: 0.56), Color(red: 0.33, green: 0.40, blue: 0.78),
        Color(red: 0.84, green: 0.45, blue: 0.20), Color(red: 0.72, green: 0.29, blue: 0.47),
        Color(red: 0.27, green: 0.58, blue: 0.33), Color(red: 0.53, green: 0.35, blue: 0.75),
        Color(red: 0.16, green: 0.47, blue: 0.75), Color(red: 0.55, green: 0.45, blue: 0.32),
    ]
    static func initials(_ value: String) -> String {
        var source = value.trimmingCharacters(in: .whitespaces)
        if source.hasPrefix("To: ") { source.removeFirst(4) }
        source = source.replacingOccurrences(of: "\"", with: "")
        if let at = source.firstIndex(of: "@"), !source.contains(" ") { source = String(source[..<at]) }
        let words = source.split(whereSeparator: { !$0.isLetter && !$0.isNumber }).filter { $0.first?.isLetter == true }
        let letters = words.prefix(2).compactMap { $0.first }.map { String($0).uppercased() }
        return letters.joined()
    }
    private var color: Color {
        var hash: UInt64 = 5381
        for byte in name.lowercased().utf8 { hash = (hash &* 33) &+ UInt64(byte) }
        return Self.palette[Int(hash % UInt64(Self.palette.count))]
    }
    var body: some View {
        let letters = Self.initials(name)
        ZStack {
            Circle().fill(color.gradient)
            if letters.isEmpty {
                Image(systemName: "envelope.fill").font(.system(size: size * 0.38)).foregroundStyle(.white)
            } else {
                Text(letters).font(.system(size: size * (letters.count > 1 ? 0.38 : 0.44), weight: .semibold, design: .rounded))
                    .foregroundStyle(.white)
            }
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

struct PageHeader: View {
    let symbol: String
    let title: String
    var subtitle = ""
    var tint: Color = .tide
    var body: some View {
        HStack(spacing: 14) {
            IconTile(symbol: symbol, tint: tint, size: 42)
            VStack(alignment: .leading, spacing: 3) {
                Text(title).font(.system(size: 24, weight: .bold, design: .rounded))
                if !subtitle.isEmpty {
                    Text(subtitle).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }
}

/// A setting with its explanation on the left and a switch on the right.
struct SwitchRow: View {
    let title: String
    var detail = ""
    @Binding var isOn: Bool
    var body: some View {
        HStack(alignment: .center, spacing: 16) {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                if !detail.isEmpty { Hint(detail) }
            }
            Spacer(minLength: 12)
            Toggle(title, isOn: $isOn).labelsHidden().toggleStyle(.switch)
        }
    }
}

struct Choice: Identifiable {
    let id: String
    let title: String
    let detail: String
    let symbol: String
}

/// Large selectable options for a choice that changes what Baton does.
struct ChoiceCards: View {
    let choices: [Choice]
    @Binding var selection: String
    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            ForEach(choices) { choice in
                ChoiceCard(choice: choice, selected: selection == choice.id) {
                    withAnimation(.snappy(duration: 0.22)) { selection = choice.id }
                }
            }
        }
    }
}

private struct ChoiceCard: View {
    let choice: Choice
    let selected: Bool
    let action: () -> Void
    @State private var hovering = false
    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 8) {
                HStack {
                    IconTile(symbol: choice.symbol, tint: selected ? .tide : .gray, size: 28)
                    Spacer()
                    Image(systemName: selected ? "checkmark.circle.fill" : "circle")
                        .font(.title3).foregroundStyle(selected ? Color.tideText : Color.secondary.opacity(0.5))
                }
                Text(choice.title).font(.headline).foregroundStyle(.primary)
                Text(choice.detail).font(.callout).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(14).frame(maxWidth: .infinity, minHeight: 128, alignment: .topLeading)
            .background(Color.cardFill, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
                .strokeBorder(selected ? Color.tideText : Color.hairline, lineWidth: selected ? 2 : 1))
            .shadow(color: .black.opacity(hovering ? 0.10 : 0), radius: 8, y: 4)
            .offset(y: hovering ? -1.5 : 0)
            .contentShape(RoundedRectangle(cornerRadius: 12))
        }
        .buttonStyle(.plain)
        .onHover { over in withAnimation(.easeOut(duration: 0.15)) { hovering = over } }
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

/// The letter illustration as a calm empty state. It moves while you look at it, then rests.
struct AmbientEmpty: View {
    @EnvironmentObject private var m: Model
    @Environment(\.accessibilityReduceMotion) private var systemReduced
    let icon: String
    let title: String
    let message: String
    @State private var pointer = SetupPointer()
    @State private var idle = false
    @State private var lastWake = Date.distantPast
    @State private var rest: Task<Void, Never>?
    private let size = CGSize(width: 300, height: 214)

    var body: some View {
        VStack(spacing: 20) {
            LetterScene(step: 0, pointer: pointer, reduced: systemReduced || m.motionPaused, icon: icon, frozen: idle)
                .frame(width: size.width, height: size.height)
                .background(LinearGradient(colors: [Color.sea, Color(red: 0.015, green: 0.11, blue: 0.14)],
                                           startPoint: .top, endPoint: .bottom),
                            in: RoundedRectangle(cornerRadius: 26, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 26, style: .continuous).strokeBorder(.white.opacity(0.08)))
                .shadow(color: .black.opacity(0.16), radius: 18, y: 10)
                .onContinuousHover { phase in pointer.track(phase, in: size); wake() }
                .accessibilityHidden(true)
            VStack(spacing: 6) {
                Text(title).font(.title3.weight(.semibold))
                Text(message).foregroundStyle(.secondary).multilineTextAlignment(.center)
                    .frame(maxWidth: 380).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(30)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .onAppear { wake() }
        .onDisappear { rest?.cancel() }
    }

    private func wake() {
        let now = Date()
        guard idle || now.timeIntervalSince(lastWake) > 0.5 else { return }
        lastWake = now
        idle = false
        rest?.cancel()
        rest = Task { @MainActor in
            try? await Task.sleep(for: .seconds(7))
            if !Task.isCancelled { idle = true }
        }
    }
}

enum MailDate {
    private static let time: DateFormatter = { let f = DateFormatter(); f.timeStyle = .short; return f }()
    private static let weekday: DateFormatter = { let f = DateFormatter(); f.setLocalizedDateFormatFromTemplate("EEEE"); return f }()
    private static let monthDay: DateFormatter = { let f = DateFormatter(); f.setLocalizedDateFormatFromTemplate("MMM d"); return f }()
    private static let full: DateFormatter = { let f = DateFormatter(); f.dateStyle = .short; return f }()
    private static let long: DateFormatter = {
        let f = DateFormatter(); f.dateStyle = .full; f.timeStyle = .short; return f
    }()

    /// Today shows the time, this week the weekday, this year the month and day.
    static func short(_ date: Date, now: Date = Date()) -> String {
        let calendar = Calendar.current
        if calendar.isDate(date, inSameDayAs: now) { return time.string(from: date) }
        if calendar.isDateInYesterday(date) { return "Yesterday" }
        if let days = calendar.dateComponents([.day], from: calendar.startOfDay(for: date),
                                              to: calendar.startOfDay(for: now)).day, (0..<7).contains(days) {
            return weekday.string(from: date)
        }
        if calendar.component(.year, from: date) == calendar.component(.year, from: now) {
            return monthDay.string(from: date)
        }
        return full.string(from: date)
    }
    static func detailed(_ date: Date) -> String { long.string(from: date) }
}
