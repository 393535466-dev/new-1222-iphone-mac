export const APP_PAGE_SIZE = 9;
export const APP_ICON_MAX_BYTES = 24 * 1024;
const validIcon = value => typeof value === 'string' && value.length <= APP_ICON_MAX_BYTES && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(value);

export function bindAppPageSwipe(grid, viewport, changePage) {
  let swipe = null;
  let suppressClick = false;
  grid.addEventListener('pointerdown', event => {
    if (!event.isPrimary) {
      if (swipe) swipe.horizontal = false;
      suppressClick = true;
      return;
    }
    suppressClick = false;
    swipe = event.pointerType === 'touch'
      ? {id:event.pointerId, x:event.clientX, y:event.clientY, horizontal:null}
      : null;
  });
  function track(event) {
    if (swipe?.id !== event.pointerId) return;
    const dx = event.clientX - swipe.x;
    const dy = event.clientY - swipe.y;
    if (swipe.horizontal === null && Math.max(Math.abs(dx), Math.abs(dy)) >= 12) {
      swipe.horizontal = Math.abs(dx) > Math.abs(dy) * 1.3;
      suppressClick = true;
    }
  }
  // The grid can redraw while icons arrive, so finish the gesture at the window.
  viewport.addEventListener('pointermove', track);
  viewport.addEventListener('pointerup', event => {
    if (swipe?.id !== event.pointerId) return;
    track(event);
    const {x, y, horizontal} = swipe;
    swipe = null;
    const dx = event.clientX - x;
    if (horizontal && Math.abs(dx) >= 48 && Math.abs(dx) > Math.abs(event.clientY - y) * 1.3) {
      changePage(dx < 0 ? 1 : -1);
    }
  });
  viewport.addEventListener('pointercancel', event => {
    if (swipe?.id !== event.pointerId) return;
    swipe = null;
    suppressClick = true;
  });
  grid.addEventListener('click', event => {
    if (!suppressClick || (!event.detail && event.pointerType !== 'touch')) return;
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);
}

// 每次只读取可见的九个图标。缓存有界；翻页合并请求；重连和刷新使旧回执失效。
export function createAppIcons({request, changed}) {
  const cache = new Map();
  let wanted = [], active = null;
  async function pump() {
    if (active) return;
    const ids = wanted.filter(id => !cache.has(id));
    if (!ids.length) return;
    const token = {}; active = token;
    try {
      const result = await request(ids);
      if (active !== token) return;
      const icons = Array.isArray(result?.data?.icons) ? result.data.icons : [];
      for (const id of ids) {
        const icon = icons.find(item => item?.id === id)?.icon;
        cache.set(id, validIcon(icon) ? icon : null);
      }
    } catch {
      if (active !== token) return;
      for (const id of ids) cache.set(id, null);
    } finally {
      if (active === token) {
        while (cache.size > 128) cache.delete(cache.keys().next().value);
        active = null; changed(); void pump();
      }
    }
  }
  return {
    get(id) { const value = cache.get(id); if (cache.has(id)) { cache.delete(id); cache.set(id, value); } return value; },
    ensure(ids) { wanted = [...new Set(ids)].slice(0, APP_PAGE_SIZE); void pump(); },
    reset() { cache.clear(); wanted = []; active = null; },
  };
}
