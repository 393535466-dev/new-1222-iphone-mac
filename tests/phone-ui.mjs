import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import vm from 'node:vm';
import * as core from '../phone/core.mjs';
import * as interaction from '../phone/interaction.mjs';
import * as voice from '../phone/voice.mjs';
import * as keyboard from '../phone/keyboard.mjs';
import * as apps from '../phone/apps.mjs';
import * as inlineKeyboard from '../phone/inline-keyboard.mjs';
import {createPinyinEngine} from '../phone/pinyin-engine.mjs';
const pinyin = createPinyinEngine(JSON.parse(await fs.readFile(new URL('../phone/pinyin-data/dict.json',import.meta.url),'utf8')));

async function loadPhone(legacy = false) {
  const html = await fs.readFile(new URL('../phone/index.html',import.meta.url),'utf8') + (legacy ? '<button data-voice-mode="desktop"></button>' : '');
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]));
  const elements = new Map(), timers = new Map(), sent = [], scrolled = []; let serial = 0;
  const element = selector => {
    if (selector.startsWith('#')) assert.ok(ids.has(selector.slice(1)),`页面缺少 ${selector}`);
    if (elements.has(selector)) return elements.get(selector);
    const classes = new Set(), handlers = new Map();
    const node = {
      value:'',hidden:false,children:[],dataset:{},blurred:0,focused:0,scrollLeft:0,clientHeight:320,
      querySelector:element,
      classList:{add(value) { classes.add(value); },remove(value) { classes.delete(value); },toggle(value,enabled) { if (enabled) classes.add(value); else classes.delete(value); }},
      append(...nodes) { this.children.push(...nodes); },replaceChildren(...nodes) { this.children = nodes; },
      get firstElementChild() { return this.children[0]; },
      addEventListener(type,callback) { if (!handlers.has(type)) handlers.set(type,[]); handlers.get(type).push(callback); },setAttribute() {},removeAttribute() {},
      dispatch(type,fields={}) { const event={preventDefault(){this.prevented=true;},...fields}; for(const callback of handlers.get(type)||[]) callback(event); return event; },
      blur() { this.blurred++; },focus() { this.focused++; },showModal() {},close() {},
      scrollIntoView(options) { scrolled.push({node:this,options}); },
    };
    elements.set(selector,node); return node;
  };
  const modes=[...html.matchAll(/data-voice-mode="([^"]+)"/g)].map(match=>{
    const node=element('voice-mode-'+match[1]);node.dataset.voiceMode=match[1];return node;
  });
  const context = {
    ...core,...interaction,...voice,...keyboard,...apps,...inlineKeyboard,
    createPinyinClient:()=>({lookup:async query=>pinyin.candidates(query)}),console,structuredClone,URL,URLSearchParams,TextEncoder,Map,Set,Date,JSON,Promise,
    document:{documentElement:{style:{setProperty(){}}},getElementById:id=>element(`#${id}`),querySelector:element,querySelectorAll(selector) { if(selector === '[data-voice-mode]')return modes;if(selector === '[data-voice-mode="thinking"]')return modes.filter(node=>node.dataset.voiceMode==='thinking');return []; },createElement(name) { return element(`generated-${name}-${serial++}`); },addEventListener() {}},
    localStorage:{getItem() { return null; },setItem() {},removeItem() {}},
    navigator:{onLine:true},location:{hash:'',protocol:'https:',host:'localhost',pathname:'/',search:''},history:{replaceState() {}},
    window:{innerHeight:750,isSecureContext:true,addEventListener() {},scrollTo() {},matchMedia() { return {matches:false}; }},
    WebSocket:{OPEN:1,CONNECTING:0},
    fetch:async () => ({ok:true,json:async () => ({speechConfigured:false})}),
    setTimeout(callback,delay) { const id = ++serial; timers.set(id,{callback,delay}); return id; },clearTimeout(id) { timers.delete(id); },
    requestAnimationFrame() {},cancelAnimationFrame() {},
  };
  const source = (await fs.readFile(new URL('../phone/app.mjs',import.meta.url),'utf8')).replace(/^import[^\n]+\n/gm,'');
  vm.runInNewContext(`${source}\nglobalThis.phone = {state,request,applyResult,runInstruction,selectPage,selectKeyboard,openPanel,closePanel,pressKey,renderApps,handleMessage,voiceEngine};`,context);
  const phone = context.phone; phone.state.connected = true; phone.state.ws = {readyState:1,send(value) { sent.push(JSON.parse(value)); }};
  return {phone,element,sent,scrolled,runScrollTimers() { for (const [id,timer] of [...timers]) if (timer.delay < 500) { timers.delete(id); timer.callback(); } }};
}

test('四板块启动不缺元素；提交收起键盘并原位更新结果，不滚动页面',async () => {
  const ui = await loadPhone();
  const background = ui.phone.request('settings.get',{},'读取设置',{silent:true});
  ui.runScrollTimers(); assert.equal(ui.scrolled.length,0); assert.equal(ui.phone.state.receipts.length,0);
  ui.phone.applyResult({type:'result',id:ui.sent.at(-1).id,ok:true,data:{settings:{}}}); await background;
  const command = ui.phone.runInstruction('打开 Safari');
  assert.equal(ui.element('#instruction').blurred,1); assert.equal(ui.phone.state.receipts.length,1);
  ui.runScrollTimers(); assert.equal(ui.scrolled.length,0); assert.match(ui.element('#latest-receipt').textContent,/等待电脑响应/);
  ui.phone.applyResult({type:'result',id:ui.sent.at(-1).id,ok:true,message:'请补充信息',data:{decision:'clarify'},verification:'unverified'});
  await command; assert.equal(ui.phone.state.receipts[0].status,'需补充');
  assert.equal(ui.element('#send-instruction').disabled,false);
});

test('演练沿用语音页，结果原位显示，手动查看详情才进入完整结果页',async()=>{
  const ui=await loadPhone();
  ui.phone.handleMessage({type:'welcome',experience:'task-preview',speechConfigured:true,apps:[],host:{name:'Mac'}});
  assert.equal(ui.phone.state.taskPreview,true);
  assert.equal(ui.element('#connection-label').textContent,'演练已连接');
  assert.match(ui.element('#voice-hint').textContent,/不操作真实电脑/);
  assert.equal(ui.element('#send-instruction').textContent,'演练');
  ui.phone.state.voiceMode='thinking';
  const task=ui.phone.runInstruction('找最新 PDF 并打开');
  const id=ui.sent.at(-1).id;
  assert.equal(ui.sent.at(-1).taskMode,'agent');
  ui.phone.handleMessage({type:'task.progress',id,stage:'planning',message:'正在根据结果选择'});
  assert.match(ui.element('#latest-receipt').textContent,/演练中/);
  const result={type:'result',id,ok:true,message:'演练完成',data:{simulated:true,decision:'completed',task:'找最新 PDF 并打开',source:'agent',
    metrics:{modelCalls:2,modelMs:2130,totalMs:2140},
    steps:[{action:{op:'files.search'},result:{ok:true,message:'找到一个示例文件',data:{files:[{name:'<img onerror=bad>.pdf'}]}}}]}};
  ui.phone.handleMessage(result);await task;
  assert.equal(ui.phone.state.panel,null);
  assert.match(ui.element('#latest-receipt').children[0].textContent,/演练完成 · 2.14 秒/);
  ui.element('#latest-receipt').onclick();
  assert.equal(ui.phone.state.panel,'receipt-dialog');
  assert.equal(ui.element('#receipt-title').textContent,'任务演练结果');
  const text=node=>[node.textContent||'',...node.children.map(text)].join(' ');
  assert.match(text(ui.element('#question-answer')),/本次为模拟操作/);
  assert.match(text(ui.element('#question-answer')),/<img onerror=bad>/);
  assert.match(text(ui.element('#question-answer')),/已演练/);
  assert.doesNotMatch(text(ui.element('#question-answer')),/已交给系统|已核验/);
});

test('演练文本任务可取消；普通连接不启用任务页面提示',async()=>{
  const ui=await loadPhone();
  ui.phone.handleMessage({type:'welcome',experience:'task-preview',apps:[],host:{name:'Mac'}});
  ui.phone.state.voiceMode='thinking';
  const task=ui.phone.runInstruction('帮我准备查资料');
  const id=ui.sent.at(-1).id;
  assert.equal(ui.element('#cancel-voice').textContent,'停止演练');
  ui.element('#cancel-voice').onclick();
  assert.deepEqual(ui.sent.at(-1),{type:'cancel',id});
  ui.phone.handleMessage({type:'result',id,ok:false,message:'已取消',data:{simulated:true,decision:'cancelled',steps:[],metrics:{modelCalls:1,modelMs:9,totalMs:10}}});
  await task;
  assert.equal(ui.element('#send-instruction').disabled,false);
  const regular=await loadPhone();
  regular.phone.handleMessage({type:'welcome',apps:[],host:{name:'真实 Mac'}});
  assert.equal(regular.phone.state.taskPreview,false);
  assert.equal(regular.element('#connection-label').textContent,'已连接');
  assert.equal(regular.element('#connection-host').textContent,'真实 Mac');
  assert.doesNotMatch(regular.element('#voice-hint').textContent,/演练/);
});

test('四项语音模式只有思考模式进入Agent，实控回执不显示演练完成',async()=>{
  const ui=await loadPhone();
  ui.phone.handleMessage({type:'welcome',experience:'task-preview',executionMode:'live',apps:[],host:{name:'Mac'}});
  const thinking=ui.element('voice-mode-thinking');
  assert.equal(thinking.hidden,false);
  thinking.onclick();
  const task=ui.phone.runInstruction('打开最新的文件');
  const request=ui.sent.at(-1);
  assert.equal(request.taskMode,'agent');
  assert.equal(thinking.disabled,true);
  assert.equal(ui.element('#connection-host').textContent,'掌控 · 实控测试');
  ui.phone.handleMessage({type:'result',id:request.id,ok:true,message:'已处理',data:{simulated:false,decision:'completed',steps:[],metrics:{modelCalls:2,modelMs:2000,totalMs:2050}}});
  await task;
  assert.match(ui.element('#latest-receipt').children[0].textContent,/任务已处理/);
  assert.doesNotMatch(ui.element('#latest-receipt').children[0].textContent,/演练/);
  for(const mode of ['command','transcribe','classroom']){
    ui.element('voice-mode-'+mode).onclick();
    const pending=ui.phone.runInstruction('打开 Safari');
    const standard=ui.sent.at(-1);
    assert.equal(standard.taskMode,undefined);
    ui.phone.handleMessage({type:'result',id:standard.id,ok:true,message:'完成',data:{}});
    await pending;
  }
  const regular=await loadPhone();
  regular.phone.handleMessage({type:'welcome',apps:[],host:{name:'Mac'}});
  assert.equal(regular.element('voice-mode-thinking').hidden,true);
});

test('思考模式简短问答原位显示，详情沿用原来的答复页',async () => {
  const ui=await loadPhone();
  ui.phone.handleMessage({type:'welcome',experience:'task-preview',executionMode:'live',apps:[],host:{name:'Mac'}});
  ui.element('voice-mode-thinking').onclick();
  const pending=ui.phone.runInstruction('Mac怎么截图？');
  const request=ui.sent.at(-1);
  assert.equal(request.taskMode,'agent');
  ui.phone.handleMessage({type:'result',id:request.id,ok:true,message:'按⇧⌘3截图。',data:{kind:'answer',question:'Mac怎么截图？',decision:'reply',simulated:false,steps:[],metrics:{modelCalls:1,totalMs:600}}});
  await pending;
  assert.equal(ui.element('#latest-receipt').textContent,'按⇧⌘3截图。');
  assert.equal(ui.phone.state.panel,null);
  ui.element('#latest-receipt').onclick();
  assert.equal(ui.element('#receipt-title').textContent,'完整答复');
  assert.equal(ui.element('#question-outcome').textContent,'掌控回答');
  assert.equal(ui.element('#question-answer').children[0].textContent,'按⇧⌘3截图。');
});

test('键盘去掉自定义入口，其他三种输入保留，历史配置数据不丢失',async () => {
  const html=await fs.readFile(new URL('../phone/index.html',import.meta.url),'utf8');
  assert.deepEqual([...html.matchAll(/data-keyboard-mode="([^"]+)"/g)].map(match=>match[1]),['mac','text','quick']);
  assert.doesNotMatch(html,/custom-keyboard|data-keyboard-panel="custom"|自定义键盘/);
  const ui=await loadPhone();
  const legacy=structuredClone(ui.phone.state.settings.keyboard);
  for(const mode of ['mac','text','quick']){
    ui.phone.selectKeyboard(mode);
    assert.equal(ui.phone.state.keyboardMode,mode);
  }
  ui.phone.selectKeyboard('custom');
  assert.equal(ui.phone.state.keyboardMode,'quick');
  assert.deepEqual(ui.phone.state.settings.keyboard,legacy);
});

test('询问与文字回复不会被标成电脑操作成功，详情明确尚未执行',() => {
  const cases = [
    [{ok:true,data:{decision:'clarify'},verification:'verified'},'需补充','尚未执行'],
    [{ok:true,data:{decision:'transcribed'},verification:'unverified'},'待确认','尚未执行'],
    [{ok:true,data:{decision:'reply'},verification:'verified'},'回复','没有执行'],
    [{ok:false,data:{decision:'clarify'}},'未完成','未完成'],
    [{ok:true,data:{},verification:'verified'},'已核验','已读回'],
    [{ok:true,data:{},verification:'unverified'},'未核验','未核验'],
  ];
  for (const [result,status,description] of cases) { const outcome = core.describeReceiptResult(result); assert.equal(outcome.status,status); assert.ok(outcome.verification.includes(description)); }
});

test('手机输入框和组合指令输入保持16px，避免Safari聚焦缩放',async () => {
  const css = await fs.readFile(new URL('../phone/style.css',import.meta.url),'utf8');
  for (const selector of ['textarea,input,select','.compose-card textarea']) {
    const rule = css.split('}').find(value => value.slice(0,value.indexOf('{')).trim() === selector);
    assert.ok(rule,selector); const size = rule.match(/font-size:(\d+)px/); assert.ok(size && Number(size[1]) >= 16,selector);
  }
});


test('正在录音或指令未回执时不能再次执行，自动语音最终稿不会重复提交',async()=>{
  const ui=await loadPhone();ui.phone.state.voice={id:'v'};await ui.phone.runInstruction('打开微信');assert.equal(ui.sent.length,0);
  ui.phone.state.voice=null;ui.phone.state.voiceSubmittedText='打开微信';await ui.phone.runInstruction('打开微信');assert.equal(ui.sent.length,0);
  ui.phone.state.voiceSubmittedText=null;const first=ui.phone.runInstruction('显示桌面');await ui.phone.runInstruction('显示桌面');assert.equal(ui.sent.length,1);
  ui.phone.applyResult({type:'result',id:ui.sent[0].id,ok:true});await first;
});

test('主页面只保留四项，辅助功能使用全屏页，页面没有原生弹窗',async()=>{
  const html=await fs.readFile(new URL('../phone/index.html',import.meta.url),'utf8');
  assert.deepEqual([...html.matchAll(/data-page="([^"]+)"/g)].map(m=>m[1]),['voice','pointer','keyboard','apps']);
  const ids=[...html.matchAll(/\bid="([^"]+)"/g)].map(m=>m[1]);assert.equal(ids.length,new Set(ids).size,'ID不得重复');assert.doesNotMatch(html,/<dialog\b/);
  const ui=await loadPhone();ui.phone.openPanel('settings-dialog');assert.equal(ui.element('.app-shell').inert,true);ui.phone.openPanel('edit-dialog');ui.phone.closePanel();assert.equal(ui.phone.state.panel,'settings-dialog');ui.phone.closePanel();assert.equal(ui.element('.app-shell').inert,false);
});

test('页面内按键输入真实词库拼音、选择中文后才允许发送，不使用可编辑输入框',async()=>{
  const ui=await loadPhone(), send=ui.element('#send-quick-text');ui.phone.selectKeyboard('quick');
  const keys=()=>ui.element('#quick-keys').children.flatMap(row=>row.children);
  for(const letter of 'nihao') keys().find(button=>button.dataset.quickKey===letter).onclick();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(ui.element('#quick-pinyin').textContent,'nihao');assert.equal(ui.sent.length,0);assert.equal(send.disabled,true);
  const candidate=ui.element('#quick-candidates').children.find(button=>button.textContent==='你好');assert.ok(candidate);candidate.onclick();
  assert.equal(ui.element('#quick-before').textContent,'你好');assert.equal(ui.sent.length,0);
  const pending=send.onclick();await send.onclick();assert.deepEqual(ui.sent[0].action,{op:'keyboard.text',text:'你好'});assert.equal(ui.sent.length,1);
  ui.phone.applyResult({type:'result',id:ui.sent[0].id,ok:true});await pending;
  assert.equal(ui.element('#quick-before').textContent,'');
  const html=await fs.readFile(new URL('../phone/index.html',import.meta.url),'utf8');
  const panel=html.split('id="quick-keyboard-panel"')[1].split('data-keyboard-panel="text"')[0];
  assert.doesNotMatch(panel,/<(?:input|textarea)\b|contenteditable/);assert.match(panel,/aria-readonly="true"/);
});

test('手机文字发送失败保留草稿；等待回执时新输入不会被清空，也不会自动重发',async()=>{
  const ui=await loadPhone(), input=ui.element('#typing'), send=ui.element('#send-text');
  input.value='保留这句';input.dispatch('input');let pending=send.onclick();
  ui.phone.applyResult({type:'result',id:ui.sent[0].id,ok:false,message:'未连接'});await pending;
  assert.equal(input.value,'保留这句');assert.equal(ui.sent.length,1);
  pending=send.onclick();input.value='下一句';input.dispatch('input');
  ui.phone.applyResult({type:'result',id:ui.sent[1].id,ok:true});await pending;
  assert.equal(input.value,'下一句');assert.equal(ui.sent.length,2);
});

test('十一项应用分为九项和两项，第二页也加载图标，搜索仍每页最多九项',async()=>{
  const ui=await loadPhone();ui.phone.state.page='apps';
  ui.phone.state.apps=Array.from({length:11},(_,i)=>({id:`app.${i}`,name:`应用${i}`,running:true}));
  ui.phone.renderApps();assert.equal(ui.element('#app-list').children.length,9);
  assert.deepEqual(ui.sent[0].action.appIDs,Array.from({length:9},(_,i)=>`app.${i}`));
  ui.phone.applyResult({type:'result',id:ui.sent[0].id,ok:true,data:{icons:[]}});
  await new Promise(resolve=>setImmediate(resolve));
  ui.element('#apps-next').onclick();assert.equal(ui.element('#app-list').children.length,2);
  assert.match(ui.element('#apps-page-label').textContent,/2 \/ 2/);
  assert.deepEqual(ui.sent.at(-1).action.appIDs,['app.9','app.10']);
  ui.phone.applyResult({type:'result',id:ui.sent.at(-1).id,ok:true,data:{icons:[]}});
  await new Promise(resolve=>setImmediate(resolve));
  ui.element('#app-search').value='应用1';ui.element('#app-search').oninput();
  assert.equal(ui.element('#app-list').children.length,2);assert.match(ui.element('#apps-page-label').textContent,/1 \/ 1/);
});

test('正式客户端通过能力声明启用思考模式，保留主机名与任务取消',async()=>{
  const ui=await loadPhone();
  ui.phone.handleMessage({type:'welcome',capabilities:{thinking:true},executionMode:'live',speechConfigured:true,apps:[],host:{name:'我的 Mac'}});
  assert.equal(ui.phone.state.taskPreview,false);
  assert.equal(ui.phone.state.thinkingAvailable,true);
  assert.equal(ui.element('#connection-host').textContent,'我的 Mac');
  assert.equal(ui.element('voice-mode-thinking').hidden,false);
  ui.element('voice-mode-thinking').onclick();
  assert.equal(ui.phone.state.voiceMode,'thinking');
  assert.match(ui.element('#voice-hint').textContent,/直接提问/);
  const task=ui.phone.runInstruction('Mac怎么截图？');
  const request=ui.sent.at(-1);
  assert.equal(request.taskMode,'agent');
  assert.equal(ui.element('#cancel-voice').textContent,'停止任务');
  ui.element('#cancel-voice').onclick();
  assert.equal(ui.sent.at(-1).type,'cancel');
  assert.equal(ui.sent.at(-1).id,request.id);
  ui.phone.handleMessage({type:'result',id:request.id,ok:false,message:'已取消',data:{decision:'cancelled',simulated:false,steps:[],metrics:{modelCalls:0,totalMs:1}}});
  await task;
  assert.equal(ui.element('#send-instruction').disabled,false);
});

test('兼容旧版电脑任务入口的确认和停止状态',async()=>{
  const ui=await loadPhone(true);
  const welcome={type:'welcome',capabilities:{thinking:true,desktop:true},executionMode:'live',speechConfigured:true,apps:[]};
  const mode=ui.element('voice-mode-desktop');
  ui.phone.handleMessage({...welcome,executionMode:'simulation'});
  assert.equal(mode.hidden,true);
  ui.phone.handleMessage(welcome);
  assert.equal(mode.hidden,false);
  assert.equal(ui.phone.state.voiceMode,'command');
  mode.onclick();
  assert.equal(ui.sent.at(-1).type,'desktop.check');
  ui.phone.handleMessage({type:'desktop.ready',ready:false,message:'请在 Mac 启动电脑任务'});
  assert.match(ui.element('#voice-hint').textContent,/启动电脑任务/);
  ui.phone.handleMessage({type:'desktop.ready',ready:true});
  assert.match(ui.element('#voice-hint').textContent,/Mac 确认/);
  assert.equal(ui.element('#send-instruction').textContent,'提交任务');
  const task=ui.phone.runInstruction('把网页放大两级');
  const request=ui.sent.at(-1);
  assert.equal(request.taskMode,'desktop');
  assert.equal(mode.disabled,true);
  ui.phone.handleMessage({type:'desktop.progress',id:request.id,stage:'pending',message:'请在 Mac 确认'});
  assert.equal(ui.element('#voice-state').textContent,'等待 Mac 确认');
  assert.equal(ui.sent.at(-1).type,'desktop.heartbeat');
  assert.equal(ui.element('#cancel-voice').textContent,'停止任务');
  ui.element('#cancel-voice').onclick();
  assert.equal(ui.sent.at(-1).type,'cancel');
  assert.equal(ui.sent.at(-1).id,request.id);
  assert.equal(ui.element('#voice-state').textContent,'正在停止任务');
  ui.phone.handleMessage({type:'result',id:request.id,ok:false,message:'已停止',data:{kind:'desktop',status:'stopped'}});
  await task;
  assert.match(ui.element('#latest-receipt').textContent,/已停止/);
  ui.phone.handleMessage({...welcome,capabilities:{thinking:true}});
  const before=ui.sent.length;
  await ui.phone.runInstruction('打开微信');
  assert.equal(ui.sent.length,before);
  ui.element('voice-mode-command').onclick();
  const fast=ui.phone.runInstruction('打开微信');
  assert.equal(ui.sent.at(-1).taskMode,undefined);
  ui.phone.handleMessage({type:'result',id:ui.sent.at(-1).id,ok:true});
  await fast;
});

test('默认入口自动接管读屏进度，结束后仍然可以快速执行，确认模式保留',async()=>{
  const ui=await loadPhone();
  ui.phone.handleMessage({type:'welcome',capabilities:{thinking:true,desktop:true,automatic:true},executionMode:'live',speechConfigured:true,apps:[]});
  assert.equal(ui.element('voice-mode-command').textContent,'立即执行');
  assert.equal(ui.element('voice-mode-desktop').onclick,undefined);
  const task=ui.phone.runInstruction('双击当前页面的文件图标');
  const {id,taskMode}=ui.sent.at(-1);
  assert.equal(taskMode,'auto');
  ui.phone.handleMessage({type:'desktop.progress',id,stage:'pending',message:'请确认'});
  assert.equal(ui.sent.at(-1).type,'desktop.heartbeat');
  assert.equal(ui.element('#voice-state').textContent,'等待 Mac 确认');
  ui.element('#cancel-voice').onclick();
  assert.equal(ui.sent.at(-1).type,'cancel');
  ui.phone.handleMessage({type:'result',id,ok:false,message:'已停止',data:{kind:'desktop',status:'stopped'}});
  await task;
  const again=ui.phone.runInstruction('打开微信');
  assert.equal(ui.sent.at(-1).taskMode,'auto');
  ui.phone.handleMessage({type:'result',id:ui.sent.at(-1).id,ok:true});
  await again;
  ui.element('voice-mode-transcribe').onclick();
  assert.equal(ui.phone.state.voiceMode,'transcribe');
});
