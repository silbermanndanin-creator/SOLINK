// Lightspeed O-Series import end-to-end: create the source with the preset, upload a Sales Feed and a Deleted Orders
// export (synthetic rows in the real column layout), check results and that customer names are not shown or kept.
// Usage: SV_BASE_URL=http://localhost:3000 node e2e/lightspeed.js [screenshot_dir]
const { chromium } = require('playwright');
const fs = require('fs');
(async () => {
  const BASE = process.env.SV_BASE_URL || 'http://localhost:3000';
  const OUT = process.argv[2] || 'e2e-screenshots';
  fs.mkdirSync(OUT, { recursive: true });
  const day = new Date(Date.now() - 86400000).toISOString().slice(0, 10);
  const stamp = String(Date.now()).slice(-6);
  const sales = `"SaleID","SaleNo","SaleDate","SiteName","TerminalName","CustomerName","Operator","Notes","LinkedSaleID","Net Amount","Tax Amount","Tip","Total"
8${stamp}01,"Order-1 x","${day} 12:18:02","Demo","POS 1","","* STAFF *","","",16.27,1.63,0,17.9
8${stamp}02,"Order-2 x","${day} 12:20:00","Demo","POS 2","Alex Example","Admin","Alex Example. Red Status","",93.24,9.31,0,102.55
8${stamp}03,"Order-3 x","${day} 13:22:01","Demo","POS 1","","* STAFF *","","8${stamp}04",295.45,29.55,0,325
8${stamp}04,"RP-3 x","${day} 13:24:48","Demo","POS 1","","* STAFF *","","8${stamp}03",-295.45,-29.55,0,-325
`;
  const deleted = `Sale Number,Table Number,Order Opened Time,Order Opened Staff Name,Register - Order Opened,Order Deleted Time,Order Deleted Staff Name,Register - Order Deleted,Deleted Order Value (ex. tax),Deleted Order Value (tax),Deleted Order Value (inc. tax)
Order-99 ${stamp},,${day} 17:17:18,* STAFF *,POS 3,${day} 17:23:26,* STAFF *,POS 3,$16.27,$1.63,$17.90
`;
  fs.writeFileSync(`${OUT}/ls_sales_feed.csv`, sales);
  fs.writeFileSync(`${OUT}/ls_deleted_orders.csv`, deleted);
  const b = await chromium.launch();
  const p = await (await b.newContext({ viewport: { width: 1440, height: 1000 } })).newPage();
  const errors = [];
  p.on('pageerror', e => errors.push('PAGEERROR ' + e.message));
  p.on('console', m => { if (m.type() === 'error') errors.push('CONSOLE ' + m.text()); });
  p.on('response', r => { if (r.url().includes('/api/') && r.status() >= 400) errors.push(`HTTP ${r.status()} ${r.url()}`); });
  const step = async (n) => { await p.waitForTimeout(600); await p.screenshot({ path: `${OUT}/ls_${n}.png`, fullPage: true }); console.log('ok', n); };
  const dialog = () => p.locator('[role=dialog]');

  await p.goto(BASE + '/login');
  await p.fill('input[type=email]', 'demo.owner@storevision.local');
  await p.fill('input[type=password]', 'StoreVision-Demo-2026!');
  await p.click('button[type=submit]');
  await p.waitForURL(BASE + '/', { timeout: 15000 });

  await p.goto(BASE + '/integrations');
  await p.getByRole('button', { name: /Add POS source/ }).click();
  await dialog().locator('select').first().selectOption('lightspeed_o_series');
  const name = `Lightspeed ${stamp}`;
  await dialog().locator('input').first().fill(name);
  await dialog().getByText('Customer names and notes are removed').waitFor();
  await step('create');
  await dialog().getByRole('button', { name: 'Create' }).click();
  await dialog().waitFor({ state: 'detached' });
  const card = p.locator('div.rounded-lg, div[class*=card]').filter({ hasText: name }).filter({ has: p.getByRole('button', { name: 'Import CSV' }) }).last();
  await card.getByText('Lightspeed O-Series').first().waitFor();

  const importFile = async (file, report) => {
    await card.getByRole('button', { name: 'Import CSV' }).click();
    await p.locator('input[type=file]').setInputFiles(file);
    await p.getByText(`Recognised a Lightspeed O-Series`).waitFor();
    await p.getByText(report, { exact: true }).waitFor();
    if (await p.getByText('Alex Example').count()) throw new Error('customer name shown in preview');
    await step('preview_' + report.replace(' ', '_'));
    await p.getByRole('button', { name: 'Check rows' }).click();
    await p.getByText('First rows parsed successfully.').waitFor();
    await p.getByRole('button', { name: 'Import all rows' }).click();
    await p.getByText('Exceptions raised').waitFor({ timeout: 30000 });
    const exc = Number(await p.locator('div.rounded-md.border').filter({ hasText: 'Exceptions raised' }).locator('div').last().textContent());
    await step('result_' + report.replace(' ', '_'));
    await p.getByRole('button', { name: 'Done' }).click();
    return exc;
  };
  const e1 = await importFile(`${OUT}/ls_sales_feed.csv`, 'Sales Feed');
  const e2 = await importFile(`${OUT}/ls_deleted_orders.csv`, 'Deleted Orders');
  console.log('exceptions', e1, e2);
  if (e1 < 1 || e2 < 1) throw new Error('expected a large-refund and a deleted-order exception');

  await p.goto(BASE + '/exceptions');
  await p.locator('tbody').getByText('Deleted order').first().waitFor();
  await step('exceptions');
  await b.close();
  if (errors.length) { console.log(errors.join('\n')); process.exit(1); }
  console.log('lightspeed e2e passed');
})().catch(e => { console.error(e); process.exit(1); });
