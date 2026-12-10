// hear-local: free, on-this-Mac speech to text for Lenny (Apple SpeechAnalyzer, the engine behind macOS dictation).
// Kept running by server.py so the model loads once. Two ways in, one JSON object per line on stdin:
//   "/path/to/file.wav"                      -> {"text": ...}                  (a whole clip)
//   {"start": id}                            -> starts a live take (words while you talk)
//   {"pcm": "<base64 16kHz float32 mono>"}   -> audio for the live take; replies {"partial": ...} now and then
//   {"end": true}                            -> {"text": ...} the moment the take is closed
//   {"cancel": true}                         -> drops the live take
import Foundation
import Speech
import AVFoundation

let out = FileHandle.standardOutput
let outLock = NSLock()
func line(_ obj: [String: Any]) {
    let d = try! JSONSerialization.data(withJSONObject: obj)
    outLock.withLock { out.write(d + "\n".data(using: .utf8)!) }
}
let words = Array(CommandLine.arguments.dropFirst())
func transcriber() -> DictationTranscriber {
    DictationTranscriber(locale: Locale(identifier: "en-US"), preset: .progressiveLongDictation)   // the preset Utter uses: noticeably better on full sentences
}
let inFormat = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false)!

actor Ears {
    var format: AVAudioFormat?
    var converter: AVAudioConverter?
    var analyzer: SpeechAnalyzer?
    var input: AsyncStream<AnalyzerInput>.Continuation?
    var reader: Task<String, Error>?
    var latest = ""

    func warm() async {
        let t = transcriber()
        do {
            if let req = try await AssetInventory.assetInstallationRequest(supporting: [t]) { try await req.downloadAndInstall() }
        } catch { line(["error": "assets: \(error)"]) }
        format = await SpeechAnalyzer.bestAvailableAudioFormat(compatibleWith: [t])
        if let format { converter = AVAudioConverter(from: inFormat, to: format) }
    }

    func setPartial(_ s: String) { latest = s }

    func start() async {
        await cancel()
        latest = ""; fedFrames = 0
        let t = transcriber()
        let a = SpeechAnalyzer(modules: [t])
        if !words.isEmpty { let c = AnalysisContext(); c.contextualStrings[.general] = words; try? await a.setContext(c) }
        let (stream, cont) = AsyncStream<AnalyzerInput>.makeStream()
        analyzer = a; input = cont
        reader = Task {
            var done = "", guess = ""
            for try await r in t.results {
                if r.isFinal { done += String(r.text.characters); guess = "" } else { guess = String(r.text.characters) }
                let now = done + guess
                await self.setPartial(now)
                line(["partial": now])
            }
            return done + guess
        }
        do { try await a.start(inputSequence: stream) } catch { line(["error": "start: \(error)"]) }
    }

    var fedFrames = 0
    func feed(_ b64: String) {
        guard let input, let format, let converter, let data = Data(base64Encoded: b64), data.count >= 4 else { return }
        let n = data.count / 4
        guard let buf = AVAudioPCMBuffer(pcmFormat: inFormat, frameCapacity: AVAudioFrameCount(n)) else { return }
        buf.frameLength = AVAudioFrameCount(n)
        data.withUnsafeBytes { raw in
            let src = raw.bindMemory(to: Float.self)
            for i in 0..<n { buf.floatChannelData![0][i] = src[i] }
        }
        let cap = AVAudioFrameCount(Double(n) * format.sampleRate / 16000) + 64
        guard let o = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: cap) else { return }
        var fed = false; var err: NSError?
        converter.convert(to: o, error: &err) { _, st in
            if fed { st.pointee = .noDataNow; return nil }
            fed = true; st.pointee = .haveData; return buf
        }
        if err == nil, o.frameLength > 0 { fedFrames += Int(o.frameLength); input.yield(AnalyzerInput(buffer: o)) }
    }

    func end() async -> String {
        guard let a = analyzer, let r = reader else { return "" }
        if fedFrames == 0 { await cancel(); return "" }        // nothing was said: don't wait on the engine
        input?.finish(); input = nil
        // finalizing has been seen to hang when nothing was said: cap it and use the last guess
        let fin = Task { try? await a.finalizeAndFinishThroughEndOfInput() }
        let capped = Task { try? await Task.sleep(nanoseconds: 1_500_000_000); await a.cancelAndFinishNow() }
        _ = await fin.value; capped.cancel()
        let late = Task { try? await Task.sleep(nanoseconds: 2_000_000_000); r.cancel() }
        let text = (try? await r.value) ?? latest
        late.cancel()
        analyzer = nil; reader = nil
        return text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    func cancel() async {
        input?.finish(); input = nil
        if let a = analyzer { await a.cancelAndFinishNow() }
        reader?.cancel(); analyzer = nil; reader = nil
    }

    func file(_ path: String) async -> [String: Any] {
        do {
            let f = try AVAudioFile(forReading: URL(fileURLWithPath: path))
            let t = transcriber()
            let a = SpeechAnalyzer(modules: [t])
            if !words.isEmpty { let c = AnalysisContext(); c.contextualStrings[.general] = words; try? await a.setContext(c) }
            let r = Task { () -> String in
                var done = "", guess = ""
                for try await x in t.results { if x.isFinal { done += String(x.text.characters); guess = "" } else { guess = String(x.text.characters) } }
                return done + guess
            }
            if let last = try await a.analyzeSequence(from: f) { try await a.finalizeAndFinish(through: last) } else { await a.cancelAndFinishNow() }
            return ["text": try await r.value.trimmingCharacters(in: .whitespacesAndNewlines)]
        } catch { return ["error": "\(error)"] }
    }
}

let ears = Ears()
let sem = DispatchSemaphore(value: 0)
Task {
    await ears.warm()
    line(["ready": true])
    while let l = readLine() {
        let s = l.trimmingCharacters(in: .whitespaces)
        if s.hasPrefix("{"), let d = s.data(using: .utf8), let m = try? JSONSerialization.jsonObject(with: d) as? [String: Any] {
            if m["start"] != nil { await ears.start() }
            else if let p = m["pcm"] as? String { await ears.feed(p) }
            else if m["end"] != nil { line(["text": await ears.end()]) }
            else if m["cancel"] != nil { await ears.cancel() }
        } else if !s.isEmpty {
            line(await ears.file(s))
        }
    }
    sem.signal()
}
sem.wait()
