export const MAC_ROWS = [
  ['escape',...Array.from({length:12},(_,i)=>`f${i+1}`)],
  ['`',...'1234567890','-','=','backspace'],
  ['tab',...'qwertyuiop','[',']','\\'],
  ['caps',...'asdfghjkl',"'",';','return'],
  ['shift',...'zxcvbnm',',','.','/','shift'],
  ['control','option','command','space','command','option','left','up','down','right'],
];
export const KEY_LABELS = {escape:'esc',tab:'⇥',backspace:'⌫',return:'↵',caps:'⇪',shift:'⇧',control:'⌃',option:'⌥',command:'⌘',space:'空格',left:'←',up:'↑',down:'↓',right:'→'};
export function keyboardAction(key, modifiers, caps = false) {
  const selected = [...modifiers];
  if (caps && /^[a-z]$/.test(key) && !selected.includes('shift')) selected.push('shift');
  return {op:'keyboard.key',key,modifiers:selected};
}

// “文字”模式保留系统输入法，只有明确发送才产生电脑输入；快捷输入由 inline-keyboard 管理。
export function bindLocalTyping({input, sendButton, clearButton, send, save = () => {}}) {
  let composing = false, busy = false;
  function update() {
    sendButton.disabled = composing || busy || !input.value;
    clearButton.disabled = composing || busy || !input.value;
    sendButton.textContent = busy ? '发送中…' : '发送文字';
  }
  function edited() {
    save(input.value); update();
  }
  input.addEventListener('compositionstart', () => { composing = true; edited(); });
  input.addEventListener('compositionend', () => { composing = false; edited(); });
  input.addEventListener('input', edited);
  async function submit() {
    if (composing || busy || !input.value) return;
    const value = input.value; busy = true; update();
    try {
      const result = await send(value);
      if (result?.ok) {
        if (input.value === value) { input.value = ''; save(''); }
      }
    } finally { busy = false; update(); }
  }
  sendButton.addEventListener('pointerdown', event => event.preventDefault());
  sendButton.onclick = submit;
  clearButton.addEventListener('pointerdown', event => event.preventDefault());
  clearButton.onclick = () => { if (!composing && !busy) { input.value = ''; edited(); } };
  update();
}
