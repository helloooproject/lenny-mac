// lenny-hands: the Mac side of Lenny's instant commands that need more than a shell line.
//   lenny-hands click "Export"   press the button or menu item with that name in the app in front (Accessibility)
//   lenny-hands contact "Sam" people in your Contacts by name, with their emails and phone numbers (asks once)
//   lenny-hands media play|next|previous   the Mac's media keys: whatever is playing (YouTube in a browser too)
//   lenny-hands keys cmd+z [App Name]    a keystroke into the app you're in (or that app, opened first)
//   lenny-hands window [App Name]        the id of that app's front window (for a one-window screenshot)
//   lenny-hands events                   what's left on your calendar today (asks once)
//   lenny-hands remind TITLE [SECONDS]   a reminder in Reminders, due that many seconds from now (asks once)
//   lenny-hands intent           one JSON line in ({"text": ...}), one out: Apple's on-device model picks an instant
//                                command for a loosely worded line, or "none". Stays running so the model stays warm.
// Built next to Lenny in Lenny.app by tools/build-app.sh. Prints JSON; never needs a key or the network.
import Cocoa
import ApplicationServices
import Contacts
import EventKit
#if canImport(FoundationModels)
import FoundationModels
#endif

func out(_ d: [String: Any]) {
    let data = (try? JSONSerialization.data(withJSONObject: d)) ?? Data("{}".utf8)
    FileHandle.standardOutput.write(data + Data("\n".utf8))
}

// MARK: click

func attr(_ e: AXUIElement, _ a: String) -> AnyObject? {
    var v: AnyObject?
    return AXUIElementCopyAttributeValue(e, a as CFString, &v) == .success ? v : nil
}
func kids(_ e: AXUIElement) -> [AXUIElement] { (attr(e, kAXChildrenAttribute) as? [AXUIElement]) ?? [] }
func norm(_ s: String) -> String {
    s.lowercased().replacingOccurrences(of: "…", with: "").replacingOccurrences(of: "...", with: "")
        .replacingOccurrences(of: "&", with: "and")
        .components(separatedBy: CharacterSet.alphanumerics.union(.whitespaces).inverted).joined()
        .split(separator: " ").joined(separator: " ")
}
func names(_ e: AXUIElement) -> [String] {
    [kAXTitleAttribute, kAXDescriptionAttribute, kAXHelpAttribute].compactMap { attr(e, $0) as? String }
        + ((attr(e, kAXRoleAttribute) as? String) == "AXStaticText" ? [(attr(e, kAXValueAttribute) as? String) ?? ""] : [])
}
// 3 = the same words, 2 = starts with them ("Export As…"). Words inside a longer name don't count ("Bold" is not "Arial Bold")
func score(_ e: AXUIElement, _ want: String) -> Int {
    var best = 0
    for n in names(e).map(norm) where !n.isEmpty && n.count <= 60 {
        if n == want { return 3 }
        if n.hasPrefix(want + " ") { best = 2 }
    }
    return best
}
func actions(_ e: AXUIElement) -> [String] {
    var a: CFArray?
    return AXUIElementCopyActionNames(e, &a) == .success ? ((a as? [String]) ?? []) : []
}

// the app you're in; if that's Lenny himself, the app whose window is next in line
func frontApp() -> NSRunningApplication? {
    if let t = ProcessInfo.processInfo.environment["LENNY_FRONT_PID"].flatMap({ Int32($0) }) { return NSRunningApplication(processIdentifier: t) }   // tests
    let me = ProcessInfo.processInfo.environment["LENNY_APP_PID"].flatMap { Int32($0) }
    if let f = NSWorkspace.shared.frontmostApplication, f.bundleIdentifier != "io.github.helloooproject.lenny", f.processIdentifier != me { return f }
    let list = (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]) ?? []
    for w in list where (w[kCGWindowLayer as String] as? Int) == 0 {
        guard let pid = w[kCGWindowOwnerPID as String] as? Int32, pid != me,
              let app = NSRunningApplication(processIdentifier: pid),
              app.bundleIdentifier != "io.github.helloooproject.lenny", app.activationPolicy == .regular else { continue }
        return app
    }
    return NSWorkspace.shared.frontmostApplication
}

func click(_ raw: String) {
    let want = norm(raw.replacingOccurrences(of: #"^(the|on) "#, with: "", options: .regularExpression))
    guard !want.isEmpty else { return out(["ok": false, "error": "no name"]) }
    guard AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary) else {
        return out(["ok": false, "error": "accessibility"])
    }
    guard let app = frontApp() else { return out(["ok": false, "error": "no app in front"]) }
    let ax = AXUIElementCreateApplication(app.processIdentifier)
    AXUIElementSetMessagingTimeout(ax, 1.0)
    // Electron and Chrome build their tree only when asked
    let woke = AXUIElementSetAttributeValue(ax, "AXManualAccessibility" as CFString, kCFBooleanTrue) == .success

    // each tree on its own budget, so a window with thousands of rows (a font list) can't starve the menus
    func walk(_ root: AXUIElement, menu: Bool, cap: Int, secs: Double) -> (AXUIElement, Int, Bool)? {
        var best: (AXUIElement, Int, Bool)?
        let start = Date()
        var queue: [(AXUIElement, Int)] = [(root, 0)], i = 0
        while i < queue.count, i < cap, Date().timeIntervalSince(start) < secs {
            let (e, depth) = queue[i]; i += 1
            let s = score(e, want)
            // a menu item says "disabled" until its menu has been opened once, so only a window control is skipped for it
            if s >= 2, menu || (attr(e, kAXEnabledAttribute) as? Bool) != false, s > (best?.1 ?? 0) {
                best = (e, s, menu)
                if s == 3 { return best }
            }
            if depth < 30 { queue += kids(e).map { ($0, depth + 1) } }
        }
        return best
    }
    func search() -> (AXUIElement, Int, Bool)? {
        let window = (attr(ax, kAXFocusedWindowAttribute) ?? attr(ax, kAXMainWindowAttribute)).map { $0 as! AXUIElement }
        let w = window.flatMap { walk($0, menu: false, cap: 5000, secs: 1.0) }
        if w?.1 == 3 { return w }
        let m = attr(ax, kAXMenuBarAttribute).flatMap { walk($0 as! AXUIElement, menu: true, cap: 4000, secs: 0.8) }
        // the window wins a tie (it's what you're looking at); the same words beat "starts with"
        return [w, m].compactMap { $0 }.max { $0.1 < $1.1 || ($0.1 == $1.1 && $0.2 && !$1.2) }
    }
    var hit = search()
    if hit == nil && woke { usleep(400_000); hit = search() }   // the tree was just switched on
    guard let (el, _, inMenu) = hit else { return out(["ok": false, "error": "nothing called \(raw) in \(app.localizedName ?? "the app")"]) }
    let label = names(el).first { !$0.isEmpty } ?? raw
    // press it; text with no press of its own: its parent's; otherwise a real click at its middle
    var target: AXUIElement? = el
    for _ in 0..<3 {
        guard let t = target else { break }
        if actions(t).contains(kAXPressAction as String) {
            let r = AXUIElementPerformAction(t, kAXPressAction as CFString)
            return out(["ok": r == .success, "name": label, "app": app.localizedName ?? "", "menu": inMenu, "error": r == .success ? "" : "press failed \(r.rawValue)"])
        }
        target = attr(t, kAXParentAttribute).map { $0 as! AXUIElement }
    }
    var p = CGPoint.zero, z = CGSize.zero
    if let pv = attr(el, kAXPositionAttribute), let sv = attr(el, kAXSizeAttribute) {
        AXValueGetValue(pv as! AXValue, .cgPoint, &p); AXValueGetValue(sv as! AXValue, .cgSize, &z)
    }
    guard z.width > 0 else { return out(["ok": false, "error": "can't press \(label)"]) }
    let at = CGPoint(x: p.x + z.width / 2, y: p.y + z.height / 2), back = CGEvent(source: nil)?.location ?? at
    app.activate()
    usleep(80_000)
    for type in [CGEventType.leftMouseDown, .leftMouseUp] {
        CGEvent(mouseEventSource: nil, mouseType: type, mouseCursorPosition: at, mouseButton: .left)?.post(tap: .cghidEventTap)
    }
    CGWarpMouseCursorPosition(back)
    out(["ok": true, "name": label, "app": app.localizedName ?? "", "menu": false])
}

// MARK: media keys

func media(_ which: String) {
    let key: Int = ["play": 16, "next": 17, "previous": 18][which] ?? -1   // NX_KEYTYPE_PLAY / NEXT / PREVIOUS
    guard key >= 0 else { return out(["ok": false, "error": "no such key"]) }
    guard AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary) else {
        return out(["ok": false, "error": "accessibility"])
    }
    for down in [true, false] {
        let ev = NSEvent.otherEvent(with: .systemDefined, location: .zero, modifierFlags: NSEvent.ModifierFlags(rawValue: down ? 0xa00 : 0xb00),
                                    timestamp: 0, windowNumber: 0, context: nil, subtype: 8,
                                    data1: (key << 16) | ((down ? 0xa : 0xb) << 8), data2: -1)
        ev?.cgEvent?.post(tap: .cghidEventTap)
    }
    out(["ok": true])
}

// MARK: keys and windows

let KEYCODES: [String: CGKeyCode] = [
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "z": 6, "x": 7, "c": 8, "v": 9, "w": 13, "r": 15, "t": 17, "n": 45, "m": 46,
    "l": 37, "[": 33, "]": 30, "=": 24, "-": 27, "return": 36, "escape": 53, "space": 49, "f11": 103,
    "up": 126, "down": 125, "left": 123, "right": 124, "pageup": 116, "pagedown": 121, "home": 115, "end": 119,
]

// the running app called that ("Photoshop" finds "Adobe Photoshop 2026"); waits up to `wait` seconds for it to start
func runningApp(_ name: String, wait: Double = 0) -> NSRunningApplication? {
    let want = norm(name), until = Date().addingTimeInterval(wait)
    repeat {
        let apps = NSWorkspace.shared.runningApplications.filter { $0.activationPolicy == .regular }
        if let a = apps.first(where: { norm($0.localizedName ?? "") == want })
            ?? apps.first(where: { (" " + norm($0.localizedName ?? "") + " ").contains(" " + want + " ") }) { return a }
        usleep(250_000)
    } while Date() < until
    return nil
}

func keys(_ combo: String, _ appName: String) {
    guard AXIsProcessTrustedWithOptions([kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary) else {
        return out(["ok": false, "error": "accessibility"])
    }
    let parts = combo.lowercased().split(separator: "+").map(String.init)
    guard let key = parts.last, let code = KEYCODES[key] else { return out(["ok": false, "error": "no such key \(combo)"]) }
    var flags: CGEventFlags = []
    for m in parts.dropLast() {
        switch m {
        case "cmd": flags.insert(.maskCommand)
        case "shift": flags.insert(.maskShift)
        case "ctrl": flags.insert(.maskControl)
        case "opt", "alt": flags.insert(.maskAlternate)
        case "fn": flags.insert(.maskSecondaryFn)
        default: return out(["ok": false, "error": "no such modifier \(m)"])
        }
    }
    guard let app = appName.isEmpty ? frontApp() : runningApp(appName, wait: 20) else { return out(["ok": false, "error": "\(appName) isn't open"]) }
    // it has to be the app in front, or the keys land in Lenny (or wherever you clicked last)
    if NSWorkspace.shared.frontmostApplication?.processIdentifier != app.processIdentifier {
        app.activate()
        for _ in 0..<40 where NSWorkspace.shared.frontmostApplication?.processIdentifier != app.processIdentifier { usleep(50_000) }
        usleep(appName.isEmpty ? 80_000 : 600_000)   // a just-opened app needs a moment for its window
    }
    for down in [true, false] {
        let e = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: down)
        e?.flags = flags
        e?.post(tap: .cghidEventTap)
    }
    out(["ok": true, "app": app.localizedName ?? ""])
}

func window(_ appName: String) {
    guard let app = appName.isEmpty ? frontApp() : runningApp(appName) else { return out(["ok": false, "error": "\(appName) isn't open"]) }
    let list = (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]) ?? []
    guard let w = list.first(where: { ($0[kCGWindowOwnerPID as String] as? Int32) == app.processIdentifier && ($0[kCGWindowLayer as String] as? Int) == 0 }),
          let id = w[kCGWindowNumber as String] as? Int else { return out(["ok": false, "error": "no window"]) }
    out(["ok": true, "id": id, "app": app.localizedName ?? ""])
}

// MARK: calendar and reminders (EventKit)

let store = EKEventStore()

func access(_ type: EKEntityType) -> Bool {
    let st = EKEventStore.authorizationStatus(for: type)
    if #available(macOS 14.0, *) {
        if st == .fullAccess || (type == .reminder && st == .writeOnly) { return true }
    } else if st == .authorized { return true }
    guard st == .notDetermined else { return false }
    let sem = DispatchSemaphore(value: 0)
    var ok = false
    if #available(macOS 14.0, *) {
        let done: (Bool, Error?) -> Void = { g, _ in ok = g; sem.signal() }
        if type == .event { store.requestFullAccessToEvents(completion: done) } else { store.requestFullAccessToReminders(completion: done) }
    } else {
        store.requestAccess(to: type) { g, _ in ok = g; sem.signal() }
    }
    _ = sem.wait(timeout: .now() + 120)
    return ok
}

func events() {
    guard access(.event) else { return out(["ok": false, "error": "calendar"]) }
    let now = Date(), end = Calendar.current.startOfDay(for: now).addingTimeInterval(86400)
    let list = store.events(matching: store.predicateForEvents(withStart: now, end: end, calendars: nil))
        .filter { !$0.isAllDay && $0.endDate > now }
        .sorted { $0.startDate < $1.startDate }
        .prefix(4)
        .map { ["title": $0.title ?? "", "start": $0.startDate.timeIntervalSince1970, "now": $0.startDate <= now] as [String: Any] }
    out(["ok": true, "events": Array(list)])
}

func remind(_ title: String, _ secs: Double?) {
    guard !title.isEmpty else { return out(["ok": false, "error": "no title"]) }
    guard access(.reminder) else { return out(["ok": false, "error": "reminders"]) }
    let r = EKReminder(eventStore: store)
    r.title = title
    r.calendar = store.defaultCalendarForNewReminders()
    if let secs, secs > 0 {
        let at = Date().addingTimeInterval(secs)
        r.dueDateComponents = Calendar.current.dateComponents([.year, .month, .day, .hour, .minute], from: at)
        r.addAlarm(EKAlarm(absoluteDate: at))
    }
    do { try store.save(r, commit: true); out(["ok": true]) } catch { out(["ok": false, "error": error.localizedDescription]) }
}

// MARK: contact

func contact(_ q: String) {
    let store = CNContactStore()
    var ok = [CNAuthorizationStatus.authorized].contains(CNContactStore.authorizationStatus(for: .contacts))
        || CNContactStore.authorizationStatus(for: .contacts).rawValue == 4   // "limited" (newer macOS)
    if !ok {
        let done = DispatchSemaphore(value: 0)
        store.requestAccess(for: .contacts) { g, _ in ok = g; done.signal() }
        done.wait()
    }
    guard ok else { return out(["ok": false, "error": "contacts"]) }
    let keys = [CNContactGivenNameKey, CNContactFamilyNameKey, CNContactNicknameKey, CNContactOrganizationNameKey,
                CNContactEmailAddressesKey, CNContactPhoneNumbersKey] as [CNKeyDescriptor]
    var found = (try? store.unifiedContacts(matching: CNContact.predicateForContacts(matchingName: q), keysToFetch: keys)) ?? []
    // speech spells names its own way ("Shawn" for Sean, "Katie" for Kati): the closest-sounding names join the
    // exact ones, and if that's more than one person Lenny asks which
    do {
        let want = q.split(separator: " ").map { sound(String($0)) }
        let nameKeys = [CNContactGivenNameKey, CNContactFamilyNameKey, CNContactNicknameKey] as [CNKeyDescriptor]
        var close: [(String, Int)] = []
        if want.allSatisfy({ $0.count >= 2 }) {
            try? store.enumerateContacts(with: CNContactFetchRequest(keysToFetch: nameKeys)) { c, _ in
                let words = [c.givenName, c.familyName, c.nickname].flatMap { $0.split(separator: " ") }.map { sound(String($0)) }
                // every word said must sound like one of theirs (one letter off at most)
                let d = want.map { w in words.map { lev(w, $0) }.min() ?? 99 }
                if let worst = d.max(), worst <= 1 { close.append((c.identifier, d.reduce(0, +))) }
            }
        }
        let have = Set(found.map { $0.identifier })
        let ids = close.sorted { $0.1 < $1.1 }.map { $0.0 }.filter { !have.contains($0) }.prefix(12)
        if !ids.isEmpty {
            found += (try? store.unifiedContacts(matching: CNContact.predicateForContacts(withIdentifiers: Array(ids)), keysToFetch: keys)) ?? []
        }
    }
    // the same person saved more than once (iCloud + Google…): one entry with all their addresses
    var people: [String: (emails: [String], phones: [String])] = [:], order: [String] = []
    for c in found {
        let n0 = "\(c.givenName) \(c.familyName)".trimmingCharacters(in: .whitespaces)
        let n = n0.isEmpty ? (c.nickname.isEmpty ? c.organizationName : c.nickname) : n0
        if people[n] == nil { order.append(n); people[n] = ([], []) }
        for e in c.emailAddresses.map({ $0.value as String }) where !people[n]!.emails.contains(e) { people[n]!.emails.append(e) }
        for ph in c.phoneNumbers.map({ $0.value.stringValue }) where !people[n]!.phones.contains(ph) { people[n]!.phones.append(ph) }
    }
    out(["ok": true, "people": order.prefix(8).map { ["name": $0, "emails": people[$0]!.emails, "phones": people[$0]!.phones] }])
}

// a name as it sounds: lowercase letters, and the spellings speech swaps for each other
func sound(_ w: String) -> String {
    var s = w.lowercased().filter { $0.isLetter }
    for (a, b) in [("ph", "f"), ("ck", "k"), ("ie", "y"), ("ey", "y"), ("ee", "y"), ("i", "y"), ("c", "k"), ("z", "s")] { s = s.replacingOccurrences(of: a, with: b) }
    var out = ""
    for ch in s where out.last != ch { out.append(ch) }   // "Jessy" ~ "Jesy"
    return out
}
func lev(_ a: String, _ b: String) -> Int {
    let a = Array(a), b = Array(b)
    if a.isEmpty || b.isEmpty { return max(a.count, b.count) }
    var row = Array(0...b.count)
    for i in 1...a.count {
        var prev = row[0]; row[0] = i
        for j in 1...b.count {
            let cur = row[j]
            row[j] = min(row[j] + 1, row[j - 1] + 1, prev + (a[i - 1] == b[j - 1] ? 0 : 1))
            prev = cur
        }
    }
    return row[b.count]
}

// MARK: intent

#if canImport(FoundationModels)
@available(macOS 26.0, *)
@Generable
struct Pick {
    @Guide(description: "What the line is. command = a direct order to do one simple Mac thing right now. question = asks about anything. chat = remarks, opinions, feelings. task = needs writing, searching, reading, files, messages, or more than one step.", .anyOf(["question", "chat", "task", "command"]))
    var kind: String
    @Guide(description: "The one action, or none", .anyOf([
        "open_app", "quit_app", "open_site", "music_play", "music_pause", "music_next", "music_previous",
        "volume_up", "volume_down", "volume_set", "sound_mute", "sound_unmute", "brighter", "dimmer",
        "dark_mode", "light_mode", "lock_screen", "sleep_mac", "screenshot", "copy_tab_link",
        "tell_time", "tell_date", "timer", "reminder", "none"]))
    var action: String
    @Guide(description: "App or site name, or the reminder text. Empty if none.")
    var target: String
    @Guide(description: "Volume percent, or timer or reminder length in minutes. 0 if none.")
    var number: Int
}

@available(macOS 26.0, *)
func intentLoop() async {
    let model = SystemLanguageModel.default
    guard case .available = model.availability else { return out(["ready": false, "error": "\(model.availability)"]) }
    let instructions = """
    You route one short spoken command for a Mac assistant to exactly one action.
    Choose an action only when the line is a direct command to do exactly that one thing right now.
    Choose none for: questions about anything, chat, opinions, anything with two or more tasks, \
    anything that needs thinking, writing, searching, or files, and anything you are unsure about.
    The assistant's name (Lenny, Leela) may come first; ignore it.
    """
    func route(_ line: String) async -> Pick? {
        let s = LanguageModelSession(model: model, instructions: instructions)
        return try? await s.respond(to: line, generating: Pick.self, options: GenerationOptions(sampling: .greedy)).content
    }
    _ = await route("Lenny, volume up")   // load the model now, not on the first real line
    out(["ready": true])
    while let line = readLine() {
        let text = ((try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any])?["text"] as? String ?? ""
        let t = Date()
        let p = await route(text)
        out(["kind": p?.kind ?? "", "action": p?.action ?? "none", "target": p?.target ?? "", "number": p?.number ?? 0,
             "ms": Int(Date().timeIntervalSince(t) * 1000)])
    }
}
#endif

// It lives inside Lenny.app, so macOS would list it as a second "Lenny" (Dock, Force Quit) while it runs. It never has a window.
NSApplication.shared.setActivationPolicy(.prohibited)
let args = CommandLine.arguments
switch args.count > 1 ? args[1] : "" {
case "click": click(args.dropFirst(2).joined(separator: " "))
case "contact": contact(args.dropFirst(2).joined(separator: " "))
case "media": media(args.count > 2 ? args[2] : "")
case "keys": keys(args.count > 2 ? args[2] : "", args.dropFirst(3).joined(separator: " "))
case "window": window(args.dropFirst(2).joined(separator: " "))
case "events": events()
case "remind": remind(args.count > 2 ? args[2] : "", args.count > 3 ? Double(args[3]) : nil)
case "intent":
    #if canImport(FoundationModels)
    if #available(macOS 26.0, *) {
        let done = DispatchSemaphore(value: 0)
        Task { await intentLoop(); done.signal() }
        done.wait()
    } else { out(["ready": false, "error": "needs macOS 26"]) }
    #else
    out(["ready": false, "error": "built without Apple's model"])
    #endif
default:
    print("usage: lenny-hands click NAME | contact NAME | intent")
    exit(2)
}
