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

// a borderless window (the badge) can't take focus by default, so clicks on it made macOS play its error sound
final class LennyWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
}

final class App: NSObject, NSApplicationDelegate, WKUIDelegate, WKNavigationDelegate, NSWindowDelegate, WKScriptMessageHandler {
    var window: NSWindow!
    // the page tells us where its own buttons sit in the drag strip (and when its menu is open), so those clicks reach it
    var noDrag: [NSRect] = []
    var menuOpen = false
    var downAt: NSPoint?
    var winAt = NSPoint.zero
    var dragging = false
    var web: WKWebView!
    var server: Process?
    var tries = 0

    func applicationDidFinishLaunching(_ n: Notification) {
        buildMenu()
        let cfg = WKWebViewConfiguration()
        cfg.userContentController.add(self, name: "lenny")
        // tells the page the app opens New / Edit / Tune / Mission in a second window (in a browser the page shows them itself)
        cfg.userContentController.addUserScript(WKUserScript(source: "window.__panels = true", injectionTime: .atDocumentStart, forMainFrameOnly: true))
        cfg.mediaTypesRequiringUserActionForPlayback = []          // his voice starts without a second click
        web = WKWebView(frame: .zero, configuration: cfg)
        web.uiDelegate = self
        web.navigationDelegate = self
        web.setValue(false, forKey: "drawsBackground")               // no white flash before the page paints

        window = LennyWindow(contentRect: NSRect(x: 0, y: 0, width: 356, height: 200),   // small: a little window that keeps you company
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
                if me.badgeBtn { me.downAt = nil; return e }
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
                if me.mini && me.badgeBtn { return e }
                if me.mini {
                    if !me.dragging, me.downAt != nil { me.setMini(false) }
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
            guard e.keyCode == 53, let me = self else { return e }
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
        if UserDefaults.standard.string(forKey: "NSWindow Frame Lenny.small") == nil { window.center() }
        if window.frame.width <= 240 || window.frame.height <= 135 {     // a badge-sized frame was saved: back to the normal size
            window.setFrame(NSRect(x: window.frame.maxX - 356, y: window.frame.maxY - 200, width: 356, height: 200), display: true)
        }
        window.makeKeyAndOrderFront(nil)
        window.makeFirstResponder(web)
        NSApp.activate(ignoringOtherApps: true)

        startServerIfNeeded { self.web.load(URLRequest(url: url)) }
    }

    func userContentController(_ c: WKUserContentController, didReceive m: WKScriptMessage) {
        let o = m.frameInfo.securityOrigin
        guard m.frameInfo.isMainFrame, o.protocol == "http", isLenny(host: o.host, port: o.port),
              let d = m.body as? [String: Any] else { return }
        // the second window: {panel: name | null} opens / closes it, {toMain: {...}} goes on to the main page
        if let top = d["onTop"] as? Bool { setOnTop(top); return }   // Tune › Keep on top
        if d.keys.contains("panel") {
            if let name = d["panel"] as? String { openPanel(name) } else { closePanel() }
            return
        }
        if let msg = d["toMain"], let data = try? JSONSerialization.data(withJSONObject: msg), let js = String(data: data, encoding: .utf8) {
            web.evaluateJavaScript("window.__fromPanel && window.__fromPanel(\(js))", completionHandler: nil)
            return
        }
        if m.webView !== web { return }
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
        let size = NSSize(width: 300, height: name == "tune" ? 380 : 400)
        if side == nil {
            let cfg = WKWebViewConfiguration()
            cfg.userContentController.add(self, name: "lenny")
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
        s.setFrame(NSRect(origin: s.frame.origin, size: size), display: false)
        placePanel()
        w.load(URLRequest(url: URL(string: "http://localhost:\(port)/?panel=\(name)&top=\(window.level == .floating ? 1 : 0)")!))
        if s.parent == nil { window.addChildWindow(s, ordered: .above) }
        s.level = window.level
        s.makeKeyAndOrderFront(nil)
    }
    func placePanel() {
        guard let s = side else { return }
        let f = window.frame, w = s.frame.width, h = s.frame.height
        let vis = (window.screen ?? NSScreen.main)?.visibleFrame ?? f
        let x = f.maxX + 8 + w <= vis.maxX ? f.maxX + 8 : f.minX - 8 - w
        let y = min(max(f.maxY - h, vis.minY), vis.maxY - h)
        s.setFrameOrigin(NSPoint(x: x, y: y))
    }
    func closePanel() {
        guard let s = side else { return }
        window.removeChildWindow(s)
        s.orderOut(nil)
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
    var badgeAt = NSRect.zero   // where the badge landed, to tell whether it was dragged since
    func setMini(_ on: Bool) {
        guard on != mini else { return }
        if on { closePanel() }
        mini = on
        if on {
            // hide: lose the frame, round off, shrink into his top-right corner, then the page shows only his face
            badgeStyle(true)
            fullFrame = window.frame
            window.minSize = NSSize(width: 48, height: 48)
            let s: CGFloat = 168
            badgeAt = NSRect(x: fullFrame.maxX - s, y: fullFrame.maxY - s, width: s, height: s)
            window.setFrame(badgeAt, display: true, animate: true)
            web.evaluateJavaScript("window.__mini && window.__mini(true)", completionHandler: nil)
        } else {
            // show = hide played backwards: grow from the badge (still round, face only) back to where he was, then the frame
            // and the page's buttons return. If the badge was dragged somewhere, he opens from there (top-right corner kept).
            var f = fullFrame
            if window.frame.origin != badgeAt.origin {
                f.origin = NSPoint(x: window.frame.maxX - f.width, y: window.frame.maxY - f.height)
            }
            if let vis = (window.screen ?? NSScreen.main)?.visibleFrame {   // kept on screen
                f.size.width = min(f.width, vis.width); f.size.height = min(f.height, vis.height)
                f.origin.x = min(max(f.minX, vis.minX), vis.maxX - f.width)
                f.origin.y = min(max(f.minY, vis.minY), vis.maxY - f.height)
            }
            fullFrame = f
            window.minSize = NSSize(width: 240, height: 135)
            window.setFrame(f, display: true, animate: true)
            badgeStyle(false)
            window.setFrame(f, display: true)   // the title bar style change can nudge the frame: pin it
            web.evaluateJavaScript("window.__mini && window.__mini(false)", completionHandler: nil)
        }
    }
    func badgeStyle(_ on: Bool) {
        for b in [NSWindow.ButtonType.closeButton, .miniaturizeButton, .zoomButton] { window.standardWindowButton(b)?.isHidden = on }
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
        // changing the style mask drops the keyboard focus; hand it back to the page so typing to him keeps working
        window.makeFirstResponder(web)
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
        var r = URLRequest(url: url.appendingPathComponent("api/voice")); r.timeoutInterval = 1
        URLSession.shared.dataTask(with: r) { _, resp, _ in
            DispatchQueue.main.async { done((resp as? HTTPURLResponse)?.statusCode == 200) }
        }.resume()
    }
    func fail(_ msg: String) {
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
