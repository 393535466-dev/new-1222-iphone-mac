import test from 'node:test';
import assert from 'node:assert/strict';
import {createPointerController,viewportFrame,padCursorPosition} from '../phone/interaction.mjs';
import {keyboardAction,MAC_ROWS} from '../phone/keyboard.mjs';
import {validateAction} from '../phone/core.mjs';
function fixture() {
  const events = [], timers = new Map(); let time = 0, serial = 0;
  const controller = createPointerController({move:(...v)=>events.push(['move',...v]),button:(...v)=>events.push(['button',...v]),now:()=>time,schedule:fn=>{timers.set(++serial,fn);return serial;},cancel:id=>timers.delete(id)});
  return {controller,events,advance(ms){time+=ms;},longPress(){time+=450;for(const fn of [...timers.values()])fn();timers.clear();}};
}
test('轻点只单击一次；长按拖拽在抬手和取消时释放',()=>{
  const f=fixture(),p=f.controller;p.down(1,0,0);f.advance(100);p.end(1);p.end(1,true);
  assert.deepEqual(f.events,[['button','click','left']]);f.events.length=0;
  p.down(2,0,0);f.longPress();p.move(2,10,0);p.end(2,true);
  assert.deepEqual(f.events,[['button','down','left'],['move','move',15,0],['button','up','left']]);
});
test('双指滚动变单指后等待全部抬起，不移动鼠标或误点击',()=>{
  const f=fixture(),p=f.controller;p.down(1,0,0);p.down(2,10,0);p.move(1,0,20);p.end(1);p.move(2,50,50);p.down(3,0,0);p.move(3,10,10);p.end(2);p.end(3);
  assert.deepEqual(f.events,[['move','scroll',0,-10]]);assert.equal(p.snapshot().phase,'idle');
  p.down(4,0,0);p.move(4,10,0);p.end(4);assert.equal(f.events.at(-1)[1],'move');
});
test('左右键按住与触控板共享释放归属，切页只松开一次',()=>{
  const f=fixture(),p=f.controller;p.press(11,'left');p.down(1,0,0);p.move(1,20,0);p.end(1);p.press(12,'right');p.reset();p.release(11);p.release(12);
  assert.deepEqual(f.events,[['button','down','left'],['move','move',30,0],['button','down','right'],['button','up','left'],['button','up','right']]);
});
test('触控板长按与左键同时按住，不会提前松开同一鼠标键',()=>{
  const f=fixture(),p=f.controller;p.down(1,0,0);f.longPress();p.press(8,'left');p.end(1);assert.equal(p.snapshot().left,true);p.release(8);
  assert.deepEqual(f.events,[['button','down','left'],['button','up','left']]);
});
test('断线清空手势且不向新连接重放',()=>{
  const f=fixture(),p=f.controller;p.press(1,'left');p.down(2,0,0);p.reset(false);p.move(2,20,0);p.release(1);p.end(2);
  assert.deepEqual(f.events,[['button','down','left']]);assert.equal(p.snapshot().left,false);
});
test('所有可见键盘键都有合法动作或明确的本地模式操作',()=>{
  const local=new Set(['caps','shift','control','command','option']);
  for(const key of MAC_ROWS.flat()) if(!local.has(key)) validateAction(keyboardAction(key,new Set(),false));
  assert.deepEqual(keyboardAction('c',new Set(['command'])),{op:'keyboard.key',key:'c',modifiers:['command']});
  assert.deepEqual(keyboardAction('a',new Set(),true).modifiers,['shift']);
});
test('可视窗口跟随软键盘，用户缩放时不强制复位',()=>{
  assert.deepEqual(viewportFrame({height:450.4,offsetTop:120.2,scale:1},800),{height:450,top:120});
  assert.equal(viewportFrame({height:200,scale:2},800),null);
  assert.deepEqual(viewportFrame(null,700),{height:700,top:0});
});

test('细小移动沿用原倍率即时输出，不等待越过点击阈值才跳动',()=>{
  const f=fixture(),p=f.controller;p.down(1,0,0);p.move(1,1,0);p.move(1,2,0);p.move(1,3,0);
  assert.deepEqual(f.events,[['move','move',1.5,0],['move','move',1.5,0],['move','move',1.5,0]]);p.reset(false);
});

test('指针反馈跟随单指，双指滚动及等待抬手期间停留，取消后不跟随旧手指',()=>{
  const positions=[],moves=[];
  const p=createPointerController({move:(...value)=>moves.push(value),button(){},cursor:value=>positions.push(value)});
  p.down(1,20,40);p.move(1,25,48);
  assert.deepEqual(positions,[{x:20,y:40},{x:25,y:48}]);
  assert.deepEqual(moves,[['move',7.5,12]]);
  p.down(2,40,50);p.move(2,45,55);p.end(2);p.move(1,100,100);
  assert.equal(positions.length,2);p.end(1);
  p.down(3,60,70);p.end(3,true);p.move(3,90,90);
  assert.deepEqual(positions.at(-1),{x:60,y:70});
  assert.deepEqual(padCursorPosition({x:55,y:90},{left:10,top:20,width:200,height:300}),{x:45,y:46});
  assert.deepEqual(padCursorPosition({x:999,y:-200},{left:10,top:20,width:200,height:300}),{x:184,y:16});
});
