// Headless check for docs/features/catalog.html at phone (390px) and tablet (820px) widths.
// Usage: node tools/check_catalog_layout.js docs/features/catalog.html [screenshot-dir]
// Exits 0 when every check passes, 1 when one fails, 2 when Playwright is not installed.

const path = require("path");
const { pathToFileURL } = require("url");

let chromium;
try {
  ({ chromium } = require("playwright"));
} catch (err) {
  console.log("SKIP: playwright is not installed for node");
  process.exit(2);
}

const htmlPath = path.resolve(process.argv[2] || "docs/features/catalog.html");
const shotDir = process.argv[3] ? path.resolve(process.argv[3]) : null;
const WIDTHS = [390, 820];

const failures = [];
function check(name, ok, detail = "") {
  console.log(`${ok ? "ok  " : "FAIL"} ${name}${detail ? " - " + detail : ""}`);
  if (!ok) failures.push(name);
}

async function runAt(browser, width) {
  const page = await browser.newPage({
    viewport: { width, height: 900 },
    deviceScaleFactor: 2,
  });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(pathToFileURL(htmlPath).href);
  await page.waitForSelector("#cards details.card");

  const countText = () => page.textContent("#count");
  const total = (await countText()).match(/of (\d+) cards/)[1];
  const tag = `[${width}px]`;

  check(`${tag} page renders all cards`, Number(total) > 0, `${total} cards`);
  let overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(`${tag} no horizontal scroll at start`, overflow <= 0, `overflow ${overflow}px`);

  // Search narrows the list, and every shown card really contains the word.
  await page.fill("#q", "wake word");
  await page.dispatchEvent("#q", "input");
  const searchShown = Number((await countText()).match(/Showing (\d+)/)[1]);
  check(`${tag} search narrows results`, searchShown > 0 && searchShown < Number(total), `${searchShown} shown`);
  const allMatch = await page.evaluate(() =>
    [...document.querySelectorAll("#cards details.card")].every((d) =>
      d.textContent.toLowerCase().includes("wake")));
  check(`${tag} every search hit contains the word`, allMatch);
  if (shotDir) await page.screenshot({ path: path.join(shotDir, `search-${width}.png`), fullPage: false });

  // Clear, then filter by status.
  await page.click("#clear");
  check(`${tag} clear restores all cards`, (await countText()).includes(`of ${total} cards`) &&
    (await countText()).startsWith(`Showing ${total}`));

  await page.selectOption("#f-status", "lead");
  const leadShown = Number((await countText()).match(/Showing (\d+)/)[1]);
  const leadInDom = await page.evaluate(() =>
    [...document.querySelectorAll("#cards details.card .badge")].every((b) => b.textContent === "Lead"));
  check(`${tag} status filter = lead`, leadShown > 0 && leadInDom, `${leadShown} lead cards`);

  // Combined filters: maturity 4 and effort S.
  await page.click("#clear");
  await page.selectOption("#f-mat", "4");
  await page.selectOption("#f-effort", "S");
  const combined = await page.evaluate(() =>
    [...document.querySelectorAll("#cards details.card")].every((d) =>
      d.textContent.includes("effort S") && d.querySelector(".dots .on:nth-child(4)")));
  const combinedShown = Number((await countText()).match(/Showing (\d+)/)[1]);
  check(`${tag} maturity 4 + effort S filter`, combinedShown > 0 && combined, `${combinedShown} shown`);

  // Empty state shows for an impossible search.
  await page.click("#clear");
  await page.fill("#q", "zzqqxxnomatch");
  await page.dispatchEvent("#q", "input");
  const emptyVisible = await page.isVisible("#empty");
  check(`${tag} empty message for no match`, emptyVisible);

  // Expand one card and check there is no overflow with an open card.
  await page.click("#clear");
  await page.click("#cards details.card summary >> nth=0");
  const open = await page.evaluate(() => document.querySelectorAll("#cards details[open]").length);
  check(`${tag} card expands on tap`, open === 1);
  overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(`${tag} no horizontal scroll with card open`, overflow <= 0, `overflow ${overflow}px`);
  if (shotDir) await page.screenshot({ path: path.join(shotDir, `card-${width}.png`), fullPage: false });

  check(`${tag} no page errors`, errors.length === 0, errors.join(" | "));
  await page.close();
}

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    for (const w of WIDTHS) await runAt(browser, w);
  } finally {
    await browser.close();
  }
  if (failures.length) {
    console.log(`\n${failures.length} check(s) failed`);
    process.exit(1);
  }
  console.log("\nAll layout checks passed");
})().catch((err) => {
  console.log("FAIL: " + err.message);
  process.exit(1);
});
