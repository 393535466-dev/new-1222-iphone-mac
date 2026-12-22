import test from 'node:test';
import assert from 'node:assert/strict';
import {createAppIcons,APP_ICON_MAX_BYTES} from '../phone/apps.mjs';
import {validateAction} from '../phone/core.mjs';
const tick = () => new Promise(resolve => setImmediate(resolve));

test('快速翻页只加载最新一页，已加载图标复用，刷新忽略旧回执',async()=>{
  const calls=[];const icons=createAppIcons({request:ids=>new Promise(resolve=>calls.push({ids,resolve})),changed(){}});
  icons.ensure(['a','b']);icons.ensure(['c']);icons.ensure(['d']);assert.equal(calls.length,1);
  calls[0].resolve({data:{icons:[{id:'a',icon:'data:image/png;base64,YQ=='}]}});await tick();
  assert.deepEqual(calls[1].ids,['d']);calls[1].resolve({data:{icons:[]}});await tick();
  icons.ensure(['a']);assert.equal(calls.length,2);assert.equal(icons.get('a'),'data:image/png;base64,YQ==');
  icons.ensure(['new']);icons.reset();icons.ensure(['new']);
  calls[2].resolve({data:{icons:[{id:'new',icon:'data:image/png;base64,b2xk'}]}});await tick();assert.equal(icons.get('new'),undefined);
  calls[3].resolve({data:{icons:[{id:'new',icon:'data:image/png;base64,bmV3'}]}});await tick();assert.equal(icons.get('new'),'data:image/png;base64,bmV3');
});

test('图标协议限制每页九项，拒绝路径、重复ID和超大或远程图像',async()=>{
  for(const appIDs of [[],['app.a','app.a'],['/Applications/a.app'],Array.from({length:10},(_,i)=>`app.${i}`)]) assert.throws(()=>validateAction({op:'apps.icons',appIDs}));
  assert.deepEqual(validateAction({op:'apps.icons',appIDs:['com.tencent.xinWeChat']}),{op:'apps.icons',appIDs:['com.tencent.xinWeChat']});
  const icons=createAppIcons({request:async()=>({data:{icons:[{id:'a',icon:'https://example.com/icon.png'},{id:'b',icon:'data:image/png;base64,'+'a'.repeat(APP_ICON_MAX_BYTES)}]}}),changed(){}});
  icons.ensure(['a','b']);await tick();assert.equal(icons.get('a'),null);assert.equal(icons.get('b'),null);
});
