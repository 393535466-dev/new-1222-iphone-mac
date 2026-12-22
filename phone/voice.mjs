// 一次按住对应一次录音。手势、麦克风和服务就绪分别管理，最终执行只由电脑负责。
export function createHoldVoice({send, sendAudio, capture, id, changed, transcript, started, ended,
  onSignal = () => {}, schedule = setTimeout, clear = clearTimeout}) {
  let current = null;
  const update = () => changed(current);
  function measureSignal(voice, frame) {
    const signal = voice.signal;
    if (!signal) return;
    const samples = new DataView(frame);
    for (let offset = 0; offset + 1 < samples.byteLength; offset += 2) {
      signal.peak = Math.max(signal.peak, Math.abs(samples.getInt16(offset, true)));
      signal.samples++;
    }
    signal.heard ||= signal.peak > 0;
    // One reading per 240 ms of 16 kHz audio. Weak sound is still sent to ASR.
    if (signal.samples < 3840) return;
    const level = signal.peak === 0 ? 'silent' : signal.peak < 300 ? 'weak' : 'present';
    if (level !== signal.level) onSignal(level);
    signal.level = level;
    signal.samples = 0;
    signal.peak = 0;
  }
  function cleanup(voice) {
    clear(voice.readyTimer); clear(voice.limitTimer); clear(voice.resultTimer);
    voice.frames = []; voice.bytes = 0; voice.audio?.cancel();
  }
  function finish(voice, error) {
    if (current !== voice) return;
    current = null; cleanup(voice); ended(voice, error); update();
  }
  function cancel(reason = '已取消，文字草稿已保留', notifyServer = true) {
    const voice = current;
    if (!voice) return;
    if (notifyServer) { try { send({type:'voice.cancel', id:voice.id}); } catch {} }
    finish(voice, reason);
  }
  function flush(voice) {
    if (current !== voice || !voice.ready) return;
    try {
      for (const frame of voice.frames) sendAudio(frame);
      voice.frames = []; voice.bytes = 0;
      if (voice.flushed && !voice.stopSent) {
        voice.stopSent = true; voice.phase = 'processing';
        send({type:'voice.stop', id:voice.id}); update();
        voice.resultTimer = schedule(() => cancel('处理超时，结果未知，请先查看电脑状态'),voice.mode === 'auto' ? 225000 : voice.mode === 'desktop' ? 210000 : 120000);
      }
    } catch (error) { cancel(error.message); }
  }
  return {
    get current() { return current; },
    async start(mode) {
      if (current) return;
      if (!['command','transcribe','classroom','thinking','desktop','auto'].includes(mode)) throw new Error('语音模式无效');
      const voice = {id:id(), mode, phase:'opening', ready:false, frames:[], bytes:0, text:''};
      if (mode === 'classroom') voice.signal = {heard:false, samples:0, peak:0, level:null};
      current = voice; started(voice); update();
      try {
        const message = {type:'voice.start', id:voice.id, mode:mode === 'classroom' ? 'transcribe' : ['thinking','desktop','auto'].includes(mode) ? 'command' : mode};
        if (mode === 'thinking') message.taskMode = 'agent';
        if (mode === 'desktop' || mode === 'auto') message.taskMode = mode;
        send(message);
        voice.readyTimer = schedule(() => cancel('语音服务连接超时，请重试'),16000);
        voice.limitTimer = schedule(() => cancel('已达到 60 秒，请分段说话'),60000);
        // 麦克风与识别连接并行准备，最多暂存八秒 PCM，防止网络故障无限积压。
        const audio = await capture(frame => {
          if (current !== voice || voice.stopSent) return;
          measureSignal(voice, frame);
          voice.frames.push(frame); voice.bytes += frame.byteLength;
          if (voice.bytes > 16000 * 2 * 8) return cancel('语音网络过慢，本次已取消，请重试');
          flush(voice);
        }, error => { if (current === voice) cancel(error.message || '录音中断，本次不会执行'); });
        if (current !== voice) { audio.cancel(); return; }
        voice.audio = audio; voice.phase = 'recording'; update();
      } catch (error) { if (current === voice) cancel(error.name === 'NotAllowedError' ? '请允许手机浏览器使用麦克风' : error.message); }
    },
    async stop() {
      const voice = current;
      if (!voice) return;
      if (voice.phase === 'opening') return cancel('麦克风尚未准备好，请按住直到出现“正在听”');
      if (voice.phase !== 'recording') return;
      voice.phase = 'stopping'; clear(voice.limitTimer); update();
      try {
        await voice.audio.finish();
        if (current !== voice) return;
        if (voice.signal && !voice.signal.heard) {
          cancel('没收到声音。请在 iPhone 本机按住，等显示“正在听”再说话。');
          return;
        }
        voice.flushed = true; flush(voice);
      } catch (error) { if (current === voice) cancel(error.message); }
    },
    receive(message) {
      const voice = current;
      if (!voice || message.id !== voice.id) return;
      if (message.type === 'voice.ready') {
        voice.ready = true; clear(voice.readyTimer); flush(voice);
      } else if (message.type === 'voice.partial' || message.type === 'voice.final') {
        if (typeof message.text === 'string') {
          voice.text = message.text; transcript(message.text, message.type === 'voice.final', voice);
        }
      } else if (message.type === 'result') {
        voice.result = message; finish(voice, message.ok ? null : message.message || '语音未完成');
      } else if (message.type === 'voice.error') cancel(message.message || '语音未完成');
    },
    cancel,
  };
}

async function playPressSound(context) {
  const tone = context.createOscillator();
  const volume = context.createGain();
  const start = context.currentTime, end = start + .065;
  let timeout;
  try {
    tone.frequency.value = 880;
    volume.gain.setValueAtTime(0,start);
    volume.gain.linearRampToValueAtTime(.08,start + .008);
    volume.gain.linearRampToValueAtTime(0,end);
    tone.connect(volume);
    volume.connect(context.destination);
    await new Promise(resolve => {
      tone.onended = resolve;
      timeout = setTimeout(resolve,150);
      tone.start(start);
      tone.stop(end);
    });
  } finally {
    clearTimeout(timeout);
    tone.disconnect();
    volume.disconnect();
  }
}

export async function capturePCM(onFrame, onError, {pressSound = false} = {}) {
  const AudioContext = window.AudioContext || window.webkitAudioContext;
  const context = new AudioContext();
  let stream, source, node, flushed, rejectFlush, flushTimer, closed = false;
  const close = () => {
    if (closed) return;
    closed = true; clearTimeout(flushTimer);
    rejectFlush?.(new Error('录音已取消')); rejectFlush = null;
    stream?.getTracks().forEach(track => track.stop());
    try { source?.disconnect(); node?.disconnect(); } catch {}
    context.close().catch(() => {});
  };
  try {
    // resume 和麦克风请求都发起于按下手势，而不是等网络回调后再发起。
    let resumeError;
    const resumed = context.resume().catch(error => { resumeError = error; });
    stream = await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true}});
    await resumed; if (resumeError) throw resumeError;
    await context.audioWorklet.addModule('/pcm-worklet.js');
    // Let the cue finish before connecting the microphone to the recorder.
    if (pressSound) await playPressSound(context).catch(() => {});
    node = new AudioWorkletNode(context,'phone-pcm',{numberOfInputs:1,numberOfOutputs:1,channelCount:1});
    node.onprocessorerror = () => onError(new Error('录音处理器已停止，本次不会执行'));
    stream.getAudioTracks().forEach(track => track.addEventListener('ended',() => { if (!closed) onError(new Error('麦克风录音已中断，本次不会执行')); }));
    node.port.onmessage = event => {
      if (closed) return;
      if (event.data.type === 'pcm') onFrame(event.data.buffer);
      else if (event.data.type === 'flushed') flushed?.();
    };
    const mute = context.createGain(); mute.gain.value = 0;
    source = context.createMediaStreamSource(stream); source.connect(node); node.connect(mute); mute.connect(context.destination);
    return {
      async finish() {
        if (closed) throw new Error('录音已中断');
        try { await new Promise((resolve,reject) => {
          rejectFlush = reject;
          flushed = () => { rejectFlush = null; resolve(); };
          node.onprocessorerror = () => reject(new Error('录音处理器已停止，本次不会执行'));
          flushTimer = setTimeout(() => reject(new Error('录音尾帧未完成，本次不会执行')),3000);
          node.port.postMessage('flush');
        }); } finally { close(); }
      },
      cancel: close,
    };
  } catch (error) { close(); throw error; }
}
