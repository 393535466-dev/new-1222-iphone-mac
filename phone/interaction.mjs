// 手机手势的唯一状态来源。仅产生既有输入协议，不调用电脑或浏览器。
export function createPointerController({move, button, changed = () => {}, cursor = () => {}, speed = () => 1.5,
  now = () => performance.now(), schedule = setTimeout, cancel = clearTimeout}) {
  const points = new Map(), owners = new Map();
  let phase = 'idle', start, timer;
  const snapshot = () => ({phase, left: [...owners.values()].includes('left'), right: [...owners.values()].includes('right')});
  const update = () => changed(snapshot());
  const stopTimer = () => { cancel(timer); timer = undefined; };
  function hold(owner, name) {
    if (owners.has(owner)) return;
    const alreadyHeld = [...owners.values()].includes(name);
    owners.set(owner, name);
    if (!alreadyHeld) button('down', name);
    update();
  }
  function release(owner, emit = true) {
    const name = owners.get(owner);
    if (!name) return;
    owners.delete(owner);
    if (emit && ![...owners.values()].includes(name)) button('up', name);
    update();
  }
  function clearPad(emit = true) {
    stopTimer(); points.clear(); start = undefined; phase = 'idle';
    release('pad', emit); update();
  }
  const center = () => {
    const values = [...points.values()];
    return {x: values.reduce((sum, p) => sum + p.x, 0) / values.length,
      y: values.reduce((sum, p) => sum + p.y, 0) / values.length};
  };
  return {
    snapshot,
    down(id, x, y) {
      if (points.has(id)) return;
      points.set(id, {x, y});
      if (phase === 'waiting') return;
      if (points.size === 1) {
        start = {x, y, time: now(), distance: 0};
        cursor({x, y});
        phase = owners.size ? 'moving' : 'pending';
        if (!owners.size) timer = schedule(() => {
          if (points.size === 1 && phase === 'pending') {
            phase = 'dragging'; hold('pad', 'left'); update();
          }
        }, 450);
      } else {
        stopTimer(); release('pad');
        phase = points.size === 2 ? 'scrolling' : 'waiting';
      }
      update();
    },
    move(id, x, y) {
      if (!points.has(id)) return;
      const before = center(), old = points.get(id);
      points.set(id, {x, y});
      if (phase === 'waiting') return;
      const after = center();
      if (phase === 'scrolling') {
        move('scroll', before.x - after.x, before.y - after.y);
      } else {
        cursor({x, y});
        start.distance += Math.hypot(x - old.x, y - old.y);
        if (phase === 'pending' && start.distance >= 9) {
          stopTimer(); phase = 'moving';
          update();
        }
        // 保留原有逐帧速度手感；9px 只用于判断轻点/长按，不作为移动死区。
        move('move', (after.x - before.x) * speed(), (after.y - before.y) * speed());
      }
    },
    end(id, cancelled = false) {
      if (!points.has(id)) return;
      if (cancelled) { clearPad(); return; }
      stopTimer(); points.delete(id);
      if (phase === 'scrolling' || phase === 'waiting') {
        phase = points.size ? 'waiting' : 'idle'; update(); return;
      }
      if (phase === 'pending' && now() - start.time < 350 && !owners.size) button('click', 'left');
      clearPad();
    },
    press(id, name) { if (phase === 'pending') { stopTimer(); phase = 'moving'; } hold(`bar:${id}`, name); },
    release(id) { release(`bar:${id}`); },
    reset(emit = true) {
      clearPad(emit);
      for (const owner of [...owners.keys()]) release(owner, emit);
    },
  };
}

// 指示器是本机手势反馈，不增加网络请求，也不改变发送给 Mac 的速度。
export function padCursorPosition(point, bounds) {
  const inset = 16;
  return {x: Math.min(Math.max(inset, point.x - bounds.left), Math.max(inset, bounds.width - inset)),
    y: Math.min(Math.max(inset, point.y - bounds.top - 24), Math.max(inset, bounds.height - inset))};
}

// visualViewport 随 iPhone 软键盘和 Safari 工具栏变化；缩放时保留浏览器无障碍行为。
export function viewportFrame(viewport, fallbackHeight) {
  if (viewport && Math.abs((viewport.scale ?? 1) - 1) > 0.01) return null;
  return {height: Math.max(1, Math.round(viewport?.height ?? fallbackHeight)),
    top: Math.max(0, Math.round(viewport?.offsetTop ?? 0))};
}
