// Runs before the first paint so the page never flashes the wrong theme.
(() => {
  let saved = null;
  try { saved = localStorage.getItem('canli-ag-tema'); } catch { /* storage can be blocked */ }
  document.documentElement.dataset.tema = saved ?? (matchMedia('(prefers-color-scheme: light)').matches ? 'acik' : 'koyu');
})();
