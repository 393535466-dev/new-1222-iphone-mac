export function createPinyinClient({makeWorker = () => new Worker(new URL('./pinyin-worker.mjs',import.meta.url),{type:'module'}),timeout = 10000} = {}) {
  let worker, serial = 0; const pending = new Map();
  function fail() {
    worker?.terminate(); worker = null;
    for (const item of pending.values()) { clearTimeout(item.timer); item.reject(new Error('词库加载失败，请重试')); }
    pending.clear();
  }
  return {
    lookup(query) {
      if (!worker) {
        worker = makeWorker();
        worker.onmessage = ({data}) => {
          const item = pending.get(data?.id); if (!item) return;
          pending.delete(data.id); clearTimeout(item.timer);
          if (data.error || !Array.isArray(data.candidates)) item.reject(new Error(data.error || '词库返回格式错误'));
          else item.resolve(data.candidates);
        };
        worker.onerror = fail;
      }
      if (pending.size >= 64) return Promise.reject(new Error('正在处理输入，请稍候'));
      return new Promise((resolve,reject) => {
        const id = ++serial;
        pending.set(id,{resolve,reject,timer:setTimeout(fail,timeout)});
        try { worker.postMessage({id,query}); }
        catch { fail(); }
      });
    },
    close:fail,
  };
}
