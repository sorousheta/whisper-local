// MediaRecorder blobs after the first do not have their own WebM headers.
// Make independent mono PCM windows for preview, leaving the full recording intact.
class PreviewInput extends AudioWorkletProcessor {
  constructor() {
    super();
    this.samples = new Int16Array(sampleRate * 5);
    this.offset = 0;
  }
  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    for (let i = 0; i < input.length; i++) {
      this.samples[this.offset++] = Math.round(Math.max(-1, Math.min(1, input[i])) * 32767);
      if (this.offset === this.samples.length) {
        this.port.postMessage(this.samples, [this.samples.buffer]);
        this.samples = new Int16Array(sampleRate * 5);
        this.offset = 0;
      }
    }
    return true;
  }
}
registerProcessor("voice-preview", PreviewInput);
