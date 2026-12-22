// Independently written lookup and phrase segmentation over the bundled AOSP dictionary.
export const MAX_PINYIN_LENGTH = 64;
const LIMIT = 60;
export function createPinyinEngine(data) {
  if (data?.version !== 1 || !Array.isArray(data.entries) || data.entries.length > 80000) throw new Error('词库格式不正确');
  const rows = data.entries.map(row => {
    if (!Array.isArray(row) || row.length !== 3 || typeof row[0] !== 'string' || !/^[a-z]+(?:'[a-z]+)*$/.test(row[0]) || row[0].length > 64 || typeof row[1] !== 'string' || !row[1] || row[1].length > 32 || !Number.isFinite(row[2]) || row[2] <= 0) throw new Error('词库条目不正确');
    const syllables = row[0].split("'"); let end = 0;
    return {key:syllables.join(''),text:row[1],frequency:row[2],abbr:syllables.map(s=>s[0]).join(''),boundaries:syllables.map(s => end += s.length)};
  }).sort((a,b) => b.frequency - a.frequency);
  const exact = new Map(), abbreviated = new Map();
  let totalFrequency = 0, longest = 0;
  for (const row of rows) {
    if (!exact.has(row.key)) exact.set(row.key,[]);
    exact.get(row.key).push(row);
    if (row.boundaries.length > 1) {
      if (!abbreviated.has(row.abbr)) abbreviated.set(row.abbr,[]);
      abbreviated.get(row.abbr).push(row);
    }
    longest = Math.max(longest,row.key.length); totalFrequency += row.frequency;
  }
  return {
    candidates(value) {
      if (typeof value !== 'string' || value.length > MAX_PINYIN_LENGTH) return [];
      const raw = value.toLowerCase().replaceAll('ü','v');
      if (!/^[a-z']+$/.test(raw)) return [];
      const query = raw.replaceAll("'",''); if (!query) return [];
      const separators = [], rawEnds = [0]; let letters = 0;
      for (let i=0;i<raw.length;i++) { if (raw[i] === "'") separators.push(letters); else rawEnds[++letters] = i+1; }
      const consumes = count => { let end = rawEnds[count]; while (raw[end] === "'") end++; return end; };
      const matches = (row,start=0) => separators.every(pos => pos <= start || pos >= start+row.key.length || row.boundaries.includes(pos-start));
      const result = [], seen = new Set();
      const add = (text,consume,kind='word') => {
        const id = `${text}:${consume}`;
        if (result.length >= LIMIT-1 || seen.has(id)) return;
        seen.add(id); result.push({text,consume,kind});
      };
      for (const row of exact.get(query) || []) if (matches(row)) add(row.text,raw.length);
      // A full sentence may consist of several dictionary words; favor fewer, frequent words.
      if (!result.length) {
        const best = Array(query.length+1).fill(null); best[query.length] = {cost:0,text:'',words:0};
        for (let start=query.length-1;start>=0;start--) {
          for (let end=start+1;end<=Math.min(query.length,start+longest);end++) {
            if (!best[end]) continue;
            for (const row of (exact.get(query.slice(start,end)) || []).slice(0,3)) {
              if (!matches(row,start)) continue;
              const cost = Math.log(totalFrequency/row.frequency)+2+best[end].cost;
              if (!best[start] || cost < best[start].cost) best[start] = {cost,text:row.text+best[end].text,words:best[end].words+1};
            }
          }
        }
        if (best[0]?.words > 1) add(best[0].text,raw.length,'sentence');
      }
      if (!raw.includes("'")) for (const row of abbreviated.get(query) || []) add(row.text,raw.length,'abbreviation');
      // Frequency-sorted rows provide bounded candidate output, including incomplete final syllables.
      for (const row of rows) {
        if (result.length >= 40) break;
        if (row.key !== query && row.key.startsWith(query) && matches(row)) add(row.text,raw.length,'completion');
      }
      // Selecting a prefix commits only that prefix and keeps the remaining pinyin visible.
      for (let end=query.length-1;end>0 && result.length<LIMIT-1;end--)
        for (const row of (exact.get(query.slice(0,end)) || []).slice(0,5))
          if (matches(row)) add(row.text,consumes(end),'prefix');
      result.push({text:raw,consume:raw.length,kind:'literal'});
      return result;
    },
  };
}
