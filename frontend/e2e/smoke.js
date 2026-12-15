// End-to-end smoke test against a running stack with demo data.
// Usage: SV_BASE_URL=http://localhost:3000 node e2e/smoke.js [screenshot_dir]   (needs `playwright` + Chromium)
const { chromium } = require('playwright');
(async () => {
  const BASE = process.env.SV_BASE_URL || 'http://localhost:3000';
  const OUT = process.argv[2] || 'e2e-screenshots';
  require('fs').mkdirSync(OUT, { recursive: true });
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1440, height: 900 } });
  const errors = [];
  p.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
  p.on('pageerror', e => errors.push('PAGEERROR ' + e.message));
  p.on('response', r => { if (r.url().includes('/api/') && r.status() >= 400) errors.push(`HTTP ${r.status()} ${r.url()}`); });
  await p.goto(BASE + '/login');
  await p.fill('input[type=email], input[name=email]', 'demo.owner@storevision.local');
  await p.fill('input[type=password]', 'StoreVision-Demo-2026!');
  await p.click('button[type=submit]');
  await p.waitForURL(BASE + '/', { timeout: 15000 });
  await p.waitForTimeout(2500);
  await p.screenshot({ path: `${OUT}/overview.png`, fullPage: true });
  for (const path of ['/transactions', '/exceptions', '/exceptions/rules', '/integrations', '/locations', '/reports', '/alerts', '/settings', '/live', '/investigations', '/analytics', '/playback']) {
    await p.goto(BASE + path);
    await p.waitForTimeout(2000);
    await p.screenshot({ path: `${OUT}/${path.replace(/\//g, '_')}.png`, fullPage: false });
    const txt = (await p.textContent('main').catch(() => '')) || '';
    console.log(path, '|', txt.replace(/\s+/g, ' ').slice(0, 140));
  }
  // transaction detail via keyboard
  await p.goto(BASE + '/transactions'); await p.waitForTimeout(2000);
  await p.keyboard.press('j'); await p.keyboard.press('Enter'); await p.waitForTimeout(2000);
  await p.screenshot({ path: `${OUT}/tx_detail.png` });
  // exception detail
  await p.goto(BASE + '/exceptions'); await p.waitForTimeout(2000);
  const row = p.locator('tbody tr').first(); if (await row.count()) { await row.click(); await p.waitForTimeout(2000); }
  await p.screenshot({ path: `${OUT}/exc_detail.png` });
  await b.close();
  if (errors.length) { console.error('FAILED:', JSON.stringify(errors, null, 1)); process.exit(1); }
  console.log('smoke test passed');
})();
