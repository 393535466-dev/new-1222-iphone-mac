import test from 'node:test';
import assert from 'node:assert/strict';
import {createHoldVoice} from '../phone/voice.mjs';
function fixture(options={}) {
  const sent=[],texts=[],ended=[],levels=[],timers=new Map();let frame,serial=0,closeCount=0;
  const audio={cancel(){closeCount++;},async finish(){frame(new Uint8Array(options.tail || [3,0]).buffer);}};
  const engine=createHoldVoice({onSignal:level=>levels.push(level),send:m=>sent.push(m),sendAudio:b=>sent.push({audio:[...new Uint8Array(b)]}),id:()=>`r${++serial}`,capture:async cb=>{frame=cb;return options.capture ? options.capture(audio) : audio;},changed(){},transcript:(...args)=>texts.push(args),started(){},ended:(...args)=>ended.push(args),schedule:(fn,ms)=>{const id=++serial;timers.set(id,{fn,ms});return id;},clear:id=>timers.delete(id)});
  return {engine,sent,texts,ended,levels,timers,audio,frame:b=>frame(new Uint8Array(b).buffer),get closes(){return closeCount;}};
}
test('思考模式单独传递Agent标记，沿用一次录音一次提交的语音链路',async()=>{
  const f=fixture();await f.engine.start('thinking');const id=f.engine.current.id;
  assert.deepEqual(f.sent,[{type:'voice.start',id,mode:'command',taskMode:'agent'}]);
  f.engine.receive({type:'voice.ready',id});f.frame([1,0]);await f.engine.stop();await f.engine.stop();
  assert.equal(f.sent.filter(message=>message.type==='voice.stop').length,1);
  f.engine.receive({type:'voice.final',id,text:'找今天最新的PDF并打开'});
  f.engine.receive({type:'result',id,ok:true,data:{simulated:true}});
  assert.equal(f.ended.length,1);assert.equal(f.engine.current,null);assert.equal(f.timers.size,0);
});

test('连接准备与录音并行；松手先送完整音频再stop，重复松手不重复执行',async()=>{
  const f=fixture();await f.engine.start('command');const id=f.engine.current.id;
  f.frame([1,0]);await f.engine.stop();await f.engine.stop();
  assert.deepEqual(f.sent,[{type:'voice.start',id,mode:'command'}]);
  f.engine.receive({type:'voice.ready',id});
  assert.deepEqual(f.sent,[{type:'voice.start',id,mode:'command'},{audio:[1,0]},{audio:[3,0]},{type:'voice.stop',id}]);
  f.engine.receive({type:'voice.ready',id});assert.equal(f.sent.filter(v=>v.type==='voice.stop').length,1);
  f.engine.receive({type:'voice.final',id,text:'打开微信'});f.engine.receive({type:'result',id,ok:true});
  assert.equal(f.engine.current,null);assert.equal(f.texts[0][0],'打开微信');assert.equal(f.timers.size,0);
  assert.equal(f.sent.filter(v=>v.type==='instruction').length,0);
});
test('确认模式只请求transcribe，收到最终稿后前端不自动发指令',async()=>{
  const f=fixture();await f.engine.start('transcribe');const id=f.engine.current.id;
  f.engine.receive({type:'voice.ready',id});f.frame([1,0]);f.engine.receive({type:'voice.partial',id,text:'打开'});await f.engine.stop();
  f.engine.receive({type:'voice.final',id,text:'打开微信'});f.engine.receive({type:'result',id,ok:true,data:{decision:'transcribed'}});
  assert.equal(f.sent[0].mode,'transcribe');assert.equal(f.sent.filter(v=>v.type==='instruction'||v.type==='command').length,0);
  assert.deepEqual(f.texts.map(v=>[v[0],v[1]]),[['打开',false],['打开微信',true]]);
});
test('教室模式提示弱收音，仍送轻声转写，并等待用户确认执行',async()=>{
  const f = fixture();
  await f.engine.start('classroom');
  const id = f.engine.current.id;
  assert.deepEqual(f.sent[0],{type:'voice.start',id,mode:'transcribe'});
  f.engine.receive({type:'voice.ready',id});
  f.frame(new Uint8Array(7680).fill(1));
  assert.deepEqual(f.levels,['weak']);
  assert.ok(f.sent.some(message => message.audio?.length === 7680));
  await f.engine.stop();
  assert.deepEqual(f.sent.at(-1),{type:'voice.stop',id});
  f.engine.receive({type:'voice.final',id,text:'打开下载文件夹'});
  f.engine.receive({type:'result',id,ok:true,data:{decision:'transcribed'}});
  assert.equal(f.texts[0][0],'打开下载文件夹');
  assert.equal(f.engine.current,null);
  assert.ok(f.sent.every(message => !['instruction','command'].includes(message.type)));
});

test('教室模式在整段录音全为零时明确提示并取消，不提交转写',async()=>{
  const f = fixture({tail:[0,0]});
  await f.engine.start('classroom');
  const id = f.engine.current.id;
  f.engine.receive({type:'voice.ready',id});
  f.frame(new Uint8Array(7680));
  assert.deepEqual(f.levels,['silent']);
  await f.engine.stop();
  assert.deepEqual(f.sent.at(-1),{type:'voice.cancel',id});
  assert.equal(f.sent.some(message => message.type === 'voice.stop'),false);
  assert.match(f.ended[0][1],/没收到声音/);
  assert.equal(f.closes,1);
  assert.equal(f.timers.size,0);
});

test('在麦克风授权完成前松手，迟到的音频会关闭且不能执行',async()=>{
  let resolve;const f=fixture({capture:audio=>new Promise(r=>resolve=()=>r(audio))});
  const starting=f.engine.start('command');const id=f.engine.current.id;await f.engine.stop();resolve();await starting;
  f.engine.receive({type:'voice.ready',id});f.engine.receive({type:'voice.final',id,text:'不应执行'});
  assert.equal(f.engine.current,null);assert.equal(f.closes,1);assert.equal(f.texts.length,0);assert.deepEqual(f.sent.map(v=>v.type),['voice.start','voice.cancel']);
});
test('取消、断线和服务准备超时均不会提交stop，缓存有明确上限',async()=>{
  for(const reason of ['cancel','disconnect','timeout','capacity']){
    const f=fixture();await f.engine.start('command');const id=f.engine.current.id;
    if(reason==='cancel')f.engine.cancel();
    if(reason==='disconnect')f.engine.cancel('断线',false);
    if(reason==='timeout')[...f.timers.values()].find(t=>t.ms===16000).fn();
    if(reason==='capacity')f.frame(new Uint8Array(256002));
    f.engine.receive({type:'voice.ready',id});await f.engine.stop();
    assert.equal(f.engine.current,null);assert.equal(f.sent.some(v=>v.type==='voice.stop'),false);assert.equal(f.timers.size,0);
  }
});

test('实际录音适配器在等待尾帧时取消，会释放麦克风并结束等待',async()=>{
  const {capturePCM}=await import('../phone/voice.mjs');
  const previous={window:globalThis.window,navigator:Object.getOwnPropertyDescriptor(globalThis,'navigator'),node:globalThis.AudioWorkletNode};
  let stopped=0,closed=0;
  const track={stop(){stopped++;},addEventListener(){}};
  const connectable={connect(){},disconnect(){}};
  class Context{audioWorklet={addModule:async()=>{}};resume=async()=>{};close=async()=>{closed++;};createGain(){return {...connectable,gain:{value:1}};}createMediaStreamSource(){return {...connectable};}}
  globalThis.window={AudioContext:Context};Object.defineProperty(globalThis,'navigator',{value:{mediaDevices:{getUserMedia:async()=>({getTracks:()=>[track],getAudioTracks:()=>[track]})}},configurable:true});
  globalThis.AudioWorkletNode=class {port={postMessage(){}};connect(){}disconnect(){}};
  try{const audio=await capturePCM(()=>{},()=>{});const finishing=audio.finish();audio.cancel();await assert.rejects(finishing,/已取消/);assert.equal(stopped,1);assert.equal(closed,1);}
  finally{if(previous.window===undefined)delete globalThis.window;else globalThis.window=previous.window;if(previous.navigator)Object.defineProperty(globalThis,'navigator',previous.navigator);else delete globalThis.navigator;if(previous.node===undefined)delete globalThis.AudioWorkletNode;else globalThis.AudioWorkletNode=previous.node;}
});

test('电脑任务沿用实时语音，松手只提交一次，等待 Mac 回执时可停止',async()=>{
  const f=fixture();
  await f.engine.start('desktop');
  const id=f.engine.current.id;
  assert.deepEqual(f.sent,[{type:'voice.start',id,mode:'command',taskMode:'desktop'}]);
  f.engine.receive({type:'voice.ready',id});
  f.frame([1,0]);await f.engine.stop();await f.engine.stop();
  f.engine.receive({type:'voice.final',id,text:'在网页里搜索 GitHub Actions'});
  assert.equal(f.sent.filter(m=>m.type==='voice.stop').length,1);
  assert.equal(f.sent.filter(m=>m.type==='instruction').length,0);
  assert.equal(f.engine.current.phase,'processing');
  assert.ok([...f.timers.values()].some(t=>t.ms===210000));
  f.engine.cancel();
  assert.deepEqual(f.sent.at(-1),{type:'voice.cancel',id});
});

test('智能执行只携带自动标记，松手一次，不重复转发文字',async()=>{
  const f=fixture(); await f.engine.start('auto');
  const id=f.engine.current.id;
  assert.deepEqual(f.sent,[{type:'voice.start',id,mode:'command',taskMode:'auto'}]);
  f.engine.receive({type:'voice.ready',id});
  f.frame([1,0]); await f.engine.stop(); await f.engine.stop();
  f.engine.receive({type:'voice.final',id,text:'帮我看一下这个网页'});
  assert.equal(f.sent.filter(m=>m.type==='voice.stop').length,1);
  assert.equal(f.sent.filter(m=>m.type==='instruction').length,0);
  assert.ok([...f.timers.values()].some(t=>t.ms===225000));
});
