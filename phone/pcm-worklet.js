import {StreamingResampler, pcm16le} from './core.mjs';
class PhonePCMProcessor extends AudioWorkletProcessor {
  constructor() {
    super(); this.resampler = new StreamingResampler(sampleRate); this.pending = []; this.finished = false;
    this.port.onmessage = event => {
      if (event.data === 'flush' && !this.finished) {
        this.append(this.resampler.flush()); this.finished = true;
        if (this.pending.length) this.send(this.pending.splice(0));
        this.port.postMessage({type:'flushed'});
      }
    };
  }
  send(samples) { const buffer = pcm16le(samples); this.port.postMessage({type:'pcm',buffer},[buffer]); }
  append(samples) { for (const value of samples) this.pending.push(value); while (this.pending.length >= 320) this.send(this.pending.splice(0,320)); }
  process(inputs) { if (!this.finished && inputs[0]?.[0]) this.append(this.resampler.process(inputs[0][0])); return !this.finished; }
}
registerProcessor('phone-pcm',PhonePCMProcessor);
