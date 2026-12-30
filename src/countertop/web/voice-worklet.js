// Runs on the browser's audio thread. Converts between its sample rate and the CLIs'.

class Microphone extends AudioWorkletProcessor {
  constructor({ processorOptions: { rate } }) {
    super();
    this.step = sampleRate / rate;
    this.sum = 0;
    this.count = 0;
    this.next = this.step;
    this.seen = 0;
    this.chunk = new Int16Array(rate / 25); // 40 ms
    this.filled = 0;
  }

  process([input]) {
    for (const sample of input[0] || []) {
      this.sum += sample;
      this.count += 1;
      this.seen += 1;
      if (this.seen < this.next) continue;
      this.next += this.step;
      const value = Math.max(-1, Math.min(1, this.sum / this.count));
      this.sum = 0;
      this.count = 0;
      this.chunk[this.filled] = value * 32767;
      this.filled += 1;
      if (this.filled === this.chunk.length) {
        this.port.postMessage(this.chunk.slice().buffer);
        this.filled = 0;
      }
    }
    return true;
  }
}

class Speaker extends AudioWorkletProcessor {
  constructor({ processorOptions: { rate } }) {
    super();
    this.step = rate / sampleRate;
    this.enough = rate * 0.12; // wait for a little sound before starting, so it does not stutter
    this.sound = new Float32Array(0);
    this.at = 0;
    this.playing = false;
    this.port.onmessage = ({ data }) => {
      const fresh = new Int16Array(data);
      const rest = this.sound.subarray(Math.floor(this.at));
      const joined = new Float32Array(rest.length + fresh.length);
      joined.set(rest);
      for (let i = 0; i < fresh.length; i += 1) joined[rest.length + i] = fresh[i] / 32768;
      this.at %= 1;
      this.sound = joined;
    };
  }

  process(_, [output]) {
    if (!this.playing && this.sound.length - this.at >= this.enough) this.playing = true;
    for (let i = 0; this.playing && i < output[0].length; i += 1) {
      const place = Math.floor(this.at);
      if (place + 1 >= this.sound.length) { this.playing = false; break; }
      const part = this.at - place;
      const value = this.sound[place] * (1 - part) + this.sound[place + 1] * part;
      for (const channel of output) channel[i] = value;
      this.at += this.step;
    }
    return true;
  }
}

registerProcessor('microphone', Microphone);
registerProcessor('speaker', Speaker);
