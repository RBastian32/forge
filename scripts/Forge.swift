import Cocoa
import WebKit

final class Forge: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate {
    let server = Process()
    let pipe = Pipe()
    var window: NSWindow!
    var view: WKWebView!
    var origin: URL?
    var quitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        let menu = NSMenu()
        for (name, items) in [
            ("Forge", [("Quit Forge", "terminate:", "q")]),
            ("Edit", [("Undo", "undo:", "z"), ("Cut", "cut:", "x"), ("Copy", "copy:", "c"),
                     ("Paste", "paste:", "v"), ("Select All", "selectAll:", "a")]),
            ("View", [("Reload", "reload:", "r"), ("Close", "performClose:", "w")])
        ] {
            let group = NSMenu(title: name)
            menu.addItem(withTitle: name, action: nil, keyEquivalent: "").submenu = group
            for (title, action, key) in items {
                group.addItem(withTitle: title, action: NSSelectorFromString(action), keyEquivalent: key)
            }
        }
        NSApp.mainMenu = menu
        let rect = NSScreen.main?.visibleFrame ?? NSRect(x:0,y:0,width:1200,height:800)
        let size = NSRect(x: 0, y: 0, width: min(1400, rect.width * 0.95), height: min(960, rect.height * 0.90))
        window = NSWindow(contentRect: size, styleMask: [.titled,.closable,.resizable,.miniaturizable],
                          backing: .buffered, defer: false)
        window.title = "Forge"
        window.center()
        window.isReleasedWhenClosed = false
        window.minSize = NSSize(width: 420, height: 540)
        view = WKWebView(frame: size)
        view.navigationDelegate = self
        view.uiDelegate = self
        window.contentView = view
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps:true)
        view.loadHTMLString("<body style='font:20px system-ui;padding:10%'>Opening Forge…</body>", baseURL:nil)

        let root = Bundle.main.resourceURL!
        server.executableURL = root.appendingPathComponent("runtime/bin/python3")
        server.arguments = ["-IB",root.appendingPathComponent("desktop_update.py").path]
        server.currentDirectoryURL = FileManager.default.homeDirectoryForCurrentUser
        server.standardOutput = pipe
        server.terminationHandler = { _ in
            DispatchQueue.main.async { if !self.quitting { self.failed() } }
        }
        do { try server.run() } catch { failed(); return }
        DispatchQueue.global().async {
            var text = ""
            while true {
                let chunk = self.pipe.fileHandleForReading.availableData
                if chunk.isEmpty { break }
                text += String(decoding: chunk, as: UTF8.self)
                if let line = text.split(separator:"\n").first(where: { $0.hasPrefix("forge app: http://127.0.0.1:") && $0.contains(" (Ctrl-C") }),
                   let url = URL(string:String(line.split(separator:" ")[2])) {
                    DispatchQueue.main.async {
                        self.origin = url
                        self.view.load(URLRequest(url:url))
                    }
                    while !self.pipe.fileHandleForReading.availableData.isEmpty {}
                    break
                }
            }
        }
    }

    func failed() {
        let alert = NSAlert()
        alert.messageText = "The Forge server stopped."
        alert.informativeText = "Reopen Forge. If this continues, check the application log in Console."
        alert.runModal()
        NSApp.terminate(nil)
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ notification: Notification) {
        quitting = true
        if server.isRunning { server.interrupt() }
    }
    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { decisionHandler(.cancel); return }
        let preview = action.targetFrame?.isMainFrame == false &&
            url.host?.range(of: #"^[0-9a-f]{32}\.localhost$"#, options: .regularExpression) != nil
        let workspace = url.host == "127.0.0.1" && url.port == origin?.port
        if url.scheme == "about" || (url.scheme == "http" && (workspace || preview)) {
            decisionHandler(.allow)
            return
        }
        if action.sourceFrame.isMainFrame && action.navigationType == .linkActivated &&
            ["https","http"].contains(url.scheme ?? "") { NSWorkspace.shared.open(url) }
        decisionHandler(.cancel)
    }
    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        guard frame.isMainFrame else { completionHandler(false); return }
        let alert = NSAlert()
        alert.messageText = message
        alert.addButton(withTitle:"Continue")
        alert.addButton(withTitle:"Cancel")
        completionHandler(alert.runModal() == .alertFirstButtonReturn)
    }
    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        if frame.isMainFrame {
            let alert = NSAlert()
            alert.messageText = message
            alert.runModal()
        }
        completionHandler()
    }
    func webView(_ webView: WKWebView, runJavaScriptTextInputPanelWithPrompt prompt: String,
                 defaultText: String?, initiatedByFrame frame: WKFrameInfo,
                 completionHandler: @escaping (String?) -> Void) {
        guard frame.isMainFrame else { completionHandler(nil); return }
        let alert = NSAlert()
        alert.messageText = prompt
        let field = NSTextField(frame:NSRect(x:0,y:0,width:340,height:26))
        field.stringValue = defaultText ?? ""
        alert.accessoryView = field
        alert.addButton(withTitle:"OK")
        alert.addButton(withTitle:"Cancel")
        alert.window.initialFirstResponder = field
        completionHandler(alert.runModal() == .alertFirstButtonReturn ? field.stringValue : nil)
    }
    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters,
                 initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        guard frame.isMainFrame else { completionHandler(nil); return }
        let panel = NSOpenPanel()
        completionHandler(panel.runModal() == .OK ? panel.urls : nil)
    }
}
let app = NSApplication.shared
let controller = Forge()
app.setActivationPolicy(.regular)
app.delegate = controller
app.run()
