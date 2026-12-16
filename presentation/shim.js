// Stands in for the Tauri bridge so the real UI runs in a browser against the demo server.
(() => {
  const handlers = {};
  const es = new EventSource('/events');
  es.onmessage = (m) => { const d = JSON.parse(m.data); (handlers[d.event] || []).forEach((f) => f({ payload: d.payload })); };
  window.__TAURI__ = {
    core: {
      invoke: async (cmd, a = {}) => {
        if (cmd === 'engine' || cmd === 'start_job') {
          const r = await fetch(cmd === 'engine' ? '/engine' : '/start_job', { method: 'POST', body: JSON.stringify(a) });
          const j = await r.json(); if (!r.ok) throw j; return j;
        }
        if (cmd === 'has_api_key') return false;
        return null;
      },
      convertFileSrc: (p) => '/file?p=' + encodeURIComponent(p),
    },
    event: { listen: async (name, f) => { (handlers[name] ||= []).push(f); return () => {}; } },
  };
})();
