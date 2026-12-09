// Lenny's mouth, kept warm: one long-running process that renders lines with Apple's speech voices.
// `say` loads the voice again for every line (several seconds for an Enhanced voice); this keeps it loaded.
// stdin: one JSON line per request {"voice": "Veena (Enhanced)", "rate": 175, "text": "...", "out": "/path/l.aiff"}
// stdout: one line back per request: "ok" or "err <why>". Built by server.py on first use (swiftc -O).
import AVFoundation
import Foundation

let synth = AVSpeechSynthesizer()
// The end of a line = the synthesizer saying it finished. NOT an empty buffer: Premium voices send an empty
// buffer between sentences, and stopping there cut every reply off after its first sentence.
final class Finish: NSObject, AVSpeechSynthesizerDelegate {
    var onDone: (() -> Void)?
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) { onDone?() }
    func speechSynthesizer(_ s: AVSpeechSynthesizer, didCancel u: AVSpeechUtterance) { onDone?() }
}
let finish = Finish()
synth.delegate = finish
setvbuf(stdout, nil, _IOLBF, 0)

// "Veena (Enhanced)" / "Grandpa (English (US))" (the names `say -v ?` prints) -> an AVSpeechSynthesisVoice
func findVoice(_ name: String) -> AVSpeechSynthesisVoice? {
    let all = AVSpeechSynthesisVoice.speechVoices()
    if let v = all.first(where: { $0.name == name }) { return v }   // some carry the quality in the name: "Veena (Enhanced)"
    let base = name.components(separatedBy: " (").first ?? name
    let want: AVSpeechSynthesisVoiceQuality? = name.contains("(Premium)") ? .premium : name.contains("(Enhanced)") ? .enhanced : nil
    let lang: String? = name.range(of: #"\((\w+) \((\w+)\)\)"#, options: .regularExpression) != nil ? name : nil
    let same = all.filter { $0.name == base }
    if let w = want, let v = same.first(where: { $0.quality == w }) { return v }
    if let l = lang {   // "Grandpa (English (US))": pick the en-US one
        let region = l.contains("(US)") ? "en-US" : l.contains("(UK)") ? "en-GB" : nil
        if let r = region, let v = same.first(where: { $0.language == r }) { return v }
    }
    return same.first
}

func render(_ req: [String: Any]) -> String {
    guard let text = req["text"] as? String, let out = req["out"] as? String, let name = req["voice"] as? String else { return "err bad request" }
    guard let voice = findVoice(name) else { return "err no voice \(name)" }
    let u = AVSpeechUtterance(string: text)
    u.voice = voice
    // `say -r` is words per minute (175 normal); AVSpeech's rate is 0...1 with 0.5 normal
    let wpm = (req["rate"] as? Double) ?? 175
    u.rate = Float(max(0.1, min(0.9, 0.5 * wpm / 175)))
    let done = DispatchSemaphore(value: 0)
    let lock = NSLock()
    var signalled = false, lastBuf = Date()
    let end = { lock.lock(); defer { lock.unlock() }; if !signalled { signalled = true; done.signal() } }
    finish.onDone = { end() }
    var file: AVAudioFile?
    var failure: String?
    let url = URL(fileURLWithPath: out)
    synth.write(u) { buf in
        guard let pcm = buf as? AVAudioPCMBuffer else { return }
        lastBuf = Date()
        if pcm.frameLength == 0 {   // maybe the end, maybe just between sentences: end only if nothing more comes
            DispatchQueue.global().asyncAfter(deadline: .now() + 1.5) { if Date().timeIntervalSince(lastBuf) >= 1.4 { end() } }
            return
        }
        do {
            if file == nil {
                let settings: [String: Any] = [AVFormatIDKey: kAudioFormatLinearPCM, AVSampleRateKey: pcm.format.sampleRate,
                                               AVNumberOfChannelsKey: pcm.format.channelCount, AVLinearPCMBitDepthKey: 16,
                                               AVLinearPCMIsBigEndianKey: true, AVLinearPCMIsFloatKey: false]
                file = try AVAudioFile(forWriting: url, settings: settings, commonFormat: pcm.format.commonFormat,
                                       interleaved: pcm.format.isInterleaved)
            }
            try file?.write(from: pcm)
        } catch { failure = "\(error)" }
    }
    if done.wait(timeout: .now() + 120) == .timedOut { synth.stopSpeaking(at: .immediate); return "err timeout" }
    finish.onDone = nil
    file = nil   // closes it
    return failure.map { "err \($0)" } ?? "ok"
}

Thread {
    while let line = readLine() {
        guard let d = line.data(using: .utf8), let req = try? JSONSerialization.jsonObject(with: d) as? [String: Any] else {
            print("err bad json"); continue
        }
        print(render(req))
    }
    exit(0)
}.start()
RunLoop.main.run()
