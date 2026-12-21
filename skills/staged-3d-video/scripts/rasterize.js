// Usage: node rasterize.js IN_DIR_OR_FILE OUT_DIR   (SVG -> PNG via the local Chromium)
// Run from a folder outside the inputs. Needs playwright (preinstalled in most sandboxes).
const fs = require('fs'), path = require('path');
const { chromium } = require('playwright');
(async () => {
  const [inp, outDir] = process.argv.slice(2);
  fs.mkdirSync(outDir, { recursive: true });
  const files = fs.statSync(inp).isDirectory()
    ? fs.readdirSync(inp).filter(f => f.endsWith('.svg')).sort().map(f => path.join(inp, f))
    : [inp];
  const browser = await chromium.launch({ executablePath: process.env.PW_CHROME || undefined, args: ['--no-sandbox'] });
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  for (const f of files) {
    const svg = fs.readFileSync(f, 'utf8');
    const m = svg.match(/width="(\d+)" height="(\d+)"/);
    await page.setViewportSize({ width: +m[1], height: +m[2] });
    await page.setContent(`<html><body style="margin:0">${svg}</body></html>`);
    const out = path.join(outDir, path.basename(f, '.svg') + '.png');
    await page.screenshot({ path: out, clip: { x: 0, y: 0, width: +m[1], height: +m[2] } });
  }
  await browser.close();
  console.log(`rasterized ${files.length} file(s) to ${outDir}`);
})().catch(e => { console.error(e); process.exit(1); });
