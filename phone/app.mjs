import {NAMESPACE,DEFAULT_SETTINGS,parseSettings,validateAction,requestID,createMovementQueue,SYSTEM_KEYS,MODIFIERS,normalizeWebURL,normalizeKeyboardKey,describeReceiptResult} from './core.mjs';
import {createPointerController,viewportFrame,padCursorPosition} from './interaction.mjs';
import {createHoldVoice,capturePCM} from './voice.mjs?v=1.4.0-1400';
import {MAC_ROWS,KEY_LABELS,keyboardAction,bindLocalTyping} from './keyboard.mjs';
import {APP_PAGE_SIZE,bindAppPageSwipe,createAppIcons} from './apps.mjs?v=1.1.0-1102';
import {createInlineKeyboard,INLINE_ROWS,INLINE_SYMBOL_ROWS} from './inline-keyboard.mjs';
import {createPinyinClient} from './pinyin-client.mjs';
const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
function readLocal(key, fallback) { try { const value = localStorage.getItem(`${NAMESPACE}.${key}`); return value === null ? fallback : JSON.parse(value); } catch { return fallback; } }
function saveLocal(key, value) { try { localStorage.setItem(`${NAMESPACE}.${key}`,JSON.stringify(value)); return true; } catch { notify('浏览器无法保存本机数据，请检查隐私模式或存储空间',true); return false; } }
function clearLocal(key) { try { localStorage.removeItem(`${NAMESPACE}.${key}`); } catch {} }
let storedSettings;
try { storedSettings = parseSettings(readLocal('settings',DEFAULT_SETTINGS)); } catch { storedSettings = structuredClone(DEFAULT_SETTINGS); }
let session = readLocal('session',null);
if (!session || typeof session.token !== 'string' || typeof session.deviceID !== 'string') session = null;
// Retain pairing on this same test origin when replacing the retired preview.
if (!session) {
  try {
    const previous = JSON.parse(localStorage.getItem('zhangkong.agent.preview.session.v1') || 'null');
    if (typeof previous?.token === 'string' && typeof previous?.deviceID === 'string') {
      session = {token:previous.token,deviceID:previous.deviceID};
      localStorage.setItem(NAMESPACE + '.session',JSON.stringify(session));
      localStorage.removeItem('zhangkong.agent.preview.session.v1');
    }
  } catch {}
}
const state = {ws:null,connected:false,paused:false,host:'你的 Mac',speechConfigured:false,apps:[],settings:storedSettings,settingsDirty:readLocal('settingsDirty',false),settingsRevision:0,pending:new Map(),receipts:[],retries:0,reconnectTimer:null,manuallyClosed:false,modifiers:new Set(),voiceMode:'command',voice:null,editingIndex:-1,page:'voice',panel:null,panelStack:[],keyboardMode:'mac',caps:false,appFilter:'all',appPage:0,instructionBusy:false,voiceSubmittedText:null};
const appIcons = createAppIcons({request: appIDs => request('command',{action:validateAction({op:'apps.icons',appIDs})},'读取应用图标',{silent:true,timeout:10000}),changed: () => { if (state.page === 'apps') renderApps(); }});
state.taskPreview = false;
state.thinkingAvailable = false;
state.desktopAvailable = false;
state.smartAvailable = false;
function smartMode() { return state.smartAvailable && state.voiceMode === 'command'; }
state.desktopIssue = null;
state.desktopProgress = null;
function desktopMode() { return state.voiceMode === 'desktop'; }
function desktopActive() { return (desktopMode() || (smartMode() && Boolean(state.desktopProgress))) && (state.instructionBusy || state.voice?.phase === 'processing'); }
function sustainDesktop(id) {
  clearTimeout(state.desktopTimer);
  if (!desktopActive() || state.desktopProgress?.id !== id || !state.connected || state.paused) return;
  try { send({type:'desktop.heartbeat',id}); }
  catch { return; }
  state.desktopTimer = setTimeout(() => sustainDesktop(id),2000);
}
function desktopGuidance() {
  if (!state.desktopAvailable) return '请重新连接支持电脑任务的 Mac，或手动切换其他模式';
  if (state.desktopProgress) return state.desktopProgress.message;
  if (state.desktopIssue && !desktopActive()) return state.desktopIssue;
  return desktopActive() ? '提交后请在 Mac 核对任务并允许' : '例如「把当前网页放大两级」· 需在 Mac 确认';
}
state.executionMode = 'simulation';
function automaticVoice(mode) { return mode === 'command' || mode === 'auto' || mode === 'thinking' || mode === 'desktop'; }
$('#instruction').value = readLocal('draft','');
$('#typing').value = readLocal('typing','');
$('#device-name').value = readLocal('deviceName','我的手机');
let noticeTimer;
function notify(message, error = false) { $('#notice').textContent = message; $('#notice').classList.remove('hidden'); $('#notice').classList.toggle('error',error); clearTimeout(noticeTimer); noticeTimer = setTimeout(() => $('#notice').classList.add('hidden'),4500); }
function connectionUI(label) {
  $('#connection-host').textContent = state.connected ? state.host : '掌控 · 你的 Mac';
  $('#connection-label').textContent = label ?? (state.paused ? '电脑已暂停' : state.connected ? '已连接' : navigator.onLine ? '未连接' : '网络已断开');
  $('#connection-button').classList.toggle('online',state.connected && !state.paused);
  $('#connection-button').classList.toggle('paused',state.paused);
  $('#connection-detail').textContent = state.connected ? `已连接「${state.host}」。操作仅发送给这台电脑。` : session ? '配对已保存。请确认电脑上的掌控应用已打开，且处于同一网络。' : '请在同一 Wi-Fi 下，扫描 Mac 菜单栏应用里的二维码，或输入配对码。';
  $('#connected-actions').classList.toggle('hidden',!session);
  $('#pair-form').classList.toggle('hidden',Boolean(session));
  if (!state.voice) { $('#voice-hint').textContent = !window.isSecureContext ? '当前是 HTTP，语音需要 HTTPS 和可信证书' : !state.connected ? '连接电脑后，允许使用麦克风' : !state.speechConfigured ? '请在 Mac 设置中配置语音服务' : state.voiceMode === 'classroom' ? '显示收音强弱，松开后先看转写' : state.voiceMode === 'transcribe' ? '松开只转写，点执行后才操作电脑' : state.thinkingAvailable && state.voiceMode === 'thinking' ? '直接提问或说出任务，松开后处理' : '按住说话，松开后自动执行'; }
  if (state.taskPreview) {
    const live = state.executionMode === 'live';
    $('#connection-host').textContent = live ? '掌控 · 实控测试' : '掌控 · Agent 演练';
    $('#connection-label').textContent = label ?? (state.connected ? (live ? '已连接' : '演练已连接') : '测试未连接');
    $('#connection-detail').textContent = live ? '这是独立的实控测试环境，操作会在这台 Mac 上实际发生。思考模式可直接提问，也支持应用、网页、文件夹、文件查找、音量、文字输入和常用快捷操作。正式版仍使用原来的链接。'
      : '这是独立测试环境。真实模型理解任务，应用和文件操作只做演练，不会操作你的电脑。正式版仍使用原来的手机链接。';
    if (!state.voice && state.connected) {
      if (!live) $('#voice-hint').textContent = state.voiceMode === 'thinking' ? '思考模式 · 分步演练，不操作真实电脑' : '演练环境 · 不操作真实电脑';
      else if (state.voiceMode === 'thinking') $('#voice-hint').textContent = '直接提问或说出任务，松开后处理';
    }
    $('#send-instruction').textContent = live ? '执行' : '演练';
  }
  if (smartMode() && !state.voice && state.connected && state.speechConfigured) {
    $('#voice-hint').textContent = state.instructionBusy ? '正在处理指令…' : '直接说任务 · 常用操作立即执行，读屏前会请你确认';
  }
  if (desktopMode() && state.connected && !state.voice) $('#voice-hint').textContent = desktopGuidance();
  $$('[data-voice-mode]').forEach(button => {
    if (button.dataset.voiceMode === 'command') button.textContent = state.smartAvailable ? '智能执行' : '立即执行';
    if (button.dataset.voiceMode === 'desktop') button.hidden = state.smartAvailable || (!state.desktopAvailable && !desktopMode());
  });
  $$('[data-voice-mode="thinking"]').forEach(button => { button.hidden = !state.thinkingAvailable; });
}
function ready() { if (!state.connected || state.ws?.readyState !== WebSocket.OPEN) throw new Error('尚未连接电脑，请先完成配对'); if (state.paused) throw new Error('电脑已暂停控制，请在 Mac 菜单栏恢复'); }
function send(message) { ready(); state.ws.send(JSON.stringify(message)); }
function receipt(id,label) {
  let item = state.receipts.find(value => value.id === id);
  if (!item) { item = {id,label,status:'等待回执',message:'已发送，等待电脑响应',time:new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'}),steps:[]}; state.receipts.unshift(item); state.receipts = state.receipts.slice(0,40); }
  return item;
}
function questionReceipt(item) {
  return typeof item?.result?.data?.question === 'string';
}
function taskReceipt(item) {
  const data = item?.result?.data;
  return data?.kind !== 'answer' && typeof data?.simulated === 'boolean' && Array.isArray(data.steps) && typeof data.metrics?.totalMs === 'number';
}
function taskStatus(data) {
  return {completed:data.simulated ? '演练完成' : '任务已处理',clarify:'需要补充',reply:'助手答复',
    failed:data.simulated ? '演练停止' : '任务停止',cancelled:'已取消'}[data.decision] || '任务结果';
}

function receiptText(tag,text,className) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.textContent = text;
  return node;
}

function renderLatestReceipt() {
  const item = state.receipts[0];
  const line = $('#latest-receipt');
  line.classList.remove('question-short','question-entry');
  line.textContent = item ? item.status + ' · ' + item.message : '准备就绪，等待你的指令';
  if (taskReceipt(item)) {
    const data = item.result.data;
    line.classList.add('question-entry');
    line.replaceChildren(receiptText('span',taskStatus(data) + ' · ' + (data.metrics.totalMs / 1000).toFixed(2) + ' 秒'),
      receiptText('span','查看步骤 ›','question-entry-link'));
    return;
  }
  if (!questionReceipt(item)) return;

  const {decision,steps} = item.result.data;
  if (item.result.data.kind === 'answer' || !Array.isArray(steps)) {
    line.textContent = item.message;
    line.classList.add('question-short');
    if (!item.message.includes('\n') && (!line.clientWidth || line.scrollWidth <= line.clientWidth)) return;
    line.classList.remove('question-short');
  }
  const operation = item.result.data.kind !== 'answer' && Array.isArray(steps);
  const status = operation ? (item.result.ok ? '已处理 ' + steps.length + ' 步' : '操作未完成')
    : decision === 'reply' ? '已回答' : item.status;
  const action = operation ? '查看操作结果' : '查看完整答复';
  line.classList.add('question-entry');
  line.replaceChildren(receiptText('span',status), receiptText('span',action + ' ›','question-entry-link'));
}

function questionStepTitle(action,index) {
  if (!action) return '第 ' + (index + 1) + ' 步';
  const appNames = {'app.open':'打开','app.hide':'隐藏','app.quit':'退出'};
  if (appNames[action.op]) {
    const app = state.apps.find(candidate => candidate.id === action.appID);
    return appNames[action.op] + (app?.name || action.appID);
  }
  if (action.op === 'volume.set') {
    if (typeof action.value === 'number') return '将音量调到 ' + Math.round(action.value * 100) + '%';
    return action.muted ? '静音' : '取消静音';
  }
  if (action.op === 'folder.open') {
    const folders = {desktop:'桌面',documents:'文稿',downloads:'下载',home:'个人'};
    return '打开' + (folders[action.name] || '') + '文件夹';
  }
  const labels = {'url.open':'打开网页','keyboard.text':'输入文字','media.key':'控制媒体'};
  return action.op === 'system.key' ? (systemNames[action.name] || '系统操作')
    : labels[action.op] || '第 ' + (index + 1) + ' 步';
}

function renderQuestionDetail(item) {
  const {question,decision,steps} = item.result.data;
  const output = $('#question-answer');
  const operation = item.result.data.kind !== 'answer' && Array.isArray(steps);
  $('#receipt-title').textContent = operation ? '操作结果' : '完整答复';
  $('#question-label').textContent = operation ? '你的指令' : '你的问题';
  $('#question-text').textContent = question || '提问';
  output.replaceChildren();
  if (!operation) {
    $('#question-outcome').textContent = decision === 'clarify' ? '请补充' : '掌控回答';
    const points = item.message.split('\n').filter(Boolean);
    if (points.length <= 1) {
      output.append(receiptText('p',item.message,'question-answer-text'));
    } else {
      const list = document.createElement('ol');
      list.className = 'question-points';
      for (const point of points) list.append(receiptText('li',point));
      output.append(list);
    }
    return;
  }
  $('#question-outcome').textContent = '已处理 ' + steps.length + ' 步';
  const notRun = (item.plan?.steps?.length ?? steps.length) - steps.length;
  if (notRun > 0) output.append(receiptText('p','还有 ' + notRun + ' 步未执行。','question-step-summary'));
  for (const [index,result] of steps.entries()) {
    const row = document.createElement('section');
    row.className = 'card question-step';
    const copy = document.createElement('div');
    const action = item.plan?.steps?.[index];
    copy.append(receiptText('h4',questionStepTitle(action,index)),receiptText('p',result.message || '已收到步骤回执。'));
    const status = !result.ok ? '未完成' : result.verification === 'verified' ? '已核验' : '已交给系统';
    const style = !result.ok ? 'failed' : result.verification === 'verified' ? 'verified' : '';
    row.append(
      receiptText('span',String(index + 1),'question-step-number'),
      copy,
      receiptText('span',status,'question-step-status ' + style)
    );
    output.append(row);
  }
}

function renderTaskDetail(item) {
  const data = item.result.data, metrics = data.metrics;
  $('#receipt-title').textContent = data.simulated ? '任务演练结果' : '思考模式结果';
  $('#question-label').textContent = '你的任务';
  $('#question-text').textContent = data.task || item.label;
  $('#question-outcome').textContent = taskStatus(data);
  const output = $('#question-answer');
  output.replaceChildren(receiptText('p',item.message,'question-answer-text'),
    receiptText('p',data.simulated ? '本次为模拟操作，电脑没有实际动作。' : '本次为实控测试，请核对电脑上的操作结果。','help'),
    receiptText('p',(data.source === 'local' ? '本地理解' : 'Agent 理解') + ' · 模型 ' + metrics.modelCalls + ' 次 · 理解 ' +
      (metrics.modelMs / 1000).toFixed(2) + ' 秒 · 总计 ' + (metrics.totalMs / 1000).toFixed(2) + ' 秒','help'));
  for (const [index,step] of data.steps.entries()) {
    const row = document.createElement('section'), copy = document.createElement('div');
    row.className = 'card question-step';
    copy.append(receiptText('h4',step.result.message || '任务步骤'));
    if (Array.isArray(step.result.data?.files)) {
      copy.append(receiptText('p',step.result.data.files.map(file => file.name).join('、') || '没有匹配项'));
    }
    const status = !step.result.ok ? '未完成' : data.simulated ? '已演练' : step.result.verification === 'verified' ? '已核验' : '已交给系统';
    row.append(receiptText('span',String(index + 1),'question-step-number'),copy,
      receiptText('span',status,'question-step-status' + (step.result.ok ? '' : ' failed')));
    output.append(row);
  }
}

function openReceipt(item) {
  const isTask = taskReceipt(item), isQuestion = questionReceipt(item) || isTask;
  $('#receipt-detail').hidden = isQuestion;
  $('#question-detail').hidden = !isQuestion;
  if (isTask) {
    renderTaskDetail(item);
  } else if (isQuestion) {
    renderQuestionDetail(item);
  } else {
    $('#receipt-title').textContent = '操作详情';
    $('#receipt-detail').textContent = [
      '操作　' + item.label,
      '状态　' + item.status,
      '说明　' + item.message,
      item.plan ? '计划　' + (item.plan.message ?? '') : '',
      ...item.steps.map(step => '第 ' + (step.index + 1) + ' 步　' + (step.result?.message ?? '收到步骤结果')),
      item.result?.timing?.totalMs !== undefined ? '总耗时　' + item.result.timing.totalMs + ' 毫秒' : '',
      item.result ? describeReceiptResult(item.result).verification : '处理　等待电脑回执',
    ].filter(Boolean).join('\n');
  }
  openPanel('receipt-dialog');
  $('#receipt-body').scrollTop = 0;
}

function renderReceipts() {
  const root = $('#receipts');
  root.replaceChildren();
  renderLatestReceipt();
  if (!state.receipts.length) {
    root.append(receiptText('div','你的每次操作，都会在这里留下回执。','empty'));
    return;
  }
  for (const item of state.receipts.slice(0,10)) {
    const button = document.createElement('button');
    button.className = 'receipt';
    const header = document.createElement('div');
    header.className = 'receipt-head';
    const label = receiptText('strong',item.label);
    const style = item.status === '已核验' ? 'verified' : item.status === '未完成' ? 'failed' : '';
    header.append(label,receiptText('span',item.status,'receipt-status ' + style));
    button.append(header,receiptText('small',item.time + ' · ' + item.message));
    button.onclick = () => openReceipt(item);
    root.append(button);
  }
}
function request(type,payload,label,{timeout = 30000,silent = false} = {}) {
  ready(); const id = requestID();
  if (!silent) { receipt(id,label); renderReceipts(); }
  return new Promise((resolve,reject) => {
    const timer = setTimeout(() => { state.pending.delete(id); const item = state.receipts.find(value => value.id === id); if (item) { item.status = '结果未知'; item.message = '未及时收到回执，不会自动重发。请先检查电脑状态。'; renderReceipts(); } reject(new Error('回执超时，执行结果未知，请先检查电脑状态')); },timeout);
    state.pending.set(id,{resolve,reject,timer,type,label,taskMode:payload.taskMode});
    try { send({type,id,...payload}); } catch (error) { clearTimeout(timer); state.pending.delete(id); reject(error); }
  });
}
function applyResult(message) {
  const pending = state.pending.get(message.id);
  const item = state.receipts.find(value => value.id === message.id);
  if (item) { item.result = message; item.status = message.data?.kind === 'desktop'
    ? ({done:'待核对',stopped:'已停止',declined:'未执行',unknown:'状态未知'}[message.data.status] || '未完成')
    : taskReceipt(item) ? taskStatus(message.data) : describeReceiptResult(message).status; item.message = message.message || (message.ok ? '电脑已接收操作' : '操作未完成'); renderReceipts(); }
  if (pending) { clearTimeout(pending.timer); state.pending.delete(message.id); if (message.ok) pending.resolve(message); else pending.reject(new Error(message.message || '电脑未能完成操作')); }
  voiceEngine.receive(message);
  if (Array.isArray(message.data?.apps)) { state.apps = message.data.apps; renderApps(); }
}
async function runAction(action,label = '电脑操作',options = {}) { try { const result = await request('command',{action:validateAction(action)},label,options); return result; } catch (error) { notify(error.message,true); return null; } }
async function runInstruction(text) {
  if (state.voice || state.instructionBusy) return;
  const value = text.trim(); if (value === state.voiceSubmittedText) return notify('这条语音已提交，请先查看操作结果；修改文字后可再次发送');
  if (!value) { notify('请先输入一句指令'); return; }
  $('#instruction').blur();
  if (desktopMode() && !state.desktopAvailable) return notify(desktopGuidance(),true);
  state.desktopProgress = null;
  state.instructionBusy = true; voiceUI();
  const thinking = state.thinkingAvailable && state.voiceMode === 'thinking';
  const payload = {text:value,context:{}};
  if (thinking) payload.taskMode = 'agent';
  if (smartMode()) payload.taskMode = 'auto';
  if (desktopMode()) payload.taskMode = 'desktop';
  try { await request('instruction',payload,value,{timeout:smartMode() ? 225000 : desktopMode() ? 210000 : thinking ? 30000 : 120000}); }
  catch (error) { notify(error.message,true); }
  finally { state.instructionBusy = false; state.desktopProgress = null; voiceUI(); }
}
function disconnectPending() {
  for (const [id,pending] of state.pending) { clearTimeout(pending.timer); pending.reject(new Error('连接中断，执行结果未知；不会自动重发')); const item = state.receipts.find(value => value.id === id); if (item) { item.status = '结果未知'; item.message = '连接中断；请先检查电脑状态，不会自动重发'; } }
  state.pending.clear(); renderReceipts();
}
function connect() {
  clearTimeout(state.reconnectTimer);
  if (!session || state.ws?.readyState === WebSocket.CONNECTING || state.ws?.readyState === WebSocket.OPEN) return;
  state.manuallyClosed = false; connectionUI('连接中…');
  const socket = new WebSocket(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/ws`); state.ws = socket;
  socket.onopen = () => { if (state.ws === socket && session) socket.send(JSON.stringify({type:'auth',token:session.token})); };
  socket.onmessage = event => { if (state.ws !== socket) return; let message; try { message = JSON.parse(event.data); } catch { notify('电脑返回了无法识别的消息',true); return; } handleMessage(message); };
  socket.onerror = () => connectionUI('连接异常');
  socket.onclose = event => {
    if (state.ws !== socket) return;
    state.connected = false; state.paused = false; state.ws = null; appIcons.reset(); movement.clear(); cancelAnimationFrame(movementRAF); movementRAF = 0; resetGesture(false); disconnectPending();
    voiceEngine.cancel('连接中断，已保留草稿；不会自动重发',false);
    if (event.code === 4003 || event.code === 4001) { session = null; clearLocal('session'); notify('配对已失效或被电脑撤销，请重新配对',true); }
    connectionUI();
    if (session && !state.manuallyClosed) { const delay = Math.min(15000,1000 * (2 ** Math.min(state.retries++,4))); state.reconnectTimer = setTimeout(connect,delay); }
  };
}
function handleMessage(message) {
  if (message.type === 'welcome') {
    if (session && message.deviceID && message.deviceID !== session.deviceID) { state.ws.close(1000,'device mismatch'); session = null; clearLocal('session'); notify('设备身份不匹配，请重新配对',true); return; }
    state.desktopAvailable = message.capabilities?.desktop === true && message.executionMode === 'live'
      && message.experience !== 'task-preview' && window.isSecureContext && location.protocol === 'https:';
    state.smartAvailable = state.desktopAvailable && message.capabilities?.automatic === true;
    if (state.smartAvailable && desktopMode()) state.voiceMode = 'command';
    state.taskPreview = message.experience === 'task-preview';
    state.thinkingAvailable = message.capabilities?.thinking === true || state.taskPreview;
    state.executionMode = message.executionMode === 'live' ? 'live' : 'simulation';
    if (!state.thinkingAvailable && state.voiceMode === 'thinking') state.voiceMode = 'command';
    state.connected = true; state.paused = Boolean(message.paused); state.retries = 0; state.host = message.host?.name || '你的 Mac'; state.speechConfigured = Boolean(message.speechConfigured); state.apps = Array.isArray(message.apps) ? message.apps : []; appIcons.reset(); connectionUI(); renderApps();
    if (message.permissions?.accessibility === false) notify(state.taskPreview && state.executionMode === 'live'
      ? '实控测试可打开应用和文件；键鼠操作仍需辅助功能权限。' : 'Mac 尚未获得辅助功能权限，请在电脑设置中授权',true);
    if (!state.paused) {
      loadSettings();
      if (desktopMode() && state.desktopAvailable) send({type:'desktop.check'});
    }
    return;
  }
  if (message.type === 'paused') { state.paused = Boolean(message.paused); connectionUI(); if (state.paused) { resetGesture(true); if (state.voice) cancelVoice('电脑已暂停，转写草稿已保留'); notify('电脑已暂停控制',true); } else loadSettings(); return; }
  if (message.type === 'result') { applyResult(message); return; }
  if (message.type === 'desktop.ready') {
    if (!desktopMode() || state.voice || state.instructionBusy) return;
    state.desktopIssue = message.ready ? null : message.message;
    voiceUI(); return;
  }
  if (message.type === 'desktop.progress') {
    if (!(['desktop','auto'].includes(state.voice?.mode) && state.voice.id === message.id)
        && !['desktop','auto'].includes(state.pending.get(message.id)?.taskMode)) return;
    if (state.desktopProgress?.stage === 'stopping') return;
    state.desktopIssue = null;
    state.desktopProgress = message;
    sustainDesktop(message.id);
    const item = receipt(message.id,'电脑任务');
    item.status = {pending:'等待确认',thinking:'分析中',acting:'执行中',question:'需要回答',stopping:'停止中'}[message.stage] || '处理中';
    item.message = message.message;
    renderReceipts(); voiceUI(); return;
  }
  if (message.type === 'task.progress' && state.thinkingAvailable) {
    const item = receipt(message.id,message.id === state.voice?.id ? '语音任务' : '思考任务');
    item.status = state.executionMode === 'live' ? '处理中' : '演练中';
    if (message.stage === 'step') { item.steps.push(message); item.message = message.result?.message || '已收到步骤回执'; }
    else if (message.message) item.message = message.message;
    renderReceipts(); return;
  }
  if (message.type === 'plan') { const item = receipt(message.id,message.id === state.voice?.id ? '语音指令' : '指令'); item.plan = message; item.message = message.message || '正在按计划操作'; item.status = message.decision === 'clarify' ? '需补充' : message.decision === 'reply' ? '回复' : '执行中'; renderReceipts(); return; }
  if (message.type === 'step') { const item = state.receipts.find(value => value.id === message.id); if (item) { item.steps.push(message); item.message = message.result?.message || '已收到步骤回执'; renderReceipts(); } return; }
  if (message.type?.startsWith('voice.')) { voiceEngine.receive(message); return; }
  if (message.type === 'error') { notify(message.message || '连接出现问题',true); }
}
async function fetchStatus() { try { const response = await fetch('/api/status',{cache:'no-store'}); if (!response.ok) return; const status = await response.json(); state.speechConfigured = Boolean(status.speechConfigured); connectionUI(); } catch { connectionUI(); } }
$('#connection-button').onclick = () => { connectionUI(); openPanel('connection-dialog'); };
$$('[data-close]').forEach(button => button.onclick = closePanel);
$('#pair-form').onsubmit = async event => {
  event.preventDefault(); const code = $('#pair-code').value.trim(), deviceName = $('#device-name').value.trim() || '我的手机'; if (!code) return;
  $('#pair-submit').disabled = true; $('#pair-message').textContent = '正在核对配对码…';
  try { const response = await fetch('/api/pair',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code,deviceName})}); const data = await response.json(); if (!response.ok || !data.token || !data.deviceID) throw new Error(data.message || '配对未成功，请使用电脑显示的新配对码'); if (state.ws) { state.manuallyClosed = true; state.ws.close(); } session = {token:data.token,deviceID:data.deviceID}; saveLocal('session',session); saveLocal('deviceName',deviceName); $('#pair-code').value = ''; $('#pair-message').textContent = '配对成功，正在连接'; closePanel(); connect(); }
  catch (error) { $('#pair-message').textContent = error instanceof TypeError ? '无法连接电脑，请确认网络和证书' : error.message; }
  finally { $('#pair-submit').disabled = false; }
};
$('#forget-device').onclick = () => { if (state.voice) cancelVoice('已移除本机配对，草稿已保留'); clearTimeout(state.reconnectTimer); state.manuallyClosed = true; state.ws?.close(1000,'forget'); session = null; clearLocal('session'); connectionUI(); $('#pair-message').textContent = '已移除本机凭证。电脑端可撤销此设备以彻底注销令牌。'; };
$('#reconnect').onclick = () => { if (state.ws) { state.ws.close(); state.ws = null; state.connected = false; disconnectPending(); } connect(); closePanel(); };
function selectPage(page) {
  if (!['voice','pointer','keyboard','apps'].includes(page)) return;
  document.activeElement?.blur(); resetGesture(true); state.modifiers.clear(); modifiersUI();
  if (state.voice) cancelVoice('已离开语音页，草稿已保留');
  state.page = page; state.panelStack = []; state.panel = null;
  $$('.utility-view').forEach(view => view.hidden = true); $('.app-shell').inert = false;
  $$('.page').forEach(view => { view.hidden = view.id !== `page-${page}`; view.classList.toggle('active',!view.hidden); });
  $$('[data-page]').forEach(button => { const active = button.dataset.page === page; button.classList.toggle('selected',active); if (active) button.setAttribute('aria-current','page'); else button.removeAttribute('aria-current'); });
  if (page === 'apps') { updateViewport(); if (state.connected) refreshApps(); }
  if (page === 'voice' && questionReceipt(state.receipts[0])) renderLatestReceipt();
}
function openPanel(id) {
  if (state.panel === id) return;
  resetGesture(true); document.activeElement?.blur();
  if (state.voice) cancelVoice('已离开语音操作，草稿已保留');
  if (state.panel) { state.panelStack.push(state.panel); document.getElementById(state.panel).hidden = true; }
  state.panel = id; document.getElementById(id).hidden = false; $('.app-shell').inert = true;
  document.getElementById(id).querySelector('[data-close]')?.focus({preventScroll:true});
}
function closePanel() {
  document.activeElement?.blur();
  if (state.panel) document.getElementById(state.panel).hidden = true;
  state.panel = state.panelStack.pop() || null;
  if (state.panel) document.getElementById(state.panel).hidden = false;
  $('.app-shell').inert = Boolean(state.panel);
}
$$('[data-page]').forEach(button => button.onclick = () => selectPage(button.dataset.page));
$('#settings-button').onclick = () => openPanel('settings-dialog');
const voicePressSound = $('#voice-press-sound');
voicePressSound.checked = readLocal('voicePressSound',false) === true;
voicePressSound.onchange = () => saveLocal('voicePressSound',voicePressSound.checked);
$('#history-button').onclick = () => openPanel('history-panel');
$('#latest-receipt').onclick = () => {
  const latest = state.receipts[0];
  if (questionReceipt(latest) || taskReceipt(latest)) openReceipt(latest);
  else openPanel('history-panel');
};
$('#files-button').onclick = () => openPanel('files-panel');
$('#instruction').addEventListener('input',() => { saveLocal('draft',$('#instruction').value); state.voiceSubmittedText = null; voiceUI(); $('#draft-label').textContent = '草稿已保存在这台手机'; });
$('#send-instruction').onclick = () => runInstruction($('#instruction').value);
$$('[data-example]').forEach(button => button.onclick = () => { $('#instruction').value = button.dataset.example; saveLocal('draft',button.dataset.example); $('#instruction').focus(); });
$('#clear-receipts').onclick = () => { state.receipts = []; renderReceipts(); };
bindLocalTyping({input:$('#typing'),sendButton:$('#send-text'),clearButton:$('#clear-typing'),
  save:value => saveLocal('typing',value),send:text => runAction({op:'keyboard.text',text},'发送文字')});
const pinyinClient = createPinyinClient(); let quickLayout = '';
const quickKeyboard = createInlineKeyboard({lookup:query=>pinyinClient.lookup(query),send:text=>runAction({op:'keyboard.text',text},'发送文字'),
  initial:{text:readLocal('quickTyping',''),language:readLocal('quickLanguage','zh')},
  save:({text,language})=>{saveLocal('quickTyping',text);saveLocal('quickLanguage',language);},changed:renderQuickKeyboard});
function renderQuickKeyboard(view) {
  $('#quick-before').textContent=view.text.slice(0,view.caret);$('#quick-after').textContent=view.text.slice(view.caret);
  $('#quick-placeholder').hidden=Boolean(view.text);$('#quick-typing').scrollTop=$('#quick-typing').scrollHeight;
  $('#quick-pinyin').textContent=view.pinyin || (view.language==='zh'?'中文拼音 · v 代表 ü':'英文输入');
  $('#quick-cancel-pinyin').disabled=!view.pinyin;$('#quick-retry').hidden=!view.error;
  $('#quick-typing-status').textContent=view.status;
  $('#send-quick-text').disabled=!view.text || Boolean(view.pinyin) || view.sending;
  $('#send-quick-text').textContent=view.sending?'发送中…':'发送文字';
  $('#clear-quick-typing').disabled=!view.text && !view.pinyin;
  $('#quick-caret-left').disabled=Boolean(view.pinyin) || !view.caret;
  $('#quick-caret-right').disabled=Boolean(view.pinyin) || view.caret===view.text.length;
  const candidates=$('#quick-candidates');candidates.replaceChildren();
  if (!view.candidates.length) {
    const hint=document.createElement('span');hint.className='candidate-hint';hint.textContent=view.error || (view.searching?'正在查找候选词…':view.language==='zh'?'输入拼音，在这里点选中文':'直接输入英文、数字与符号');candidates.append(hint);
  }
  view.candidates.slice(view.page*5,view.page*5+5).forEach((candidate,index)=>{
    const button=document.createElement('button');button.className='candidate-key';button.textContent=candidate.text;
    button.setAttribute('aria-label',candidate.kind==='literal'?`使用拼音原文 ${candidate.text}`:`选择 ${candidate.text}`);
    if(candidate.kind==='literal') button.classList.add('literal');
    button.onclick=()=>quickKeyboard.choose(view.page*5+index);candidates.append(button);
  });
  $('#quick-candidate-prev').disabled=!view.page;
  $('#quick-candidate-next').disabled=(view.page+1)*5>=view.candidates.length;
  const layout=`${view.symbols}:${view.upper}:${view.language}`;
  if(layout!==quickLayout) {
    quickLayout=layout;const root=$('#quick-keys');root.replaceChildren();
    for(const keys of view.symbols?INLINE_SYMBOL_ROWS:INLINE_ROWS) {
      const row=document.createElement('div');row.className='key-row';
      for(const key of keys) {
        const button=document.createElement('button');button.className=`key ${key==='space'?'space':['shift','backspace','return','language','symbols'].includes(key)?'wide':''}`;
        button.dataset.quickKey=key;
        button.textContent=({language:view.language==='zh'?'中/英':'英/中',symbols:view.symbols?'ABC':'123',space:view.language==='zh'?'空格 / 选字':'空格',punctuation:view.language==='zh'?'。':'.',shift:'⇧',backspace:'⌫',return:'↵'}[key] || (view.upper?key.toUpperCase():key));
        button.setAttribute('aria-label',({language:'切换中文与英文',symbols:'切换数字符号',space:'空格或选择第一个候选词',shift:'切换大小写',backspace:'删除一个字或拼音字母',return:'选字或换行'}[key] || button.textContent));
        button.classList.toggle('selected',key==='shift' && view.upper);
        button.onclick=()=>quickKeyboard.key(key);row.append(button);
      }root.append(row);
    }
  }
}
$('#send-quick-text').onclick=()=>quickKeyboard.submit();$('#clear-quick-typing').onclick=()=>quickKeyboard.clear();
$('#quick-retry').onclick=()=>quickKeyboard.retry();$('#quick-cancel-pinyin').onclick=()=>quickKeyboard.cancelComposition();
$('#quick-caret-left').onclick=()=>quickKeyboard.key('left');$('#quick-caret-right').onclick=()=>quickKeyboard.key('right');
$('#quick-candidate-prev').onclick=()=>quickKeyboard.candidatePage(-1);$('#quick-candidate-next').onclick=()=>quickKeyboard.candidatePage(1);
$('#quick-keyboard-panel').addEventListener('contextmenu',event=>event.preventDefault());
$('#quick-keyboard-panel').addEventListener('keydown',event=>{
  if(event.metaKey || event.ctrlKey || event.altKey || event.isComposing || event.keyCode===229) return;
  if(event.key==='Enter' && event.target?.closest?.('.candidate-key,#send-quick-text')) return;
  const key=({Backspace:'backspace',ArrowLeft:'left',ArrowRight:'right',Enter:'return',' ':'space'}[event.key] || (/^[a-z0-9',.?!;:/@&()"-]$/i.test(event.key)?event.key:null));
  if(key) {event.preventDefault();quickKeyboard.key(key);}
  if(event.key==='Escape') {event.preventDefault();quickKeyboard.cancelComposition();}
});
renderQuickKeyboard(quickKeyboard.snapshot());
function modifiersUI() {
  $$('[data-mod]').forEach(button => { const selected = state.modifiers.has(button.dataset.mod); button.classList.toggle('selected',selected); button.setAttribute('aria-pressed',String(selected)); });
  $$('[data-letter]').forEach(button => { button.textContent = button.dataset.letter.toUpperCase(); });
}
function toggleModifier(modifier) {
  state.modifiers.has(modifier) ? state.modifiers.delete(modifier) : state.modifiers.add(modifier); modifiersUI();
}
function pressKey(key) {
  if (['command','shift','option','control'].includes(key)) return toggleModifier(key);
  if (key === 'caps') { state.caps = !state.caps; renderKeyboards(); return; }
  try { send({type:'input',action:validateAction(keyboardAction(key,state.modifiers,state.caps))}); }
  catch (error) { notify(error.message,true); }
}
function renderKeyboards() {
    const root = $('#mac-keys'); root.replaceChildren();
    MAC_ROWS.forEach((keys,index) => {
      const row = document.createElement('div'); row.className = `key-row ${index === 0 ? 'function-row' : ''}`;
      keys.forEach(key => {
        const button = document.createElement('button'); button.className = `key ${['space'].includes(key) ? 'space' : ['shift','return','tab','caps','backspace','text'].includes(key) ? 'wide' : ''}`;
        button.textContent = KEY_LABELS[key] || (state.caps && /^[a-z]$/.test(key) ? key.toUpperCase() : key);
        button.setAttribute('aria-label',({escape:'退出',tab:'制表键',backspace:'删除',return:'回车',caps:'大写切换',shift:'Shift',control:'Control',option:'Option',command:'Command',left:'向左',right:'向右',up:'向上',down:'向下'}[key] || button.textContent));
        if (['command','shift','option','control'].includes(key)) button.dataset.mod = key;
        if (key === 'caps') button.classList.toggle('selected',state.caps);
        if (/^[a-z]$/.test(key)) button.dataset.letter = key;
        button.onclick = () => pressKey(key); row.append(button);
      }); root.append(row);
    });
  modifiersUI();
}
function selectKeyboard(mode) {
  if (!['mac','text','quick'].includes(mode)) return;
  resetGesture(true); document.activeElement?.blur(); state.modifiers.clear(); modifiersUI(); state.keyboardMode = mode;
  $$('[data-keyboard-panel]').forEach(panel => panel.hidden = panel.dataset.keyboardPanel !== mode);
  $$('[data-keyboard-mode]').forEach(button => { const selected = button.dataset.keyboardMode === mode; button.classList.toggle('selected',selected); button.setAttribute('aria-pressed',String(selected)); });
  if (mode === 'quick') { $('#quick-typing').focus({preventScroll:true});void quickKeyboard.prepare(); }
}
$$('[data-keyboard-mode]').forEach(button => button.onclick = () => selectKeyboard(button.dataset.keyboardMode));
$$('[data-system]').forEach(button => button.onclick = () => runAction({op:'system.key',name:button.dataset.system},button.textContent));
$$('[data-folder]').forEach(button => button.onclick = () => runAction({op:'folder.open',name:button.dataset.folder},`打开${button.textContent}`));
$('#open-url').onclick = () => { try { const url = normalizeWebURL($('#url-input').value,true); runAction({op:'url.open',url},'打开网页'); } catch (error) { notify(error.message,true); } };
function renderApps() {
  const root = $('#app-list'), query = $('#app-search').value.trim().toLocaleLowerCase(); root.replaceChildren();
  const apps = state.apps.filter(app => typeof app.id === 'string' && typeof app.name === 'string' && (state.appFilter !== 'running' || app.running) && (!query || app.name.toLocaleLowerCase().includes(query)));
  const front = state.apps.find(app => app.active); $('#front-app').textContent = front ? `当前应用 · ${front.name}` : state.connected ? '点应用打开 · 点更多查看隐藏或退出' : '连接后读取电脑上的应用';
  const pages = Math.max(1,Math.ceil(apps.length / APP_PAGE_SIZE)); state.appPage = Math.min(state.appPage,pages - 1);
  $('#apps-page-label').textContent = `${state.appPage + 1} / ${pages} · ${apps.length} 个应用`;
  $('#apps-prev').disabled = state.appPage === 0; $('#apps-next').disabled = state.appPage === pages - 1;
  if (!apps.length) { const empty = document.createElement('div'); empty.className = 'empty'; empty.textContent = query ? '没有匹配的应用' : state.appFilter === 'running' ? '没有运行中的应用' : '连接电脑后，点击刷新'; root.append(empty); }
  const visible = apps.slice(state.appPage * APP_PAGE_SIZE,(state.appPage + 1) * APP_PAGE_SIZE);
  for (const app of visible) {
    const row = document.createElement('div'); row.className = `app-item ${app.active ? 'active' : ''}`;
    const open = document.createElement('button'); open.className = 'app-open'; open.setAttribute('aria-label',`打开${app.name}`);
    const initial = document.createElement('span'); initial.className = 'app-initial';
    const image = document.createElement('img'); image.src = appIcons.get(app.id) || '/app-placeholder.svg'; image.alt = ''; image.width = 40; image.height = 40;
    image.onerror = () => { image.onerror = null; image.src = '/app-placeholder.svg'; };
    initial.classList.add('has-icon'); initial.append(image);
    const name = document.createElement('strong'); name.textContent = app.name; open.append(initial,name); open.onclick = () => appAction(app,'app.open','打开');
    const foot = document.createElement('div'); foot.className = 'app-foot'; const status = document.createElement('span'); status.textContent = app.active ? '前台' : app.running ? '运行中' : '未运行';
    const more = document.createElement('button'); more.textContent = '···'; more.setAttribute('aria-label',`${app.name}的更多操作`); more.onclick = () => showApp(app); foot.append(status,more); row.append(open,foot); root.append(row);
  }
  if (state.page === 'apps' && state.connected && !state.paused) appIcons.ensure(visible.map(app => app.id));
}
async function appAction(app,op,label) {
  const result = await runAction({op,appID:app.id},`${label}${app.name}`);
  if (result) { if (state.panel === 'app-dialog') closePanel(); refreshApps(); }
}
function showApp(app) {
  $('#app-dialog-title').textContent = app.name; $('#app-dialog-status').textContent = app.running ? '退出前，请先保存电脑里正在编辑的内容。' : '此应用当前未运行。';
  const root = $('#app-dialog-actions'); root.replaceChildren();
  for (const [op,label] of [['app.open','打开'],...(app.running ? [['app.hide','隐藏'],['app.quit','退出应用']] : [])]) {
    const button = document.createElement('button'); button.className = op === 'app.quit' ? 'secondary danger' : 'secondary'; button.textContent = label;
    button.onclick = () => { if (op === 'app.quit' && button.dataset.confirm !== 'yes') { button.dataset.confirm = 'yes'; button.textContent = '确认退出应用'; return; } appAction(app,op,label); }; root.append(button);
  } openPanel('app-dialog');
}
async function refreshApps() { appIcons.reset(); await runAction({op:'apps.list'},'刷新应用列表',{silent:true}); }
$('#refresh-apps').onclick = refreshApps;
$('#app-search').oninput = () => { state.appPage = 0; renderApps(); };
$$('[data-app-filter]').forEach(button => button.onclick = () => { state.appFilter = button.dataset.appFilter; state.appPage = 0; $$('[data-app-filter]').forEach(item => { const selected = item === button; item.classList.toggle('selected',selected); item.setAttribute('aria-pressed',String(selected)); }); renderApps(); });
function changeAppPage(direction) {
  const control = $(direction < 0 ? '#apps-prev' : '#apps-next');
  if (state.page !== 'apps' || state.panel || control.disabled) return;
  state.appPage += direction;
  renderApps();
}
$('#apps-prev').onclick = () => changeAppPage(-1);
$('#apps-next').onclick = () => changeAppPage(1);
bindAppPageSwipe($('#app-list'),window,changeAppPage);
// 每帧只发送合并后的指针位移；断线直接丢弃，永不重放。
const movement = createMovementQueue(); let movementRAF = 0;
function flushMovement() { movementRAF = 0; const actions = movement.take(); if (!state.connected || state.paused) return; for (const action of actions) { try { send({type:'input',action}); } catch {} } }
function queueMovement(kind,dx,dy) { if (!state.connected || state.paused) return; movement.add(kind,dx,dy); if (!movementRAF) movementRAF = requestAnimationFrame(flushMovement); }
function pointerButton(stateValue,button = 'left') { if (movementRAF) { cancelAnimationFrame(movementRAF); flushMovement(); } try { send({type:'input',action:{op:'pointer.button',button,state:stateValue}}); } catch (error) { notify(error.message,true); } }
let activePad = null, padBounds = null;
const pointer = createPointerController({move:queueMovement,button:pointerButton,speed:() => Number($('#pointer-speed').value),cursor:point => {
  if (!activePad || !padBounds) return;
  const position = padCursorPosition(point,padBounds);
  activePad.style.setProperty('--cursor-x',`${position.x}px`); activePad.style.setProperty('--cursor-y',`${position.y}px`);
},changed:snapshot => {
  $$('[data-pad]').forEach(pad => { pad.classList.toggle('dragging',snapshot.phase === 'dragging' || snapshot.left); pad.querySelector('.pad-state').textContent = ({idle:'单指移动 · 双指滚动',pending:'轻点单击 · 长按拖拽',moving:snapshot.left ? '拖拽中 · 松开左键结束' : '移动鼠标',dragging:'拖拽中 · 抬手松开',scrolling:'双指滚动',waiting:'抬起所有手指，再开始移动'}[snapshot.phase]); });
  $$('[data-mouse]').forEach(button => { button.classList.toggle('held',snapshot[button.dataset.mouse]); button.setAttribute('aria-pressed',String(snapshot[button.dataset.mouse])); });
}});
function resetGesture(release) {
  movement.clear(); cancelAnimationFrame(movementRAF); movementRAF = 0;
  pointer.reset(release && state.connected && !state.paused);
  activePad = null; padBounds = null;
}
$$('[data-pad]').forEach(pad => {
  pad.addEventListener('contextmenu',event => event.preventDefault());
  pad.addEventListener('pointerdown',event => {
    if (event.target.closest('[data-scroll]')) return;
    event.preventDefault(); try { ready(); } catch (error) { notify(error.message,true); return; }
    activePad = pad; padBounds = pad.getBoundingClientRect();
    pad.setPointerCapture(event.pointerId); pointer.down(event.pointerId,event.clientX,event.clientY);
  });
  pad.addEventListener('pointermove',event => { event.preventDefault(); pointer.move(event.pointerId,event.clientX,event.clientY); });
  pad.addEventListener('pointerup',event => { event.preventDefault(); pointer.end(event.pointerId); });
  for (const type of ['pointercancel','lostpointercapture']) pad.addEventListener(type,event => pointer.end(event.pointerId,true));
});
$$('[data-mouse]').forEach(button => {
  button.addEventListener('contextmenu',event => event.preventDefault());
  button.addEventListener('pointerdown',event => { event.preventDefault(); try { ready(); } catch (error) { notify(error.message,true); return; } button.setPointerCapture(event.pointerId); pointer.press(event.pointerId,button.dataset.mouse); });
  for (const type of ['pointerup','pointercancel','lostpointercapture']) button.addEventListener(type,event => { event.preventDefault(); pointer.release(event.pointerId); });
  button.onclick = event => { if (event.detail === 0) pointerButton('click',button.dataset.mouse); };
});
$$('[data-scroll]').forEach(button => button.onclick = () => queueMovement('scroll',0,Number(button.dataset.scroll)));
const savedSpeed = Number(readLocal('pointerSpeed',1.5));
$('#pointer-speed').value = Number.isFinite(savedSpeed) ? Math.min(3,Math.max(.5,savedSpeed)) : 1.5;
function speedUI() { $('#pointer-speed-value').textContent = `${Number($('#pointer-speed').value).toFixed(1)}×`; }
speedUI(); $('#pointer-speed').oninput = speedUI;
$('#pointer-speed').onchange = () => saveLocal('pointerSpeed',Number($('#pointer-speed').value));
$('#release-input').onclick = () => { resetGesture(true); state.modifiers.clear(); state.caps = false; renderKeyboards(); notify('已松开本手机的鼠标与组合键'); };
document.addEventListener('visibilitychange',() => { if (document.hidden) { resetGesture(true); state.modifiers.clear(); modifiersUI(); cancelVoice('页面进入后台，录音已取消，草稿已保留'); } });
// 面板结构仅由手机管理，服务只保存此设备的 JSON。
function renderButtons() {
  const strip = $('#pointer-shortcuts'); const scroll = strip.scrollLeft; strip.replaceChildren();
  for (const [key,label] of [['escape','esc'],['tab','⇥'],['control','⌃'],['option','⌥'],['shift','⇧'],['command','⌘']]) {
    const button = document.createElement('button'); button.textContent = label;
    button.setAttribute('aria-label',key); if (MODIFIERS.includes(key)) button.dataset.mod = key;
    button.onclick = () => pressKey(key); strip.append(button);
  }
  const keyboard = document.createElement('button'); keyboard.textContent = '⌨'; keyboard.setAttribute('aria-label','切换到键盘'); keyboard.onclick = () => selectPage('keyboard'); strip.append(keyboard);
  const divider = document.createElement('span'); divider.className = 'shortcut-divider'; strip.append(divider);
  for (const item of state.settings.deck) { const button = document.createElement('button'); button.textContent = item.label; button.onclick = () => runAction(item.action,item.label); strip.append(button); }
  const edit = document.createElement('button'); edit.textContent = '＋ 编辑'; edit.onclick = () => editButtons('deck'); strip.append(edit); strip.scrollLeft = scroll;
  modifiersUI();
}
function persistSettings() { state.settingsRevision++; saveLocal('settings',state.settings); state.settingsDirty = true; saveLocal('settingsDirty',true); $('#settings-status').textContent = '已保存在这台手机'; renderButtons(); }
let settingsSyncTask = Promise.resolve();
function syncSettings() {
  settingsSyncTask = settingsSyncTask.then(async () => {
    const revision = state.settingsRevision, settings = structuredClone(state.settings);
    try { await request('settings.put',{settings},'保存快捷配置',{silent:true}); if (revision === state.settingsRevision) { state.settingsDirty = false; saveLocal('settingsDirty',false); $('#settings-status').textContent = '已同步到电脑（仅当前设备）'; } }
    catch (error) { $('#settings-status').textContent = '本机已保存，电脑同步未完成'; notify(error.message,true); }
  });
  return settingsSyncTask;
}
async function loadSettings() { if (state.settingsDirty) return syncSettings(); const revision = state.settingsRevision; try { const response = await request('settings.get',{},'读取快捷配置',{silent:true}); const data = response.data?.settings; if (revision === state.settingsRevision && !state.settingsDirty && data && Object.keys(data).length) { state.settings = parseSettings(data); saveLocal('settings',state.settings); renderButtons(); } } catch (error) { notify(`面板读取失败：${error.message}`,true); } }
$('#sync-settings').onclick = syncSettings;
$('#export-settings').onclick = () => { const url = URL.createObjectURL(new Blob([JSON.stringify(state.settings,null,2)],{type:'application/json'})); const link = document.createElement('a'); link.href = url; link.download = '掌控-面板配置.json'; link.click(); setTimeout(() => URL.revokeObjectURL(url),30000); notify('配置已导出；如未下载，请检查浏览器下载列表'); };
$('#import-settings').onclick = () => $('#settings-file').click();
$('#settings-file').onchange = async event => { const file = event.target.files?.[0]; if (!file) return; try { if (file.size > 256 * 1024) throw new Error('导入文件不能超过 256 KB'); const settings = parseSettings(await file.text()); if (!window.confirm(`导入 ${settings.deck.length} 个触控板快捷按钮？这会替换本机快捷栏。`)) return; state.settings = {...state.settings,deck:settings.deck}; persistSettings(); if (state.connected) syncSettings(); notify('配置已导入'); } catch (error) { notify(error.message,true); } finally { event.target.value = ''; } };
const systemNames = {copy:'复制',paste:'粘贴',cut:'剪切',undo:'撤销',redo:'重做',selectAll:'全选',newTab:'新标签页',closeTab:'关闭标签页',newWindow:'新窗口',closeWindow:'关闭窗口',showDesktop:'显示桌面',missionControl:'调度中心',lockScreen:'锁定屏幕'};
function inputField(label,id,tag = 'input') { const wrapper = document.createElement('div'), title = document.createElement('label'), field = document.createElement(tag); title.textContent = label; title.htmlFor = id; field.id = id; wrapper.append(title,field); $('#button-fields').append(wrapper); return field; }
function addOptions(select,options) { for (const [value,label] of options) { const option = document.createElement('option'); option.value = value; option.textContent = label; select.append(option); } }
function renderFields(action = null) {
  $('#button-fields').replaceChildren(); const kind = $('#button-kind').value;
  if (kind === 'system') { const select = inputField('快捷操作','edit-system','select'); addOptions(select,SYSTEM_KEYS.map(key => [key,systemNames[key]])); if (action?.name) select.value = action.name; }
  if (kind === 'keyboard') { const key = inputField('按键（如 c、return、escape）','edit-key'); key.value = action?.key || ''; const wrapper = document.createElement('div'); wrapper.className = 'field-modifiers'; for (const modifier of MODIFIERS) { const label = document.createElement('label'), checkbox = document.createElement('input'); checkbox.type = 'checkbox'; checkbox.value = modifier; checkbox.checked = action?.modifiers?.includes(modifier) || false; label.append(checkbox,document.createTextNode({command:'⌘',shift:'⇧',option:'⌥',control:'⌃'}[modifier])); wrapper.append(label); } $('#button-fields').append(wrapper); }
  if (kind === 'text') { const field = inputField('原样输入内容','edit-text','textarea'); field.value = action?.text || ''; }
  if (kind === 'url') { const field = inputField('网页地址（https:// 开头）','edit-url'); field.type = 'url'; field.value = action?.url || ''; }
  if (kind === 'folder') { const select = inputField('文件夹','edit-folder','select'); addOptions(select,[['desktop','桌面'],['documents','文稿'],['downloads','下载'],['home','个人目录']]); if (action?.name) select.value = action.name; }
  if (kind === 'app') { const select = inputField('应用','edit-app','select'); addOptions(select,state.apps.map(app => [app.id,app.name])); if (action?.appID) { if (!state.apps.some(app => app.id === action.appID)) addOptions(select,[[action.appID,action.appID]]); select.value = action.appID; } if (!select.options.length) addOptions(select,[['','请先连接电脑并刷新应用']]); }
  if (kind === 'shortcut') { const field = inputField('Mac「快捷指令」中的完整名称','edit-shortcut'); field.value = action?.name || ''; }
}
function resetButtonEditor() { state.editingIndex = -1; $('#button-label').value = ''; $('#button-kind').value = 'system'; $('#save-button').textContent = '添加按钮'; $('#cancel-edit-button').classList.add('hidden'); renderFields(); }
function renderEditor() {
  const root = $('#edit-list'); root.replaceChildren(); const items = state.settings.deck;
  items.forEach((item,index) => { const row = document.createElement('div'); row.className = 'edit-row'; const title = document.createElement('span'); title.textContent = item.label; row.append(title); for (const [label,handler,disabled] of [['↑',() => { [items[index - 1],items[index]] = [items[index],items[index - 1]]; persistSettings(); resetButtonEditor(); renderEditor(); },index === 0],['编辑',() => { state.editingIndex = index; $('#button-label').value = item.label; const op = item.action.op; $('#button-kind').value = op === 'system.key' ? 'system' : op === 'keyboard.key' ? 'keyboard' : op === 'keyboard.text' ? 'text' : op === 'url.open' ? 'url' : op === 'folder.open' ? 'folder' : op === 'app.open' ? 'app' : op === 'shortcut.run' ? 'shortcut' : ''; if (!$('#button-kind').value) return notify('此导入按钮可删除或通过 JSON 修改'); renderFields(item.action); $('#save-button').textContent = '保存修改'; $('#cancel-edit-button').classList.remove('hidden'); $('#button-label').focus(); },false],['删除',() => { items.splice(index,1); persistSettings(); resetButtonEditor(); renderEditor(); },false]]) { const button = document.createElement('button'); button.textContent = label; button.type = 'button'; button.disabled = disabled; button.onclick = handler; row.append(button); } root.append(row); });
}
function editButtons() { $('#edit-title').textContent = '编辑触控板快捷栏'; resetButtonEditor(); renderEditor(); openPanel('edit-dialog'); }
$$('[data-edit]').forEach(button => button.onclick = () => editButtons(button.dataset.edit));
$('#button-kind').onchange = () => renderFields(); $('#cancel-edit-button').onclick = resetButtonEditor;
$('#button-form').onsubmit = event => {
  event.preventDefault(); try {
    const kind = $('#button-kind').value; let action;
    if (kind === 'system') action = {op:'system.key',name:$('#edit-system').value};
    if (kind === 'keyboard') action = {op:'keyboard.key',key:normalizeKeyboardKey($('#edit-key').value),modifiers:[...$('#button-fields').querySelectorAll('input:checked')].map(input => input.value)};
    if (kind === 'text') action = {op:'keyboard.text',text:$('#edit-text').value};
    if (kind === 'url') action = {op:'url.open',url:normalizeWebURL($('#edit-url').value,true)};
    if (kind === 'folder') action = {op:'folder.open',name:$('#edit-folder').value};
    if (kind === 'app') action = {op:'app.open',appID:$('#edit-app').value};
    if (kind === 'shortcut') action = {op:'shortcut.run',name:$('#edit-shortcut').value.trim()};
    const button = {label:$('#button-label').value.trim(),action:validateAction(action)}, next = structuredClone(state.settings); if (state.editingIndex >= 0) next.deck[state.editingIndex] = button; else next.deck.push(button); state.settings = parseSettings(next); persistSettings(); renderEditor(); resetButtonEditor(); if (state.connected) syncSettings();
  } catch (error) { notify(error.message,true); }
};
// 语音手势负责开始/松开；引擎负责 PCM 顺序、尾帧和一次最终结果。
const classroomSignalHint = {
  silent:'暂未收到声音 · 等显示“正在听”后说话',
  weak:'声音偏弱，可以靠近一点',
  present:'已收到声音 · 说完再松开',
};
function voiceUI() {
  const voice = state.voice, phase = voice?.phase;
  const desktopBusy = desktopActive();
  const thinkingBusy = (smartMode() || (state.thinkingAvailable && state.voiceMode === 'thinking')) && state.instructionBusy;
  $('#record').classList.toggle('recording',phase === 'recording'); $('#record').classList.toggle('waiting',Boolean(voice) && phase !== 'recording');
  $('#record').disabled = state.instructionBusy || phase === 'stopping' || phase === 'processing';
  $('#cancel-voice').classList.toggle('hidden',!voice && !thinkingBusy && !desktopBusy);
  $('#cancel-voice').classList.toggle('desktop-stop',desktopBusy);
  $('#cancel-voice').textContent = desktopBusy ? '停止任务' : thinkingBusy ? (state.executionMode === 'live' ? '停止任务' : '停止演练') : '取消本次语音';
  $('#instruction').readOnly = Boolean(voice);
  $('#instruction').placeholder = desktopMode() ? '说出或输入要在当前屏幕上完成的任务' : '说话时，文字会实时出现在这里；也可以直接输入指令';
  if (!state.taskPreview) $('#send-instruction').textContent = desktopMode() ? '提交任务' : '执行';
  $('#send-instruction').disabled = Boolean(voice) || state.instructionBusy || Boolean(state.voiceSubmittedText && $('#instruction').value.trim() === state.voiceSubmittedText);
  $$('[data-voice-mode]').forEach(button => { const selected = button.dataset.voiceMode === state.voiceMode; button.classList.toggle('selected',selected); button.setAttribute('aria-pressed',String(selected)); button.disabled = Boolean(voice) || state.instructionBusy; });
  $('#voice-state').textContent = phase === 'opening' ? '正在准备麦克风，请继续按住' : phase === 'recording' ? '正在听，松开结束' : phase === 'stopping' ? '正在收齐录音…' : phase === 'processing' ? (automaticVoice(voice.mode) ? (state.taskPreview && state.executionMode !== 'live' ? '正在理解并演练…' : '正在理解并执行…') : '正在完成转写…') : thinkingBusy ? (state.executionMode === 'live' ? '正在理解并执行…' : '正在理解并演练…') : '按住说话';
  if (!voice) {
    connectionUI();
  } else if (phase === 'recording') {
    $('#voice-hint').textContent = voice.mode === 'classroom'
      ? (classroomSignalHint[voice.signal?.level] || '正在检查收音 · 说完再松开')
      : '上滑移出按钮可取消 · 最长 60 秒';
  } else {
    $('#voice-hint').textContent = automaticVoice(voice.mode)
      ? '松开后自动执行，不需要再次点击' : '这次只转写，等待你确认后再执行';
  }
  if (smartMode() && voice && phase !== 'recording') {
    $('#voice-hint').textContent = '自动判断操作方式 · 读屏前会请你确认';
  }
  if (desktopBusy) {
    $('#voice-state').textContent = {pending:'等待 Mac 确认',thinking:'正在看屏幕',acting:'正在操作 Mac',running:'任务进行中',question:'请在 Mac 回答',stopping:'正在停止任务'}[state.desktopProgress?.stage] || '正在提交任务';
    $('#voice-hint').textContent = desktopGuidance();
  } else if (desktopMode() && voice && phase !== 'recording') {
    $('#voice-hint').textContent = '松开后提交，在 Mac 确认后才会操作';
  }
  if (state.taskPreview && state.executionMode !== 'live' && voice && phase !== 'recording') $('#voice-hint').textContent = '任务演练 · 不会操作真实电脑';
}
const voiceEngine = createHoldVoice({
  send, sendAudio:frame => { ready(); if (state.ws.bufferedAmount > 1024 * 1024) throw new Error('网络发送过慢，录音已取消'); state.ws.send(frame); },
  capture:(onFrame,onError) => capturePCM(onFrame,onError,{pressSound:voicePressSound.checked}),id:requestID,
  onSignal:level => {
    if (state.voice?.phase === 'recording') $('#voice-hint').textContent = classroomSignalHint[level];
  },
  changed:voice => { state.voice = voice; voiceUI(); },
  started:voice => { state.voiceSubmittedText = null; receipt(voice.id,voice.mode === 'auto' ? '智能执行' : voice.mode === 'desktop' ? '电脑任务' : voice.mode === 'thinking' ? '思考模式' : voice.mode === 'command' ? '语音指令' : '语音转写'); renderReceipts(); },
  transcript:(text,final,voice) => {
    $('#instruction').value = text; saveLocal('draft',text);
    if (final && automaticVoice(voice.mode)) state.voiceSubmittedText = text.trim();
    $('#draft-label').textContent = final ? automaticVoice(voice.mode) ? '语音已提交，请查看操作结果' : '转写完成，可修改后点执行' : '正在实时转写…';
  },
  ended:(voice,error) => {
    state.desktopProgress = null;
    if (['auto','desktop'].includes(voice.mode) && ['busy','offline','model_offline','permissions','incompatible'].includes(voice.result?.data?.status)) {
      state.voiceSubmittedText = null;
      $('#draft-label').textContent = '任务未启动，准备好后可重新提交';
    }
    if (error) { const item = receipt(voice.id,'语音'); if (!voice.result) { item.status = voice.stopSent ? '结果未知' : '已取消'; item.message = error; } notify(error,true); }
    renderReceipts();
  },
});
function cancelVoice(reason) { voiceEngine.cancel(reason); }
function beginVoice() {
  try {
    ready(); if (!window.isSecureContext) throw new Error('语音需要 HTTPS，请使用电脑提供的安全连接');
    if (!navigator.mediaDevices?.getUserMedia || !window.AudioWorkletNode) throw new Error('请使用支持麦克风录音的新版 Safari');
    if (!state.speechConfigured) throw new Error('请先在 Mac 设置中配置语音服务');
    if (desktopMode() && !state.desktopAvailable) throw new Error(desktopGuidance());
    if (state.voiceMode === 'thinking' && !state.thinkingAvailable) throw new Error('当前连接还未开启思考模式，请更新电脑客户端');
    $('#instruction').blur(); voiceEngine.start(smartMode() ? 'auto' : state.voiceMode);
  } catch (error) { notify(error.message,true); }
}
let voicePointer = null, voiceOutside = false;
const record = $('#record');
record.addEventListener('contextmenu',event => event.preventDefault());
record.addEventListener('pointerdown',event => {
  event.preventDefault(); if (voicePointer !== null || state.voice || state.instructionBusy || event.button > 0) return;
  voicePointer = event.pointerId; voiceOutside = false; record.setPointerCapture(event.pointerId); beginVoice();
});
record.addEventListener('pointermove',event => {
  if (voicePointer !== event.pointerId) return;
  const bounds = record.getBoundingClientRect(); voiceOutside = event.clientY < bounds.top - 30 || event.clientY > bounds.bottom + 50 || event.clientX < bounds.left - 50 || event.clientX > bounds.right + 50;
  if (state.voice?.phase === 'recording') $('#voice-state').textContent = voiceOutside ? '松开取消' : '正在听，松开结束';
});
function releaseVoicePointer(event,cancelled = false) {
  if (voicePointer !== event.pointerId) return;
  event.preventDefault(); voicePointer = null;
  if (cancelled || voiceOutside) cancelVoice('已取消，文字草稿已保留'); else voiceEngine.stop();
}
record.addEventListener('pointerup',event => releaseVoicePointer(event));
record.addEventListener('pointercancel',event => releaseVoicePointer(event,true));
record.addEventListener('lostpointercapture',event => releaseVoicePointer(event,true));
record.addEventListener('keydown',event => { if ([' ','Enter'].includes(event.key) && !event.repeat) { event.preventDefault(); beginVoice(); } });
record.addEventListener('keyup',event => { if ([' ','Enter'].includes(event.key)) { event.preventDefault(); voiceEngine.stop(); } });
record.addEventListener('blur',() => { if (state.voice?.phase === 'recording' || state.voice?.phase === 'opening') cancelVoice('录音已取消，草稿已保留'); });
function cancelThinkingTask() {
  if (!state.thinkingAvailable && !desktopMode()) return;
  for (const [id,pending] of state.pending) {
    if (pending.type === 'instruction') { try { send({type:'cancel',id}); } catch {} }
  }
}
$('#cancel-voice').onclick = () => {
  if (desktopActive()) {
    try {
      if (state.voice) send({type:'voice.cancel',id:state.voice.id});
      else cancelThinkingTask();
      state.desktopProgress = {stage:'stopping',message:'已请求停止，等待 Mac 回执'};
      voiceUI();
    } catch { notify('连接不稳定，请在 Mac 查看并停止任务',true); }
    return;
  }
  cancelThinkingTask(); cancelVoice('已取消，尚未执行的操作不会继续');
};
$$('[data-voice-mode]').forEach(button => button.onclick = () => {
  const mode = button.dataset.voiceMode;
  if (state.voice || state.instructionBusy || (mode === 'thinking' && !state.thinkingAvailable)
      || (mode === 'desktop' && !state.desktopAvailable)) return;
  state.voiceMode = mode;
  state.desktopIssue = null;
  if (!desktopMode()) saveLocal('voiceMode',mode);
  else if (state.connected && !state.paused) send({type:'desktop.check'});
  voiceUI();
});
// Respect an explicit review-before-execution preference. The prior thinking
// shortcut now has a unified default and is still available on demand.
const savedVoiceMode = readLocal('voiceMode','command');
state.voiceMode = ['command','transcribe','classroom'].includes(savedVoiceMode) ? savedVoiceMode : 'command';
function updateViewport() {
  const frame = viewportFrame(window.visualViewport,window.innerHeight);
  if (!frame) return;
  if (state.page === 'voice' && !state.panel && questionReceipt(state.receipts[0])) renderLatestReceipt();
  document.documentElement.style.setProperty('--app-height',`${frame.height}px`); document.documentElement.style.setProperty('--app-top',`${frame.top}px`);
}
window.visualViewport?.addEventListener('resize',updateViewport); window.visualViewport?.addEventListener('scroll',updateViewport); window.addEventListener('resize',updateViewport);
window.addEventListener('online',() => { fetchStatus(); if (session) connect(); }); window.addEventListener('offline',() => connectionUI());
window.addEventListener('pagehide',() => { cancelThinkingTask(); resetGesture(true); if (state.voice) cancelVoice('页面已离开，草稿已保留'); });
renderButtons(); renderKeyboards(); renderApps(); voiceUI(); updateViewport(); fetchStatus();
const code = new URLSearchParams(location.hash.replace(/^#/, '')).get('pair');
if (code) { history.replaceState(null,'',location.pathname + location.search); if (session) { $('#pair-message').textContent = '当前已有配对。若要重新配对，请先移除本机配对。'; } else $('#pair-code').value = code; openPanel('connection-dialog'); }
if (session) connect(); else if (!code) setTimeout(() => { if (!session) openPanel('connection-dialog'); },500);
if ('serviceWorker' in navigator && window.isSecureContext) navigator.serviceWorker.register('/sw.js',{scope:'/'}).catch(() => { /* 离线缓存不可用时，在线功能仍可继续。 */ });
