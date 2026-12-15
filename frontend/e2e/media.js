// Media end-to-end check: live grid, recorded playback and clip export against a running stack
// whose API has the media relay configured. Usage: SV_BASE_URL=http://localhost:3000 node e2e/media.js [screenshot_dir]
const { chromium } = require('playwright');
(async () => {
  const BASE = process.env.SV_BASE_URL || 'http://localhost:3000';
  const OUT = process.argv[2] || 'e2e-screenshots';
  require('fs').mkdirSync(OUT, { recursive: true });
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  p.on('pageerror', e => errors.push('PAGEERROR ' + e.message));
  p.on('response', r => { if (r.url().includes('/api/') && r.status() >= 400) errors.push(`HTTP ${r.status()} ${r.url().replace(/token=[^&]+/, 'token=…')}`); });
  await p.goto(BASE + '/login');
  await p.fill('input[type=email], input[name=email]', 'demo.owner@storevision.local');
  await p.fill('input[type=password]', 'StoreVision-Demo-2026!');
  await p.click('button[type=submit]');
  await p.waitForURL(BASE + '/', { timeout: 15000 });

  await p.goto(BASE + '/live');
  await p.waitForTimeout(9000);
  const live = await p.$$eval('video', vs => vs.map(v => ({ t: v.currentTime, w: v.videoWidth, ready: v.readyState })));
  console.log('live videos', JSON.stringify(live));
  await p.screenshot({ path: `${OUT}/live.png` });

  await p.goto(BASE + '/playback');
  await p.waitForTimeout(3000);
  await p.click('button:has-text("Play")');
  await p.waitForTimeout(8000);
  const pb = await p.$$eval('video', vs => vs.map(v => ({ t: v.currentTime, w: v.videoWidth, ready: v.readyState, d: v.duration })));
  console.log('playback videos', JSON.stringify(pb));
  await p.screenshot({ path: `${OUT}/playback.png`, fullPage: true });
  const exp = await p.$('button:has-text("Export clip")');
  if (exp) {
    await exp.click(); await p.waitForTimeout(8000);
    console.log('after export |', ((await p.textContent('main')) || '').replace(/\s+/g, ' ').slice(-300));
    await p.screenshot({ path: `${OUT}/playback-export.png`, fullPage: true });
  } else console.log('no export button');
  console.log('errors', JSON.stringify(errors, null, 1));
  await b.close();
})();
