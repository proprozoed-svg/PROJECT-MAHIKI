// Screenshot and layout check for docs/overview.html.
// Usage: node scripts/screenshot_overview.js [html path] [out dir]
// Writes one full-page PNG per viewport and prints:
//   - horizontal overflow (page wider than the screen)
//   - elements that stick out past the right edge of the page
//   - WCAG contrast ratio for the page's main text and accent colours
// Needs the pre-installed Playwright (require('playwright')).
const path = require('path');
const fs = require('fs');
const { chromium } = require('playwright');

const htmlPath = path.resolve(process.argv[2] || 'docs/overview.html');
const outDir = path.resolve(process.argv[3] || 'screenshots');
const viewports = [
  { name: 'ipad-820x1180', width: 820, height: 1180 },
  { name: 'phone-390x844', width: 390, height: 844 },
];

function luminance(hex) {
  const c = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255);
  const lin = c.map((v) => (v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4)));
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
}
function contrast(a, b) {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
}

const pairs = [
  ['body text', '#e8ecf4', '#0e1118'],
  ['card text', '#e8ecf4', '#171c28'],
  ['muted text', '#9aa6bd', '#0e1118'],
  ['muted on card', '#9aa6bd', '#171c28'],
  ['blue heading', '#6fb0ff', '#0e1118'],
  ['purple label', '#c9a6ff', '#171c28'],
  ['green tag', '#7ee0a1', '#171c28'],
  ['orange tag', '#ffb454', '#171c28'],
  ['red tag', '#ff7a7a', '#171c28'],
  ['orange code', '#ffb454', '#1f2433'],
];
let failed = false;
console.log('Contrast (WCAG AA needs 4.5 for body text):');
for (const [label, fg, bg] of pairs) {
  const r = contrast(fg, bg);
  const ok = r >= 4.5;
  if (!ok) failed = true;
  console.log(`  ${ok ? 'PASS' : 'LOW '} ${r.toFixed(2)}:1  ${label}`);
}

(async () => {
  fs.mkdirSync(outDir, { recursive: true });
  const browser = await chromium.launch();
  for (const vp of viewports) {
    const context = await browser.newContext({
      viewport: { width: vp.width, height: vp.height },
      deviceScaleFactor: 2,
    });
    const page = await context.newPage();
    await page.goto('file://' + htmlPath);
    await page.waitForLoadState('load');
    const report = await page.evaluate(() => {
      const docW = document.documentElement.clientWidth;
      const overflow = document.documentElement.scrollWidth - docW;
      const stuck = [];
      document.querySelectorAll('body *').forEach((el) => {
        const r = el.getBoundingClientRect();
        if (r.width === 0) return;
        // inside a horizontal scroller (.tw) is fine: those scroll on purpose
        if (el.closest('.tw')) return;
        if (r.right > docW + 1) stuck.push(el.tagName + '.' + (el.className || '') + ' right=' + Math.round(r.right));
      });
      return { docW, overflow, stuck: stuck.slice(0, 8) };
    });
    const file = path.join(outDir, `overview-${vp.name}.png`);
    await page.screenshot({ path: file, fullPage: true });
    console.log(`${vp.name}: width ${report.docW}px, horizontal overflow ${report.overflow}px, shot ${file}`);
    if (report.overflow > 0 || report.stuck.length) {
      failed = true;
      console.log('  problems:', JSON.stringify(report.stuck));
    }
    await context.close();
  }
  await browser.close();
  console.log(failed ? 'CHECK FAILED' : 'CHECK OK');
  process.exitCode = failed ? 1 : 0;
})();
