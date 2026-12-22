import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import crypto from 'node:crypto';
import {createPinyinEngine,MAX_PINYIN_LENGTH} from '../phone/pinyin-engine.mjs';
import {createInlineKeyboard} from '../phone/inline-keyboard.mjs';
import {createPinyinClient} from '../phone/pinyin-client.mjs';
const bytes=await fs.readFile(new URL('../phone/pinyin-data/dict.json',import.meta.url));
const engine=createPinyinEngine(JSON.parse(bytes));
const tick=()=>new Promise(resolve=>setImmediate(resolve));
async function type(keyboard,value) { for(const letter of value) keyboard.key(letter);await tick(); }

test('随包真实词库校验、整词、简拼、隔音符、ü及连续拼音可选字',async()=>{
  const manifest=JSON.parse(await fs.readFile(new URL('../phone/pinyin-data/source.json',import.meta.url)));
  assert.equal(crypto.createHash('sha256').update(bytes).digest('hex'),manifest.dictionarySHA256);
  for(const [query,expected] of [['nihao','你好'],['jintian','今天'],['mingtian','明天'],['wx','微信'],['weixin','微信'],["xi'an",'西安'],['lüse','绿色'],['woxiangmingtianqubeijing','我想明天去北京']])
    assert.equal(engine.candidates(query)[0].text,expected,query);
  assert.ok(!engine.candidates("xi'an").some(item=>item.text==='先'));
  assert.deepEqual(engine.candidates('a'.repeat(MAX_PINYIN_LENGTH+1)),[]);
  assert.deepEqual(engine.candidates('<script>'),[]);
});

test('局部选词只消耗对应拼音，候选翻页、退格和光标编辑不产生电脑输入',async()=>{
  const sent=[];const keyboard=createInlineKeyboard({lookup:async q=>engine.candidates(q),send:async text=>{sent.push(text);return {ok:true};}});
  await type(keyboard,'nihaojintian');
  const prefix=keyboard.snapshot().candidates.findIndex(item=>item.text==='你好');keyboard.choose(prefix);await tick();
  assert.equal(keyboard.snapshot().text,'你好');assert.equal(keyboard.snapshot().pinyin,'jintian');
  keyboard.key('space');await tick();assert.equal(keyboard.snapshot().text,'你好今天');
  keyboard.key('left');keyboard.key('backspace');assert.equal(keyboard.snapshot().text,'你好天');
  assert.deepEqual(sent,[]);await keyboard.submit();assert.deepEqual(sent,['你好天']);
  await type(keyboard,'shi');keyboard.candidatePage(1);assert.equal(keyboard.snapshot().page,1);
  keyboard.key('backspace');await tick();assert.equal(keyboard.snapshot().page,0);assert.equal(keyboard.snapshot().pinyin,'sh');
});

test('迟到的旧候选、取消后的查询和加载失败不能错误选字或发送拼音',async()=>{
  const calls=[];const keyboard=createInlineKeyboard({lookup:q=>new Promise((resolve,reject)=>calls.push({q,resolve,reject})),send:async()=>assert.fail('No action expected')});
  keyboard.key('n');keyboard.key('i');
  calls[1].resolve([{text:'你',consume:2}]);await tick();calls[0].resolve([{text:'那',consume:1}]);await tick();
  assert.equal(keyboard.snapshot().candidates[0].text,'你');await keyboard.submit();assert.equal(keyboard.snapshot().text,'');
  keyboard.cancelComposition();assert.deepEqual(keyboard.snapshot().candidates,[]);
  keyboard.key('h');calls[2].reject(new Error('offline'));await tick();assert.ok(keyboard.snapshot().error);assert.equal(keyboard.snapshot().pinyin,'h');
  const retry=keyboard.retry();calls[3].resolve([{text:'好',consume:1}]);await retry;keyboard.choose(0);assert.equal(keyboard.snapshot().text,'好');
});

test('中英文数字符号、空格、换行、emoji退格与已有草稿保留',async()=>{
  const keyboard=createInlineKeyboard({lookup:async q=>engine.candidates(q),send:async()=>({ok:true}),initial:{text:'你好👨‍👩‍👧‍👦'}});
  keyboard.key('backspace');assert.equal(keyboard.snapshot().text,'你好');
  keyboard.key('language');keyboard.key('shift');keyboard.key('a');keyboard.key('symbols');
  keyboard.key('1');keyboard.key('@');keyboard.key('space');keyboard.key('return');
  assert.equal(keyboard.snapshot().text,'你好A1@ \n');
});

test('发送防重复，失败保留草稿，较晚回执不清空期间的新编辑',async()=>{
  const sends=[];const keyboard=createInlineKeyboard({lookup:async q=>engine.candidates(q),initial:{text:'你好'},send:text=>new Promise(resolve=>sends.push({text,resolve}))});
  let pending=keyboard.submit();await keyboard.submit();assert.equal(sends.length,1);
  sends[0].resolve({ok:false});await pending;assert.equal(keyboard.snapshot().text,'你好');
  pending=keyboard.submit();keyboard.key('language');keyboard.key('a');sends[1].resolve({ok:true});await pending;
  assert.equal(keyboard.snapshot().text,'你好a');assert.equal(sends.length,2);
});

test('词库工作线程按请求配对回执，错误释放等待并允许重试',async()=>{
  const workers=[];const client=createPinyinClient({makeWorker:()=>{const worker={requests:[],postMessage(value){this.requests.push(value);},terminate(){this.stopped=true;}};workers.push(worker);return worker;}});
  const first=client.lookup('ni'),second=client.lookup('hao');const worker=workers[0];
  worker.onmessage({data:{id:worker.requests[1].id,candidates:[{text:'好',consume:3}]}});
  worker.onmessage({data:{id:worker.requests[0].id,candidates:[{text:'你',consume:2}]}});
  assert.equal((await first)[0].text,'你');assert.equal((await second)[0].text,'好');
  const failed=client.lookup('a');const rejected=assert.rejects(failed);worker.onerror();await rejected;assert.equal(worker.stopped,true);
  const retry=client.lookup('nihao');workers[1].onmessage({data:{id:workers[1].requests[0].id,candidates:[{text:'你好',consume:5}]}});
  assert.equal((await retry)[0].text,'你好');client.close();
});
