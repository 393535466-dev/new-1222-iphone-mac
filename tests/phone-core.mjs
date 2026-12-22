import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import vm from 'node:vm';
import {DEFAULT_SETTINGS,parseSettings,validateAction,createMovementQueue,StreamingResampler,pcm16le,NAMESPACE,normalizeWebURL,normalizeKeyboardKey} from '../phone/core.mjs';

test('面板和键盘配置往返保留中文与动作，不共享输入引用',() => {
  const settings = parseSettings(JSON.stringify(DEFAULT_SETTINGS));
  settings.deck[0].label = '新的按钮';
  assert.equal(DEFAULT_SETTINGS.deck[0].label,'复制');
  const custom = {version:1,deck:[{label:'输入中文',action:{op:'keyboard.text',text:'你好，世界\n第二行😀'}}],keyboard:[{label:'复制',action:{op:'keyboard.key',key:'c',modifiers:['command']}}]};
  assert.deepEqual(parseSettings(JSON.stringify(custom)),custom);
  assert.equal(NAMESPACE,'phonemac-rebuild.v1');
});

test('导入边界拒绝超大、恶意类型及未授权动作',() => {
  for (const value of ['{',null,[],{version:2,deck:[],keyboard:[]},{version:1,deck:[{label:'危险',action:{op:'shell',command:'anything'}}],keyboard:[]},{version:1,deck:[{label:'多余字段',action:{op:'system.key',name:'copy',script:'anything'}}],keyboard:[]}]) assert.throws(() => parseSettings(value));
  assert.throws(() => parseSettings(' '.repeat(256 * 1024 + 1)));
  assert.throws(() => validateAction({op:'url.open',url:'javascript:alert(1)'}));
  assert.throws(() => validateAction({op:'url.open',url:'file:///tmp/test'}));
  assert.throws(() => validateAction({op:'volume.set',value:1.01}));
  assert.deepEqual(validateAction({op:'volume.set',muted:true}),{op:'volume.set',muted:true});
  assert.throws(() => validateAction({op:'volume.set'}));
  assert.throws(() => validateAction({op:'volume.set',muted:undefined}));
  assert.equal(normalizeWebURL(' example.com/你好 world ',true),'https://example.com/%E4%BD%A0%E5%A5%BD%20world');
  assert.equal(validateAction({op:'url.open',url:'https://example.com/a b'}).url,'https://example.com/a%20b');
  assert.throws(() => normalizeWebURL('hello world',true));
  assert.throws(() => normalizeWebURL('https://user:secret@example.com'));
  assert.throws(() => normalizeWebURL('https://example.com/\nnext'));
  assert.throws(() => validateAction({op:'keyboard.text',text:'x'.repeat(12001)}));
  assert.throws(() => validateAction({op:'keyboard.text',text:'bad\0text'}));
  assert.equal(normalizeKeyboardKey('PageUp'),'pageUp');
  assert.deepEqual(validateAction({op:'keyboard.key',key:'pageUp'}),{op:'keyboard.key',key:'pageUp'});
  assert.throws(() => validateAction({op:'keyboard.key',key:'c',modifiers:['shell']}));
  assert.throws(() => validateAction({op:'pointer.move',dx:NaN,dy:0}));
  assert.throws(() => parseSettings({version:1,deck:Array.from({length:81},() => DEFAULT_SETTINGS.deck[0]),keyboard:[]}));
});

test('RAF合并独立位移与滚动；取出和断线后不保留旧动作',() => {
  const queue = createMovementQueue(); queue.add('move',1,2); queue.add('move',2,-3); queue.add('scroll',0,10); queue.add('move',NaN,2);
  assert.deepEqual(queue.take(),[{op:'pointer.move',dx:3,dy:-1},{op:'pointer.scroll',dx:0,dy:10}]); assert.deepEqual(queue.take(),[]);
  queue.add('move',30,10); queue.clear(); assert.deepEqual(queue.take(),[]);
});

test('PCM明确为16bit小端，限制采样范围',() => {
  const view = new DataView(pcm16le([-2,-1,0,.5,1,2]));
  assert.deepEqual(Array.from({length:6},(_,i) => view.getInt16(i * 2,true)),[-32768,-32768,0,16383,32767,32767]);
});

test('44100和48000Hz分块重采样保留时间轴并输出16kHz',() => {
  for (const sourceRate of [44100,48000]) {
    const samples = Float32Array.from({length:sourceRate},(_,i) => Math.sin(2 * Math.PI * 440 * i / sourceRate));
    const whole = new StreamingResampler(sourceRate); const expected = [...whole.process(samples),...whole.flush()];
    const streaming = new StreamingResampler(sourceRate), actual = [];
    for (let offset = 0; offset < samples.length; offset += 128) actual.push(...streaming.process(samples.slice(offset,offset + 128)));
    actual.push(...streaming.flush()); assert.ok(Math.abs(actual.length - 16000) <= 1);
    assert.equal(actual.length,expected.length);
    for (let index = 0; index < actual.length; index++) assert.ok(Math.abs(actual[index] - expected[index]) < 0.000001);
    assert.equal(streaming.flush().length,0);
  }
});

test('真实Worklet每帧640字节，flush先发尾帧再确认且不重复',async () => {
  let Processor; const events = [];
  class WorkletBase { constructor() { this.port = {postMessage(message) { events.push(message); }}; } }
  const source = (await fs.readFile(new URL('../phone/pcm-worklet.js',import.meta.url),'utf8')).replace(/^import[^\n]+\n/,'');
  vm.runInNewContext(source,{AudioWorkletProcessor:WorkletBase,sampleRate:48000,StreamingResampler,pcm16le,registerProcessor(name,processor) { assert.equal(name,'phone-pcm'); Processor = processor; }});
  const processor = new Processor();
  for (let i = 0; i < 14; i++) processor.process([[new Float32Array(128).fill(.25)]]);
  assert.equal(events.length,1); assert.equal(events[0].buffer.byteLength,640);
  processor.port.onmessage({data:'flush'});
  assert.deepEqual(events.map(event => event.type),['pcm','pcm','flushed']);
  assert.ok(events[1].buffer.byteLength > 0 && events[1].buffer.byteLength < 640);
  const count = events.length; processor.port.onmessage({data:'flush'}); assert.equal(events.length,count);
});

test('离线缓存仅自己的静态文件，不缓存接口和认证数据',async () => {
  const source = await fs.readFile(new URL('../phone/sw.js',import.meta.url),'utf8');
  assert.match(source,/phonemac-rebuild\.v1-static-/);
  assert.match(source,/pathname\.startsWith\('\/api\/'\)/);
  assert.match(source,/url\.origin !== self\.location\.origin/);
  assert.match(source,/!ASSETS\.includes\(url\.pathname\)/);
});
