// 掌控：与浏览器和系统动作无关的边界解析。
export const NAMESPACE = 'phonemac-rebuild.v1';
export const MAX_SETTINGS_BYTES = 256 * 1024;
export const DEFAULT_SETTINGS = {
  version: 1,
  deck: [
    {label:'复制',action:{op:'system.key',name:'copy'}},
    {label:'粘贴',action:{op:'system.key',name:'paste'}},
    {label:'撤销',action:{op:'system.key',name:'undo'}},
    {label:'显示桌面',action:{op:'system.key',name:'showDesktop'}},
    {label:'下载文件夹',action:{op:'folder.open',name:'downloads'}},
    {label:'调度中心',action:{op:'system.key',name:'missionControl'}},
  ],
  keyboard: [
    {label:'全选',action:{op:'system.key',name:'selectAll'}},
    {label:'新标签页',action:{op:'system.key',name:'newTab'}},
    {label:'关闭标签页',action:{op:'system.key',name:'closeTab'}},
  ],
};
export const ACTION_OPS = new Set(['pointer.move','pointer.button','pointer.scroll','keyboard.key','keyboard.text','clipboard.get','clipboard.set','apps.list','apps.icons','apps.front','app.open','app.hide','app.quit','url.open','folder.open','volume.get','volume.set','media.key','system.key','shortcut.run','status']);
export const SYSTEM_KEYS = ['copy','paste','cut','undo','redo','selectAll','newTab','closeTab','newWindow','closeWindow','showDesktop','missionControl','lockScreen'];
export const MODIFIERS = ['command','shift','option','control'];
export const KEY_NAMES = new Set([...Array.from("abcdefghijklmnopqrstuvwxyz0123456789`-=[]\\;',./"),'return','escape','tab','space','backspace','delete','left','right','up','down','home','end','pageUp','pageDown',...Array.from({length:20},(_,index) => `f${index + 1}`)]);
export function normalizeKeyboardKey(value) {
  const key = String(value).trim().toLowerCase();
  return [...KEY_NAMES].find(candidate => candidate.toLowerCase() === key) ?? key;
}
export function normalizeWebURL(value, allowBare = false) {
  if (typeof value !== 'string' || /[\u0000-\u001f\u007f]/.test(value)) throw new Error('网页地址包含无效字符');
  let text = value.trim();
  if (allowBare && text && !/^[a-z][a-z0-9+.-]*:/i.test(text)) text = `https://${text}`;
  let url;
  try { url = new URL(text); } catch { throw new Error('请输入有效网页地址，例如 https://example.com'); }
  if (!['https:','http:'].includes(url.protocol) || !url.hostname || url.username || url.password) throw new Error('只支持不包含账号密码的 HTTP 或 HTTPS 网页地址');
  if (url.href.length > 4096) throw new Error('网页地址不能超过 4096 个字符');
  return url.href;
}
export function describeReceiptResult(result) {
  if (!result?.ok) return {status:'未完成',verification:'核验　操作未完成，请以电脑实际状态为准'};
  if (result.data?.decision === 'transcribed') return {status:'待确认',verification:'处理　仅完成语音转写，尚未执行电脑操作'};
  if (result.data?.decision === 'clarify') return {status:'需补充',verification:'处理　需要补充信息，本次尚未执行电脑动作'};
  if (result.data?.decision === 'reply') return {status:'回复',verification:'处理　本次为文字回复，没有执行电脑动作'};
  return result.verification === 'verified'
    ? {status:'已核验',verification:'核验　电脑已读回确认'}
    : {status:'未核验',verification:'核验　未核验或无法读回，按实际电脑状态确认'};
}
export function requestID() {
  return globalThis.crypto?.randomUUID?.() ?? `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
}
function exactKeys(object, keys) {
  return Object.keys(object).every(key => keys.includes(key));
}
export function validateAction(action) {
  if (!action || typeof action !== 'object' || Array.isArray(action) || !ACTION_OPS.has(action.op)) throw new Error('包含不支持的电脑操作');
  const appID = value => typeof value === 'string' && /^[A-Za-z0-9_.-]{1,255}$/.test(value);
  const number = value => typeof value === 'number' && Number.isFinite(value);
  let valid = false;
  switch (action.op) {
    case 'keyboard.text': case 'clipboard.set': valid = exactKeys(action,['op','text']) && typeof action.text === 'string' && action.text.length > 0 && action.text.length <= 12000 && !action.text.includes('\0'); break;
    case 'keyboard.key': valid = exactKeys(action,['op','key','modifiers']) && KEY_NAMES.has(action.key) && (action.modifiers === undefined || (Array.isArray(action.modifiers) && action.modifiers.length <= 4 && action.modifiers.every(v => MODIFIERS.includes(v)))); break;
    case 'system.key': valid = exactKeys(action,['op','name']) && SYSTEM_KEYS.includes(action.name); break;
    case 'media.key': valid = exactKeys(action,['op','key']) && ['playPause','next','previous'].includes(action.key); break;
    case 'folder.open': valid = exactKeys(action,['op','name']) && ['desktop','documents','downloads','home'].includes(action.name); break;
    case 'app.open': case 'app.hide': case 'app.quit': valid = exactKeys(action,['op','appID']) && appID(action.appID); break;
    case 'apps.icons': valid = exactKeys(action,['op','appIDs']) && Array.isArray(action.appIDs) && action.appIDs.length > 0 && action.appIDs.length <= 9 && action.appIDs.every(appID) && new Set(action.appIDs).size === action.appIDs.length; break;
    case 'url.open': {
      try { action = {...action,url:normalizeWebURL(action.url)}; valid = exactKeys(action,['op','url','appID']) && (action.appID === undefined || appID(action.appID)); } catch {} break;
    }
    case 'shortcut.run': valid = exactKeys(action,['op','name']) && typeof action.name === 'string' && action.name.trim().length > 0 && action.name.length <= 200 && !action.name.startsWith('-'); break;
    case 'volume.set': valid = exactKeys(action,['op','value','muted']) && ('value' in action || 'muted' in action) && (!('value' in action) || (number(action.value) && action.value >= 0 && action.value <= 1)) && (!('muted' in action) || typeof action.muted === 'boolean'); break;
    case 'pointer.move': case 'pointer.scroll': valid = exactKeys(action,['op','dx','dy']) && number(action.dx) && Math.abs(action.dx) <= 2000 && number(action.dy) && Math.abs(action.dy) <= 2000; break;
    case 'pointer.button': valid = exactKeys(action,['op','button','state']) && ['left','right'].includes(action.button) && ['down','up','click'].includes(action.state); break;
    default: valid = exactKeys(action,['op']);
  }
  if (!valid) throw new Error('操作参数不符合约定，请检查后重试');
  return structuredClone(action);
}
export function parseSettings(value) {
  if (typeof value === 'string') {
    if (new TextEncoder().encode(value).length > MAX_SETTINGS_BYTES) throw new Error('导入内容超过 256 KB');
    try { value = JSON.parse(value); } catch { throw new Error('文件不是有效的 JSON'); }
  }
  if (!value || typeof value !== 'object' || Array.isArray(value) || value.version !== 1) throw new Error('需要版本为 1 的面板配置');
  if (new TextEncoder().encode(JSON.stringify(value)).length > MAX_SETTINGS_BYTES) throw new Error('配置超过 256 KB');
  const readButtons = (buttons, name) => {
    if (!Array.isArray(buttons) || buttons.length > 80) throw new Error(`${name}最多支持 80 个按钮`);
    return buttons.map(button => {
      if (!button || typeof button.label !== 'string' || !button.label.trim() || button.label.length > 32) throw new Error('按钮名称应为 1 至 32 个字符');
      return {label:button.label.trim(),action:validateAction(button.action)};
    });
  };
  return {version:1,deck:readButtons(value.deck,'快捷面板'),keyboard:readButtons(value.keyboard,'自定义键盘')};
}
export function createMovementQueue() {
  let movement = {dx:0,dy:0}, scroll = {dx:0,dy:0};
  return {
    add(kind, dx, dy) { if (!Number.isFinite(dx) || !Number.isFinite(dy)) return; const value = kind === 'scroll' ? scroll : movement; value.dx += dx; value.dy += dy; },
    take() { const actions = []; for (const [op,value] of [['pointer.move',movement],['pointer.scroll',scroll]]) if (value.dx || value.dy) actions.push({op,...value}); movement = {dx:0,dy:0}; scroll = {dx:0,dy:0}; return actions; },
    clear() { movement = {dx:0,dy:0}; scroll = {dx:0,dy:0}; },
  };
}
export function pcm16le(samples) {
  const bytes = new ArrayBuffer(samples.length * 2), view = new DataView(bytes);
  for (let index = 0; index < samples.length; index++) { const sample = Math.max(-1,Math.min(1,samples[index])); view.setInt16(index * 2, sample < 0 ? sample * 32768 : sample * 32767, true); }
  return bytes;
}
export class StreamingResampler {
  constructor(sourceRate, targetRate = 16000) { this.step = sourceRate / targetRate; this.position = 0; this.tail = new Float32Array(0); }
  process(samples) {
    const input = new Float32Array(this.tail.length + samples.length); input.set(this.tail); input.set(samples,this.tail.length);
    const output = [];
    while (this.position + 1 < input.length) { const base = Math.floor(this.position), fraction = this.position - base; output.push(input[base] * (1 - fraction) + input[base + 1] * fraction); this.position += this.step; }
    const consumed = Math.min(Math.floor(this.position),input.length); this.tail = input.slice(consumed); this.position -= consumed;
    return new Float32Array(output);
  }
  flush() { const output = []; while (this.position < this.tail.length) { output.push(this.tail[Math.min(Math.floor(this.position),this.tail.length - 1)]); this.position += this.step; } this.tail = new Float32Array(0); this.position = 0; return new Float32Array(output); }
}
