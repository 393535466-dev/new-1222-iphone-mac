import {createPinyinEngine} from './pinyin-engine.mjs';
let engine;
self.onmessage = async ({data}) => {
  if (!data || !Number.isInteger(data.id) || typeof data.query !== 'string') return;
  try {
    engine ??= fetch('./pinyin-data/dict.json',{cache:'no-cache'}).then(response => {
      if (!response.ok) throw new Error('无法读取本机词库');
      return response.json();
    }).then(createPinyinEngine);
    const loaded = await engine;
    self.postMessage({id:data.id,candidates:loaded.candidates(data.query)});
  } catch {
    engine = null;
    self.postMessage({id:data.id,error:'词库未加载，请点重试；已输入内容保留'});
  }
};
