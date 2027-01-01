// Applies the cached appearance (localStorage picket.appearance.v1) before the bundle loads,
// so the first paint has the right colors. Keep in step with src/appearance/apply.ts and
// src/appearance/cache.ts. Without a valid entry the stylesheet's OS default applies.
(function () {
  try {
    var raw = window.localStorage.getItem('picket.appearance.v1');
    if (!raw) return;
    var c = JSON.parse(raw);
    if (!c || c.v !== 1 || !c.tokens || typeof c.tokens !== 'object') return;
    var root = document.documentElement;
    var hex = /^#[0-9a-f]{6}$/i;
    var names = ['bg', 'surface', 'raised', 'border', 'text', 'muted', 'accent', 'accent_text', 'danger', 'ok'];
    for (var i = 0; i < names.length; i++) {
      var v = c.tokens[names[i]];
      if (typeof v === 'string' && hex.test(v)) {
        root.style.setProperty('--tok-' + names[i].replace(/_/g, '-'), v);
      }
    }
    if (c.base === 'graphite' || c.base === 'amoled' || c.base === 'light') {
      root.dataset.themeBase = c.base;
      root.style.setProperty('color-scheme', c.base === 'light' ? 'light' : 'dark');
    }
    if (c.density === 'comfortable' || c.density === 'compact') {
      root.dataset.density = c.density;
    }
    if (c.layout === 'classic' || c.layout === 'workspace' || c.layout === 'wall') {
      root.dataset.layout = c.layout;
    }
    if (typeof c.scale === 'number' && c.scale >= 85 && c.scale <= 130) {
      root.style.setProperty('font-size', c.scale + '%');
    }
  } catch (e) {
    /* unreadable cache: the stylesheet default applies */
  }
})();
