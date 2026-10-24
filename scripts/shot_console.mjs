/**
 * 给控制台拍几张图（开发/验收用）。
 *
 * 用法（PowerShell）：
 *   $env:CONSOLE_TOKEN = "<ADMIN_TOKEN>"
 *   $env:PLAYWRIGHT_BROWSERS_PATH = "$PWD\.cache\pw-browsers"
 *   node scripts\shot_console.mjs
 *
 * 依赖：services\onebot-qzone 里已安装 playwright，且 .cache\pw-browsers 里有 chromium：
 *   cd services\onebot-qzone; node .\node_modules\playwright\cli.js install chromium
 */
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(path.join(here, "..", "services", "onebot-qzone", "package.json"));
const { chromium } = require("playwright");

const token = process.env.CONSOLE_TOKEN || "";
const base = process.env.CONSOLE_URL || "http://127.0.0.1:3001/ui/";
const out = process.env.SHOT_DIR || path.join(here, "..", ".cache");

const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1500, height: 950 }, deviceScaleFactor: 1.5 });
page.on("pageerror", (err) => console.log("PAGE EXC:", err.message));

await page.goto(`${base}?token=${encodeURIComponent(token)}`, { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForSelector("#app:not([hidden])", { timeout: 30000 });
await page.waitForTimeout(2600);
await page.screenshot({ path: path.join(out, "console-dash.png") });

for (const [view, name] of [
  ["chat", "console-chat"],
  ["mind", "console-mind"],
  ["control", "console-control"],
  ["media", "console-media"],
]) {
  await page.click(`.nav-item[data-view="${view}"]`);
  await page.waitForTimeout(2400);
  await page.screenshot({ path: path.join(out, `${name}.png`) });
}
console.log("title:", await page.title());
await browser.close();
