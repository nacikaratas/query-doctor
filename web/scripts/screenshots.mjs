// Produces docs/screenshots/* from the running compose stack (seeded: docker compose --profile seed run --rm seed).
// Also renders docs/.cli.html (python cli_card.py) and docs/advice-validation.txt as image cards.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { chromium } from 'playwright';

const here = path.dirname(fileURLToPath(import.meta.url));
const DOCS = path.resolve(here, '../../docs');
const OUT = path.join(DOCS, 'screenshots');
const WEB = process.env.WEB_URL ?? 'http://localhost:3001';
const API = process.env.API_URL ?? 'http://localhost:8000';
const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;');
fs.mkdirSync(OUT, { recursive: true });

const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } });
const shot = async (name, opts = {}) => {
  await page.screenshot({ path: path.join(OUT, name), ...opts });
  console.log('wrote', name);
};
const analyzeText = async (sql) => {
  await page.fill('textarea[aria-label="sql"]', sql);
  await page.click('button:has-text("EXPLAIN ANALYZE")');
  await page.waitForSelector('text=executed in');
  await page.waitForTimeout(500);
};

// 1. workload -> pick the "missing index" statement (generic plan, rule fires from estimated cost)
await page.goto(WEB);
await page.waitForSelector('tbody tr');
await page.click('tr:has-text("WHERE customer_id = $1")');
await page.waitForSelector('text=Missing index on orders');
await page.waitForSelector('text=Explanation');
await page.waitForTimeout(500);
await shot('01-workload-and-findings.png', { fullPage: true });

// 2. real execution of a concrete query, then test the index with hypopg
await analyzeText('SELECT id, total, status, created_at FROM orders WHERE customer_id = 4242');
await page.click('button:has-text("Try with hypopg")');
await page.waitForSelector('text=Plan with the index');
await page.waitForTimeout(500);
await shot('02-hypopg-trial.png', { fullPage: true });

// 3. misestimate: correlated columns
await analyzeText("SELECT count(*) FROM customers WHERE city = 'City_7' AND state = 'State_7'");
await page.waitForSelector('text=Row estimate is far off');
await shot('03-misestimate.png', { fullPage: true });

// 4. sort that spills to disk
await analyzeText('SELECT * FROM orders ORDER BY total OFFSET 250000 LIMIT 1');
await page.waitForSelector('text=Sort spilled to disk');
await shot('04-sort-spill.png', { fullPage: true });

// 5. Swagger
await page.goto(`${API}/docs`);
await page.waitForSelector('.swagger-ui .opblock-tag, .opblock');
await shot('05-swagger-ui.png');

// 6. CLI (rich) and advice validation cards
const cards = await browser.newPage({ viewport: { width: 1240, height: 200 } });
const cli = path.join(DOCS, '.cli.html');
if (fs.existsSync(cli)) {
  await cards.goto('file:///' + cli.split(path.sep).join('/'));
  await cards.screenshot({ path: path.join(OUT, '06-cli.png'), fullPage: true });
  console.log('wrote 06-cli.png');
}
const val = path.join(DOCS, 'advice-validation.txt');
if (fs.existsSync(val)) {
  await cards.setContent(`<html><body style="margin:0;background:#0d1117;font-family:ui-monospace,Consolas,monospace;color:#c9d1d9">
    <div style="padding:20px 26px;width:1180px"><div style="font:600 18px system-ui;color:#58a6ff">Does the advice hold? hypopg prediction vs a real index</div>
    <div style="font:13px system-ui;color:#8b949e;margin:4px 0 14px">500k orders, 1.5M order items. "hypopg" is the planner cost with a hypothetical index, "real idx" the cost after CREATE INDEX + ANALYZE (index dropped afterwards).</div>
    <pre style="margin:0;font-size:13px;line-height:1.5">${esc(fs.readFileSync(val, 'utf8'))}</pre></div></body></html>`);
  await cards.screenshot({ path: path.join(OUT, '07-advice-validation.png'), fullPage: true });
  console.log('wrote 07-advice-validation.png');
}
await browser.close();
