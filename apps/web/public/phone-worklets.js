// The browser phone's audio, ported from services/backend/app/static/dev_talk.html.
// Capture: microphone to 20 ms frames of PCM16 mono 8 kHz. Playback: the reverse, with marks.
class Capture extends AudioWorkletProcessor {
  constructor() {
    super();
    const taps = 63, cutoff = 3600 / sampleRate, mid = (taps - 1) / 2;
    this.fir = Float32Array.from({ length: taps }, (_, i) => {
      const x = i - mid;
      const sinc = x === 0 ? 2 * cutoff : Math.sin(2 * Math.PI * cutoff * x) / (Math.PI * x);
      return sinc * (0.54 - 0.46 * Math.cos((2 * Math.PI * i) / (taps - 1)));
    });
    this.history = new Float32Array(taps);
    this.step = sampleRate / 8000;
    this.phase = 0;
    this.previous = 0;
    this.frame = new Int16Array(160);
    this.filled = 0;
    this.energy = 0;
  }
  process(inputs) {
    const input = inputs[0][0];
    if (!input) return true;
    for (const sample of input) {
      this.history.copyWithin(0, 1);
      this.history[this.history.length - 1] = sample;
      let y = 0;
      for (let i = 0; i < this.fir.length; i++) y += this.fir[i] * this.history[i];
      // phase counts input samples until the next 8 kHz output sample
      while (this.phase < 1) {
        const value = this.previous + (y - this.previous) * this.phase;
        const clipped = Math.max(-1, Math.min(1, value));
        this.frame[this.filled++] = Math.round(clipped * 32767);
        this.energy += clipped * clipped;
        if (this.filled === 160) {
          this.port.postMessage({
            pcm: this.frame.buffer.slice(0),
            level: Math.sqrt(this.energy / 160),
          });
          this.filled = 0;
          this.energy = 0;
        }
        this.phase += this.step;
      }
      this.phase -= 1;
      this.previous = y;
    }
    return true;
  }
}

class Playback extends AudioWorkletProcessor {
  constructor() {
    super();
    this.queue = [];
    this.index = 0;
    this.position = 0;
    this.port.onmessage = ({ data }) => {
      if (data.type === "clear") {
        this.queue = [];
        this.index = 0;
        this.position = 0;
      } else this.queue.push(data);
    };
  }
  next() {
    while (this.queue.length) {
      const head = this.queue[0];
      if (head.type === "mark") {
        this.port.postMessage({ mark: head.name });
        this.queue.shift();
      } else if (this.index >= head.samples.length) {
        this.queue.shift();
        this.index = 0;
      } else return head.samples;
    }
    return null;
  }
  process(inputs, outputs) {
    const out = outputs[0][0], step = 8000 / sampleRate;
    for (let i = 0; i < out.length; i++) {
      const samples = this.next();
      if (!samples) {
        out[i] = 0;
        continue;
      }
      const a = samples[this.index];
      const b = this.index + 1 < samples.length ? samples[this.index + 1] : a;
      out[i] = a + (b - a) * this.position;
      this.position += step;
      while (this.position >= 1) {
        this.position -= 1;
        this.index++;
      }
    }
    this.next();
    return true;
  }
}

registerProcessor("capture", Capture);
registerProcessor("playback", Playback);
