// Lenny.app: Lenny in his own window. Starts the server if it isn't already running, shows the page,
// and stops the server on quit if it started it. View > Keep on Top (⌘T) floats him above your other apps.
// Built by tools/build-app.sh, which writes the Lenny folder and port into the app's Info.plist.
import Cocoa
import WebKit

let info = Bundle.main.infoDictionary ?? [:]
let root = info["LennyRoot"] as? String ?? FileManager.default.currentDirectoryPath
let port = info["LennyPort"] as? String ?? "8181"
let url = URL(string: "http://localhost:\(port)/")!
var signalSources: [DispatchSourceSignal] = []

// Lenny's own page, and nothing else, gets the window, the microphone and the app bridge.
func isLenny(host: String?, port p: Int?) -> Bool {
    (host == "localhost" || host == "127.0.0.1") && p == Int(port)
}

final class App: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, NSWindowDelegate, WKScriptMessageHandler {
    var window: NSWindow!
    // the page tells us where its own buttons sit in the drag strip (and when its menu is open), so those clicks reach it
    var noDrag: [NSRect] = []
    var menuOpen = false
    var typing = false   // the page's type box (or another field) has focus: M is a letter then, not mute
    var downAt: NSPoint?
    var winAt = NSPoint.zero
    var dragging = false
    var web: WKWebView!
    var server: Process?
    var tries = 0

    func applicationDidFinishLaunching(_ n: Notification) {
        buildMenu()
        // the Mac sleeps or locks -> Lenny sleeps too (mic off, quiet); it wakes / unlocks -> his ears come back
        let ws = NSWorkspace.shared.notificationCenter, dn = DistributedNotificationCenter.default()
        for n in [NSWorkspace.willSleepNotification, NSWorkspace.screensDidSleepNotification] {
            ws.addObserver(forName: n, object: nil, queue: .main) { [weak self] _ in self?.macSleep(true) }
        }
        for n in [NSWorkspace.didWakeNotification, NSWorkspace.screensDidWakeNotification] {
            ws.addObserver(forName: n, object: nil, queue: .main) { [weak self] _ in self?.macSleep(false) }
        }
        dn.addObserver(forName: NSNotification.Name("com.apple.screenIsLocked"), object: nil, queue: .main) { [weak self] _ in self?.macSleep(true) }
        dn.addObserver(forName: NSNotification.Name("com.apple.screenIsUnlocked"), object: nil, queue: .main) { [weak self] _ in self?.macSleep(false) }
        let cfg = WKWebViewConfiguration()
        cfg.userContentController.add(self, name: "lenny")
        // tells the page the app opens New / Edit / Tune / Mission in a second window (in a browser the page shows them itself)
        cfg.userContentController.addUserScript(WKUserScript(source: "window.__panels = true", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        cfg.mediaTypesRequiringUserActionForPlayback = []          // his voice starts without a second click
        web = WKWebView(frame: .zero, configuration: cfg)
        web.uiDelegate = self
        web.navigationDelegate = self
        web.setValue(false, forKey: "drawsBackground")               // no white flash before the page paints

        window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 384, height: 242),   // small: a little window that keeps you company
                          styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
                          backing: .buffered, defer: false)
        window.titlebarAppearsTransparent = true
        window.titleVisibility = .hidden
        window.backgroundColor = NSColor(red: 0.024, green: 0.035, blue: 0.031, alpha: 1)
        window.contentView = web
        window.minSize = NSSize(width: 240, height: 135)
        // move the window by its top 36px: caught before the page sees the click (the page swallows drags otherwise)
        // Moving him: press anywhere and move a few pixels, and the window follows (no title bar to aim for).
        // A press that doesn't move is an ordinary click for the page. As the badge, a click (no move) brings him back.
        // Not while his menu is open (its sliders need the drag) or on the page's own top-right buttons.
        NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .leftMouseDragged, .leftMouseUp]) { [weak self] e in
            guard let me = self, e.window === me.window, let h = me.window.contentView?.bounds.height else { return e }
            switch e.type {
            case .leftMouseDown:
                let pt = NSPoint(x: e.locationInWindow.x, y: h - e.locationInWindow.y)    // page coordinates
                let w = me.window.contentView?.bounds.width ?? 0, l = e.locationInWindow
                let edge = l.x < 10 || l.x > w - 10 || l.y < 10 || l.y > h - 4   // window edges stay for resizing
                if !me.mini && edge { me.downAt = nil; return e }
                // the badge's mute button (bottom right, 30px) is the page's: let that click through untouched
                me.badgeBtn = me.mini && pt.x > w - 46 && pt.y > h - 46
                // mute right here and swallow the click: passed to the page, the badge (never the key window) made macOS play its error beep
                if me.badgeBtn { me.downAt = nil; me.web.evaluateJavaScript("window.__mute && window.__mute()", completionHandler: nil); return nil }
                let free = me.mini || !(me.menuOpen || me.noDrag.contains(where: { $0.contains(pt) }))
                me.downAt = free ? NSEvent.mouseLocation : nil
                me.winAt = me.window.frame.origin; me.dragging = false
                if !me.mini && free && e.clickCount == 2 && e.locationInWindow.y > h - 36 { me.window.zoom(nil); return nil }
                return me.mini ? nil : e
            case .leftMouseDragged:
                guard let d = me.downAt else { return e }
                let now = NSEvent.mouseLocation, dx = now.x - d.x, dy = now.y - d.y
                if !me.dragging && hypot(dx, dy) > 4 { me.dragging = true }
                if me.dragging { me.window.setFrameOrigin(NSPoint(x: me.winAt.x + dx, y: me.winAt.y + dy)); return nil }
                return me.mini ? nil : e
            default:   // up
                defer { me.downAt = nil; me.dragging = false; me.badgeBtn = false }
                if me.mini && me.badgeBtn { return nil }
                if me.mini {
                    if !me.dragging, me.downAt != nil {
                        me.fullFrame.origin = NSPoint(x: me.window.frame.maxX - me.fullFrame.width, y: me.window.frame.maxY - me.fullFrame.height)
                        me.setMini(false)
                    }
                    return nil
                }
                if me.dragging {                                          // a move, not a click: the page never sees this release
                    me.web.evaluateJavaScript("window.__dragged = Date.now()", completionHandler: nil)
                    return nil
                }
                return e
            }
        }
        // Esc goes to the page (close the form / menu) and is swallowed, so macOS never beeps at it
        NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] e in
            guard let me = self else { return e }
            // M mutes whenever his window is in front, no click into it first (the page may not have keyboard focus)
            if e.keyCode == 46, e.window === me.window, !me.typing, e.modifierFlags.intersection([.command, .control, .option]).isEmpty {
                me.web.evaluateJavaScript("window.__mute && window.__mute()", completionHandler: nil); return nil
            }
            guard e.keyCode == 53 else { return e }
            if e.window === me.window { me.web.evaluateJavaScript("window.__esc && window.__esc()", completionHandler: nil); return nil }
            if let s = me.side, e.window === s { me.closePanel(); return nil }
            return e
        }
        window.setFrameAutosaveName("Lenny.small")
        window.delegate = self
        window.collectionBehavior = [.fullScreenPrimary]
        // on top unless you turned it off (⌘T, View › Keep on Top, or Tune › Keep on top)
        let d = UserDefaults.standard
        setOnTop(d.object(forKey: "onTop") == nil || d.bool(forKey: "onTop"))
        // first launch: 384x242 in the bottom-right corner of the screen. After that, wherever you left him (saved on every move)
        if UserDefaults.standard.string(forKey: "NSWindow Frame Lenny.small") == nil, let vis = NSScreen.main?.visibleFrame {
            window.setFrame(NSRect(x: vis.maxX - 384 - 23, y: vis.minY + 20, width: 384, height: 242), display: true)
        }
        if window.frame.width <= 240 || window.frame.height <= 135 {     // a badge-sized frame was saved: back to the normal size
            window.setFrame(NSRect(x: window.frame.maxX - 384, y: window.frame.maxY - 242, width: 384, height: 242), display: true)
        }
        // the red/yellow/green buttons show only while the mouse is over him (like Menu)
        // (polled: a tracking area on the web view never fired, and CSS :hover sticks after the mouse leaves)
        lights(false, animate: false)
        Timer.scheduledTimer(withTimeInterval: 0.1, repeats: true) { [weak self] _ in
            guard let me = self, me.window.isVisible else { return }
            let at = NSEvent.mouseLocation, over = me.window.frame.contains(at)
            if over != me.hovering { me.hovering = over; me.lights(over) }
            else if me.window.standardWindowButton(.closeButton)?.isHidden == false { me.lights(over) }   // AppKit put them back: hide again
            if over, at != me.lastMouse { me.web.evaluateJavaScript("window.__moved && window.__moved()", completionHandler: nil) }   // wakes his controls
            me.lastMouse = at
        }
        // He starts veiled (on screen but invisible), so a first launch never shows him and then swaps him for the
        // first hello. The page says right away whether the hello is coming ({veil}); a normal launch unveils at once.
        veil(true)
        unveilLater(10)   // never invisible for good: the page didn't answer (server error page, old page)
        window.orderFront(nil)
        NSApp.activate(ignoringOtherApps: true)

        startServerIfNeeded { self.web.load(URLRequest(url: url)) }
    }

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        let o = m.frameInfo.securityOrigin
        guard m.frameInfo.isMainFrame, o.protocol == "http", isLenny(host: o.host, port: o.port),
              let d = m.body as? [String: Any] else { return }
        // the second window: {panel: name | null} opens / closes it, {toMain: {...}} goes on to the main page
        if let top = d["onTop"] as? Bool { setOnTop(top); return }   // Tune › Keep on top
        if let h = d["fit"] as? Double { panelBase.height = min(max(h.rounded(), 260), 820); placePanel(); return }   // a panel sized to its content (Tune)
        if d.keys.contains("panel") {
            if let name = d["panel"] as? String { openPanel(name) } else { closePanel() }
            return
        }
        if let msg = d["toPanel"], let data = try? JSONSerialization.data(withJSONObject: msg), let js = String(data: data, encoding: .utf8) {
            sideWeb?.evaluateJavaScript("window.__fromMain && window.__fromMain(\(js))", completionHandler: nil)   // main -> the second window (his voice started / stopped)
            return
        }
        if let msg = d["toMain"], let data = try? JSONSerialization.data(withJSONObject: msg), let js = String(data: data, encoding: .utf8) {
            web.evaluateJavaScript("window.__fromPanel && window.__fromPanel(\(js))", completionHandler: nil)
            return
        }
        if m.webView !== web { return }
        if let v = d["veil"] as? Bool {   // the page: true = the first hello is coming (stay hidden), false = show him now
            if !v { if veiled && !helloOpen { veil(false) } } else if veiled && !helloOpen { unveilLater(30) }
            return
        }
        if let t = d["typing"] as? Bool { typing = t; return }
        if let mini = d["mini"] as? Bool { return setMini(mini) }
        menuOpen = d["menu"] as? Bool ?? false
        noDrag = (d["rects"] as? [[Double]] ?? []).compactMap { $0.count == 4 ? NSRect(x: $0[0], y: $0[1], width: $0[2], height: $0[3]) : nil }
    }

    // --- the second window: New / Edit / Tune / Mission, snapped 8px beside his window (right if there's room, else left).
    // A child window, so it moves with him; Done / Cancel / Esc close it.
    var side: NSWindow?
    var sideWeb: WKWebView?
    func openPanel(_ name: String) {
        if mini { return }
        let size = NSSize(width: 560, height: 640)   // every card the same roomy window (Cody 12-13); Settings then fits its rows
        panelBase = size
        if side == nil {
            let cfg = WKWebViewConfiguration()
            cfg.userContentController.add(self, name: "lenny")
            cfg.mediaTypesRequiringUserActionForPlayback = []   // the first hello speaks from this window
            let w = WKWebView(frame: .zero, configuration: cfg)
            w.setValue(false, forKey: "drawsBackground")
            w.uiDelegate = self
            w.navigationDelegate = self
            let s = NSWindow(contentRect: NSRect(origin: .zero, size: size),
                             styleMask: [.titled, .fullSizeContentView], backing: .buffered, defer: false)
            s.titlebarAppearsTransparent = true
            s.titleVisibility = .hidden
            for b in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] { s.standardWindowButton(b)?.isHidden = true }
            s.isMovable = false
            s.isReleasedWhenClosed = false
            s.backgroundColor = NSColor(red: 0.051, green: 0.051, blue: 0.047, alpha: 1)   // #0d0d0c
            s.contentView = w
            side = s; sideWeb = w
        }
        guard let s = side, let w = sideWeb else { return }
        placePanel()
        w.load(URLRequest(url: URL(string: "http://localhost:\(port)/?panel=\(name)&top=\(window.level == .floating ? 1 : 0)")!))
        // not a child window: it stays put mid-screen when you drag him around (Cody 12-13). Same level as his window, in front.
        s.backgroundColor = .white   // every card is white now
        s.level = window.level
        if name.hasPrefix("allow") || name.hasPrefix("copy") {   // Allow? and To copy: in front of every app and focused, wherever you are (Cody 12-14)
            s.level = .floating
            NSApp.activate(ignoringOtherApps: true)
        }
        s.makeKeyAndOrderFront(nil)
        helloOpen = name.hasPrefix("hello")
        if helloOpen { veil(true) }   // the first hello has his face in it: one Lenny on screen, not two (Cody 12-13)
    }
    var helloOpen = false
    // Veiled: invisible and click-through, but still ordered in, with WebKit's occlusion check off, so his page runs at
    // full speed. A hidden window (orderOut, or occluded) gets throttled: its audio ran at ~57% of real time, so his
    // ears (mic + voice detector) dropped audio for the whole first hello and missed the first thing said after it.
    var veiled = false
    var unveilAt = 0
    func veil(_ on: Bool) {
        veiled = on
        window.alphaValue = on ? 0 : 1
        window.ignoresMouseEvents = on
        let sel = NSSelectorFromString("_setWindowOcclusionDetectionEnabled:")   // private WebKit switch; skipped if it's gone
        if web.responds(to: sel) {
            typealias F = @convention(c) (AnyObject, Selector, Bool) -> Void
            unsafeBitCast(web.method(for: sel), to: F.self)(web, sel, !on)
        }
        if !on { unveilAt += 1; window.makeKeyAndOrderFront(nil) }
    }
    func unveilLater(_ secs: Double) {   // safety net: whatever goes wrong, he shows up in the end
        unveilAt += 1
        let my = unveilAt
        DispatchQueue.main.asyncAfter(deadline: .now() + secs) { [weak self] in
            guard let me = self, me.unveilAt == my, me.veiled, !me.helloOpen else { return }
            me.veil(false)
        }
    }
    var panelBase = NSSize(width: 300, height: 400)   // the least a panel needs to show without scrolling
    // The panel opens in the middle of the screen his window is on, at the size it needs
    func lights(_ on: Bool, animate: Bool = true) {
        let bs = [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton].compactMap { window.standardWindowButton($0) }
        web?.evaluateJavaScript("document.documentElement.classList.toggle('hover', \(on))", completionHandler: nil)   // the page's hover-only bits follow the same mouse
        bs.forEach { $0.isHidden = true }   // no red/yellow/green at all (Cody 12-11): ⌘Q / ⌘W / the menu bar close him
    }
    var hovering = false
    var lastMouse = NSPoint.zero

    func placePanel() {
        guard let s = side else { return }
        let vis = (window.screen ?? NSScreen.main)?.visibleFrame ?? window.frame
        let w = panelBase.width, h = panelBase.height
        s.setFrame(NSRect(x: (vis.midX - w / 2).rounded(), y: (vis.midY - h / 2).rounded(), width: w, height: h), display: true)
    }
    func closePanel() {
        guard let s = side else { return }
        window.removeChildWindow(s)
        s.orderOut(nil)
        if helloOpen { helloOpen = false; veil(false) }
        sideWeb?.loadHTMLString("", baseURL: nil)
        web.evaluateJavaScript("window.__fromPanel && window.__fromPanel({closed: true})", completionHandler: nil)
        window.makeKeyAndOrderFront(nil)
    }
    func windowDidResize(_ n: Notification) { if (n.object as? NSWindow) === window, side?.isVisible == true { placePanel() } }
    func windowWillClose(_ n: Notification) { if (n.object as? NSWindow) === window, let s = side { window.removeChildWindow(s); s.close() } }

    // --- hide: the window shrinks to a small round badge (he keeps listening). Click the badge to bring him back.
    var mini = false
    var badgeBtn = false   // this press is on the badge's mute button
    var fullFrame = NSRect.zero
    func setMini(_ on: Bool) {
        guard on != mini else { return }
        if on { closePanel() }
        mini = on
        for b in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] { window.standardWindowButton(b)?.isHidden = true }   // hidden either way (no window buttons)
        window.setFrameAutosaveName(on ? "" : "Lenny.small")    // the badge size is never saved as his window size
        // the badge has no window frame at all (a titled window always draws a thin border line)
        window.styleMask = on ? [.borderless, .fullSizeContentView]
                              : [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
        if !on { window.titlebarAppearsTransparent = true; window.titleVisibility = .hidden }
        window.isOpaque = !on
        window.backgroundColor = on ? .clear : NSColor(red: 0.024, green: 0.035, blue: 0.031, alpha: 1)
        window.hasShadow = !on
        // round the badge at the view itself, so nothing square (page background, web view) can show at the corners
        web.wantsLayer = true
        web.layer?.cornerRadius = on ? 28 : 0
        web.layer?.masksToBounds = on
        if on {
            fullFrame = window.frame
            window.minSize = NSSize(width: 48, height: 48)
            let s: CGFloat = 168
            window.setFrame(NSRect(x: fullFrame.maxX - s, y: fullFrame.maxY - s, width: s, height: s), display: true, animate: true)
        } else {
            // back to full size, kept on screen (the badge may have been dragged to an edge)
            var f = fullFrame
            if let vis = (window.screen ?? NSScreen.main)?.visibleFrame {
                f.size.width = min(f.width, vis.width); f.size.height = min(f.height, vis.height)
                f.origin.x = min(max(f.minX, vis.minX), vis.maxX - f.width)
                f.origin.y = min(max(f.minY, vis.minY), vis.maxY - f.height)
            }
            fullFrame = f
            window.setFrame(f, display: true, animate: true)
            window.minSize = NSSize(width: 240, height: 135)
        }
        web.evaluateJavaScript("window.__mini && window.__mini(\(on))", completionHandler: nil)
    }

    // Low Power Mode: WebKit won't start a video until you click, so her face sat frozen. Once the page loads,
    // give it one click of our own (the page knows it's ours via window.__synth and ignores it otherwise).
    func webView(_ w: WKWebView, didFinish nav: WKNavigation!) {
        guard w === web else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.3) { [weak self] in
            guard let me = self, let win = me.web.window else { return }
            me.web.evaluateJavaScript("window.__synth = Date.now()") { _, _ in
                let at = me.web.convert(NSPoint(x: me.web.bounds.midX, y: me.web.bounds.midY), to: nil)
                for t in [NSEvent.EventType.leftMouseDown, .leftMouseUp] {
                    guard let e = NSEvent.mouseEvent(with: t, location: at, modifierFlags: [], timestamp: ProcessInfo.processInfo.systemUptime,
                                                     windowNumber: win.windowNumber, context: nil, eventNumber: 0, clickCount: 1,
                                                     pressure: t == .leftMouseDown ? 1 : 0) else { continue }
                    if t == .leftMouseDown { me.web.mouseDown(with: e) } else { me.web.mouseUp(with: e) }
                }
            }
        }
    }

    // --- the server: reuse a running one, otherwise start ours
    func startServerIfNeeded(_ then: @escaping () -> Void) {
        ping { up in
            if up { return then() }
            let p = Process()
            p.executableURL = URL(fileURLWithPath: "/usr/bin/env")
            p.arguments = ["python3", "server.py"]
            p.currentDirectoryURL = URL(fileURLWithPath: root)
            var env = ProcessInfo.processInfo.environment
            env["PORT"] = port
            env["LENNY_HANDS"] = Bundle.main.bundlePath + "/Contents/MacOS/lenny-hands"   // clicking by name, Apple's model
            env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + (env["PATH"] ?? "/usr/bin:/bin")   // ffmpeg, claude
            p.environment = env
            p.standardOutput = FileHandle.nullDevice
            p.standardError = FileHandle.nullDevice
            do { try p.run(); self.server = p } catch { return self.fail("Couldn't start Lenny's server in \(root).") }
            self.waitForServer(then)
        }
    }
    func waitForServer(_ then: @escaping () -> Void) {
        ping { up in
            if up { return then() }
            self.tries += 1
            if self.tries > 40 { return self.fail("Lenny's server didn't start. Run python3 server.py in \(root) to see why.") }
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.25) { self.waitForServer(then) }
        }
    }
    func ping(_ done: @escaping (Bool) -> Void) {
        var r = URLRequest(url: url.appendingPathComponent("control.json")); r.timeoutInterval = 1   // instant; api/voice scans every Mac voice first (~1s), which timed this out at boot = a black window
        URLSession.shared.dataTask(with: r) { _, resp, _ in
            DispatchQueue.main.async { done((resp as? HTTPURLResponse)?.statusCode == 200) }
        }.resume()
    }
    func fail(_ msg: String) {
        if veiled { veil(false) }   // an error he can't show while invisible
        web.loadHTMLString("<body style='background:#060908;color:#efe6d2;font:17px Helvetica;display:grid;place-items:center;height:100vh;margin:0'><p>\(msg)</p></body>", baseURL: nil)
    }

    // --- the microphone: the page asks, we say yes (macOS still asks you once, for the app)
    @available(macOS 12.0, *)
    func webView(_ w: WKWebView, requestMediaCapturePermissionFor origin: WKSecurityOrigin, initiatedByFrame f: WKFrameInfo,
                 type: WKMediaCaptureType, decisionHandler: @escaping (WKPermissionDecision) -> Void) {
        decisionHandler(origin.protocol == "http" && isLenny(host: origin.host, port: origin.port) ? .grant : .deny)
    }
    // file pickers
    func webView(_ w: WKWebView, runOpenPanelWith p: WKOpenPanelParameters, initiatedByFrame f: WKFrameInfo,
                 completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel(); panel.allowsMultipleSelection = p.allowsMultipleSelection
        panel.begin { completionHandler($0 == .OK ? panel.urls : nil) }
    }
    // Only Lenny's own page loads in his windows (it has the mic and the app bridge). A link elsewhere opens in
    // your browser; any other navigation away (a redirect, a script, a frame) is refused.
    func webView(_ w: WKWebView, decidePolicyFor a: WKNavigationAction, decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let u = a.request.url else { return decisionHandler(.cancel) }
        if u.absoluteString == "about:blank" || (u.scheme == "http" && isLenny(host: u.host, port: u.port)) {
            return decisionHandler(.allow)
        }
        if a.navigationType == .linkActivated, a.targetFrame?.isMainFrame ?? true, ["http", "https"].contains(u.scheme ?? "") {
            NSWorkspace.shared.open(u)
        }
        decisionHandler(.cancel)
    }

    // --- keep on top
    @objc func toggleOnTop(_ s: NSMenuItem) { setOnTop(window.level != .floating) }
    // a wake while the screen is still locked keeps him asleep; the unlock wakes him
    func macSleep(_ on: Bool) {
        if !on && CGSessionIsLocked() { return }
        web?.evaluateJavaScript("window.__macSleep && window.__macSleep(\(on))", completionHandler: nil)
    }
    func CGSessionIsLocked() -> Bool {
        (CGSessionCopyCurrentDictionary() as? [String: Any])?["CGSSessionScreenIsLocked"] as? Bool ?? false
    }
    @objc func toggleMute(_ s: NSMenuItem) { web.evaluateJavaScript("window.__mute && window.__mute()", completionHandler: nil) }
    func setOnTop(_ on: Bool) {
        window.level = on ? .floating : .normal
        window.collectionBehavior = on ? [.canJoinAllSpaces, .fullScreenAuxiliary] : [.fullScreenPrimary]
        UserDefaults.standard.set(on, forKey: "onTop")
        onTopItem?.state = on ? .on : .off
        side?.level = window.level
    }
    var onTopItem: NSMenuItem?

    func buildMenu() {
        let main = NSMenu()
        let appItem = NSMenuItem(); main.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Lenny", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Lenny", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: "Quit Lenny", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu

        let editItem = NSMenuItem(); main.addItem(editItem)
        let edit = NSMenu(title: "Edit")
        edit.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        edit.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        edit.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        edit.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editItem.submenu = edit

        let viewItem = NSMenuItem(); main.addItem(viewItem)
        let view = NSMenu(title: "View")
        let top = NSMenuItem(title: "Keep on Top", action: #selector(toggleOnTop(_:)), keyEquivalent: "t")
        let muteItem = NSMenuItem(title: "Mute Mic", action: #selector(toggleMute(_:)), keyEquivalent: "M")   // ⌘⇧M, works as the badge too
        muteItem.target = self; view.addItem(muteItem)
        top.target = self; view.addItem(top); onTopItem = top   // its check mark is set by setOnTop (the window doesn't exist yet here)
        view.addItem(withTitle: "Reload", action: #selector(WKWebView.reload(_:)), keyEquivalent: "r")
        view.addItem(withTitle: "Enter Full Screen", action: #selector(NSWindow.toggleFullScreen(_:)), keyEquivalent: "f")
        viewItem.submenu = view

        let winItem = NSMenuItem(); main.addItem(winItem)
        let win = NSMenu(title: "Window")
        win.addItem(withTitle: "Minimize", action: #selector(NSWindow.miniaturize(_:)), keyEquivalent: "m")
        winItem.submenu = win
        NSApp.windowsMenu = win
        NSApp.mainMenu = main
    }

    // closing Lenny ends everything: the server, Claude's turn and any jobs it was running (whoever started the server)
    func quitServer() {
        var r = URLRequest(url: url.appendingPathComponent("api/quit")); r.httpMethod = "POST"; r.timeoutInterval = 2
        let done = DispatchSemaphore(value: 0)
        URLSession.shared.dataTask(with: r) { _, _, _ in done.signal() }.resume()
        _ = done.wait(timeout: .now() + 2)
        server?.terminate()
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ a: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ n: Notification) {
        if mini { window.setFrameAutosaveName("Lenny.small"); window.setFrame(fullFrame, display: false); window.saveFrame(usingName: "Lenny.small") }
        quitServer()
    }
}

let app = NSApplication.shared
let delegate = App()
// killed rather than quit (kill, logout): still stop the server we started
for sig in [SIGTERM, SIGINT, SIGHUP] {
    signal(sig, SIG_IGN)
    let src = DispatchSource.makeSignalSource(signal: sig, queue: .main)
    src.setEventHandler { delegate.quitServer(); exit(0) }
    src.resume(); signalSources.append(src)
}
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
