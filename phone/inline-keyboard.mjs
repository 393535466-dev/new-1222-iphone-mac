import {MAX_PINYIN_LENGTH} from './pinyin-engine.mjs';
export const INLINE_ROWS = [[...'qwertyuiop'],[...'asdfghjkl'],['shift',...'zxcvbnm','backspace'],['language','symbols','space','punctuation','return']];
export const INLINE_SYMBOL_ROWS = [[...'1234567890'],['-','/',':',';','(',')','@','&','"'],["'",',','?','!','、','…','backspace'],['language','symbols','space','punctuation','return']];
const segmenter = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter('zh',{granularity:'grapheme'}) : null;
const boundaries = text => segmenter ? [...segmenter.segment(text)].map(s=>s.index).concat(text.length) : [0,...Array.from(text).map((_,i,a)=>a.slice(0,i+1).join('').length)];

// The page owns draft, caret, pinyin and candidates. No editable DOM or OS keyboard is involved.
export function createInlineKeyboard({lookup,send,save = () => {},changed = () => {},initial = {}}) {
  let text = typeof initial.text === 'string' ? initial.text.slice(0,12000) : '';
  let caret=text.length, pinyin='', language=initial.language === 'en' ? 'en' : 'zh', symbols=false, upper=false;
  let candidates=[], page=0, searching=false, error='', sending=false, revision=0, queryRevision=0, status='在上方选字，点发送输入电脑';
  const snapshot = () => ({text,caret,pinyin,language,symbols,upper,candidates:candidates.slice(),page,searching,error,sending,status});
  function update() { save({text,language}); changed(snapshot()); }
  async function search() {
    const token = ++queryRevision, query = pinyin; candidates=[];page=0;error='';searching=Boolean(query);status='在上方选字，点发送输入电脑';update();
    if (!query) return;
    try {
      const result = await lookup(query);
      if (token !== queryRevision || query !== pinyin) return;
      candidates=result.filter(item => typeof item?.text === 'string' && item.text.length > 0 && item.text.length <= 256 && Number.isInteger(item.consume) && item.consume > 0 && item.consume <= query.length).slice(0,60);
    } catch { if (token === queryRevision) error='词库未加载，点重试'; }
    finally { if (token === queryRevision) { searching=false;update(); } }
  }
  function insert(value) {
    if (text.length+value.length>12000) { status='内容较长，请先发送或清空';update();return false; }
    text=text.slice(0,caret)+value+text.slice(caret);caret+=value.length;revision++;status='在上方选字，点发送输入电脑';return true;
  }
  function choose(index) {
    const item=candidates[index]; if (searching || !item || !pinyin) return;
    if (!insert(item.text)) return;
    pinyin=pinyin.slice(item.consume).replace(/^'+/,'');void search();
  }
  function literal(value) {
    if (pinyin) { status='请先选择候选词，或删除未完成的拼音';update();return; }
    insert(value);update();
  }
  const controller = {
    snapshot,
    async prepare() { try { await lookup(''); } catch { error='词库未加载，点重试';update(); } },
    retry() { if (pinyin) return search(); error='';update();return controller.prepare(); },
    choose,
    cancelComposition() { pinyin='';void search(); },
    candidatePage(delta) { page=Math.min(Math.max(0,page+delta),Math.max(0,Math.ceil(candidates.length/5)-1));update(); },
    clear() { text='';caret=0;pinyin='';revision++;void search(); },
    key(key) {
      if (key==='backspace') {
        if (pinyin) { pinyin=pinyin.slice(0,-1);void search(); }
        else if (caret) { const before=boundaries(text.slice(0,caret));const previous=before.at(-2) ?? 0;text=text.slice(0,previous)+text.slice(caret);caret=previous;revision++;update(); }
      } else if (key==='left' || key==='right') {
        if (pinyin) return;
        const positions=boundaries(text);caret=key==='left' ? (positions.filter(i=>i<caret).at(-1) ?? 0) : (positions.find(i=>i>caret) ?? text.length);update();
      } else if (key==='shift') {
        if (pinyin) { status='先选字，再输入大写英文';update();return; }
        upper=!upper;update();
      }
      else if (key==='symbols') { symbols=!symbols;update(); }
      else if (key==='language') {
        if (pinyin) { status='先选字或删除拼音，再切换中英文';update();return; }
        language=language==='zh'?'en':'zh';upper=false;update();
      } else if (key==='space' || key==='return') {
        if (pinyin) choose(0); else literal(key==='space'?' ':'\n');
      } else if (key==='punctuation') literal(language==='zh'?'。':'.');
      else if (language==='zh' && !upper && (/^[a-z]$/i.test(key) || key==="'")) {
        if (pinyin.length>=MAX_PINYIN_LENGTH) { status='请先选词，再继续输入';update();return; }
        pinyin+=key.toLowerCase();void search();
      } else if (Array.from(key).length===1) { literal(upper?key.toUpperCase():key);if(upper){upper=false;update();} }
    },
    async submit() {
      if (sending || !text || pinyin) return;
      const value=text, version=revision;sending=true;status='发送中…';update();
      try {
        const result=await send(value);
        if (result?.ok) {
          if (revision===version) { text='';caret=0;revision++; }
          status='文字已发送，请查看电脑输入位置';
        } else status='未确认发送成功，文字已保留';
      } catch { status='连接中断，文字已保留；请先检查电脑输入情况'; }
      finally { sending=false;update(); }
    },
  };
  return controller;
}
