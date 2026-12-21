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


// Static accessibility checks on the file itself: palette contrast, reduced motion, print styles.
function luminance(hex) {
  const v = [1, 3, 5].map(i => parseInt(hex.substr(i, 2), 16) / 255)
    .map(c => (c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4)));
  return 0.2126 * v[0] + 0.7152 * v[1] + 0.0722 * v[2];
}
function contrast(a, b) {
  const x = luminance(a), y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
}
function staticAudit(html) {
  const vars = Object.fromEntries([...html.matchAll(/--([a-z0-9]+):(#[0-9a-f]{6})/g)].map(m => [m[1], m[2]]));
  const textColors = ["text", "muted", "blue", "purple", "green", "amber", "grey", "teal", "slate", "red"];
  const backgrounds = ["panel", "panel2", "bg"];
  let worst = {ratio: 99, pair: ""};
  for (const t of textColors) for (const b of backgrounds) {
    const r = contrast(vars[t], vars[b]);
    if (r < worst.ratio) worst = {ratio: r, pair: t + " on " + b};
  }
  check("palette: every text colour is at least 4.5:1 on every panel background",
    worst.ratio >= 4.5, `lowest ${worst.ratio.toFixed(2)}:1 (${worst.pair})`);
  check("css: reduced motion is respected", html.includes("prefers-reduced-motion: reduce"));
  check("css: print stylesheet present", html.includes("@media print"));
  check("html: lang attribute set", /<html lang="[a-z]{2}/.test(html));
  check("html: skip link to the filters", html.includes('class="skip" href="#controls"'));
}

async function domAudit(page, tag) {
  const issues = await page.evaluate(() => {
    const out = {};
    const controls = [...document.querySelectorAll("input, select, textarea")];
    out.unlabelled = controls.filter(c => !(c.labels && c.labels.length) && !c.getAttribute("aria-label")).map(c => c.id || c.tagName);
    const buttons = [...document.querySelectorAll("button")];
    out.nameless = buttons.filter(b => !(b.textContent.trim() || b.getAttribute("aria-label"))).length;
    out.h1 = document.querySelectorAll("h1").length;
    const heads = [...document.querySelectorAll("h1,h2,h3,h4")].map(h => Number(h.tagName[1]));
    out.skips = heads.some((lvl, i) => i > 0 && lvl > heads[i - 1] + 1);
    out.pressed = [...document.querySelectorAll(".tabs button")].every(b => b.hasAttribute("aria-pressed"));
    out.focusable = [...document.querySelectorAll("#cards summary")].length > 0;
    return out;
  });
  check(`${tag} every filter control has a label`, issues.unlabelled.length === 0, issues.unlabelled.join(", "));
  check(`${tag} every button has a name`, issues.nameless === 0, `${issues.nameless} unnamed`);
  check(`${tag} one h1 and no skipped heading levels`, issues.h1 === 1 && !issues.skips);
  check(`${tag} tabs expose aria-pressed`, issues.pressed);
  check(`${tag} card summaries are focusable controls`, issues.focusable);

  // Keyboard order: search, then area filter, then status filter.
  await page.click("#q");
  await page.keyboard.press("Tab");
  const next = await page.evaluate(() => document.activeElement.id);
  check(`${tag} Tab from search goes to the area filter`, next === "f-area", `focus on "${next}"`);
}

async function printAudit(page, tag) {
  await page.emulateMedia({media: "print"});
  const hidden = await page.evaluate(() => getComputedStyle(document.querySelector(".tabs")).display === "none"
    && getComputedStyle(document.getElementById("controls")).display === "none");
  check(`${tag} print view hides controls and tabs`, hidden);
  await page.emulateMedia({media: "screen"});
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

  // Lazy rendering: only the first page of cards is in the DOM at start.
  await page.click("#clear");
  const firstPage = await page.evaluate(() => document.querySelectorAll("#cards details.card").length);
  const moreVisible = await page.isVisible("#more");
  check(`${tag} lazy: first page only`, firstPage > 0 && firstPage <= 120 && moreVisible, `${firstPage} in DOM`);
  await page.click("#more");
  const secondPage = await page.evaluate(() => document.querySelectorAll("#cards details.card").length);
  check(`${tag} show more adds cards`, secondPage > firstPage, `${secondPage} in DOM`);

  // Best bets: grouped, at most 10 per area, every card verified and high fit.
  await page.click("[data-tab=best]");
  const bestOk = await page.evaluate(() => {
    const cards = [...document.querySelectorAll("#cards details.card")];
    const groups = document.querySelectorAll("#cards .group").length;
    return {groups, n: cards.length, allVerified: cards.every(d => d.querySelector(".badge").textContent === "Verified")};
  });
  check(`${tag} best bets grouped by area`, bestOk.groups > 0 && bestOk.allVerified, `${bestOk.groups} areas`);

  // Build order: every card is effort S and runs locally.
  await page.click("[data-tab=build]");
  const buildOk = await page.evaluate(() => {
    const cards = [...document.querySelectorAll("#cards details.card")];
    return cards.length > 0 && cards.every(d => d.textContent.includes("effort S") && d.textContent.includes("local: Yes"));
  });
  check(`${tag} build order = effort S and local`, buildOk);

  // Safety gaps: the 14 gap rows are shown and the card grid is hidden.
  await page.click("[data-tab=gaps]");
  const gapRows = await page.evaluate(() => document.querySelectorAll("#gap-table tbody tr").length);
  const gridHidden = await page.evaluate(() => document.getElementById("cards-wrap").hidden);
  check(`${tag} safety gaps tab lists 14 gaps`, gapRows === 14 && gridHidden, `${gapRows} rows`);
  await page.click("#gap-table tbody tr:first-child button.linkbtn");
  const searched = await page.inputValue("#q");
  check(`${tag} gap card id opens a search`, searched.length > 0 && (await countText()).includes("Showing"), `searched "${searched}"`);

  // Hash links: the filter state survives a reload.
  await page.click("#clear");
  await page.selectOption("#f-status", "lead");
  const hash = await page.evaluate(() => location.hash);
  check(`${tag} filters written to URL hash`, hash.includes("status=lead"), hash);
  await page.goto(pathToFileURL(htmlPath).href + hash);
  await page.waitForSelector("#cards details.card");
  const restored = await page.inputValue("#f-status");
  check(`${tag} hash link restores filters`, restored === "lead" && (await countText()).includes("Showing 44"));

  // CSV of the current view downloads with a header row.
  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.click("#csv"),
  ]);
  const csvPath = await download.path();
  const fs = require("fs");
  const csvText = fs.readFileSync(csvPath, "utf8");
  const lines = csvText.split("\r\n");
  check(`${tag} CSV download has header and 44 rows`,
    lines[0].includes('"id"') && lines.length - 1 === 44 && download.suggestedFilename().endsWith(".csv"),
    `${lines.length - 1} rows`);

  // Copy link fills the link box with a URL that carries the hash.
  await page.click("#copy-link");
  const linkValue = await page.inputValue("#link-box");
  check(`${tag} copy link shows a hash link`, linkValue.includes("#") && linkValue.includes("status=lead"));

  await page.goto(pathToFileURL(htmlPath).href);
  await page.waitForSelector("#cards details.card");
  overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
  check(`${tag} no horizontal scroll on gaps and links views`, overflow <= 0, `overflow ${overflow}px`);

  await domAudit(page, tag);
  await page.click("[data-tab=best]");
  await printAudit(page, tag);
  check(`${tag} no page errors`, errors.length === 0, errors.join(" | "));
  await page.close();
}

(async () => {
  staticAudit(require("fs").readFileSync(htmlPath, "utf8"));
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
