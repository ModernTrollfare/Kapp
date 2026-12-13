const {app, BrowserWindow} = require("electron");
const fs = require("node:fs/promises");
const path = require("node:path");

const ROOT = path.resolve(__dirname, "..");
const OUTPUT = path.join(ROOT, "artifacts", "mobile-control");
const PAGES = ["current", "playlist", "lyrics"];

async function wait(ms) {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

async function capturePage(window, page) {
  await window.webContents.executeJavaScript(`document.querySelector('[data-target="${page}"]').click()`);
  await wait(300);
  const image = await window.webContents.capturePage();
  await fs.writeFile(path.join(OUTPUT, `${page}-390x844.png`), image.toPNG());
}

async function inspectWidth(window, width) {
  window.setContentSize(width, 844);
  await wait(150);
  return window.webContents.executeJavaScript(`({
    width: ${width},
    clientWidth: document.documentElement.clientWidth,
    scrollWidth: document.documentElement.scrollWidth,
    tabBarWidth: Math.round(document.querySelector('.tab-bar').getBoundingClientRect().width),
    minimumTouchHeight: Math.min(...Array.from(document.querySelectorAll('button')).filter((item) => item.offsetParent).map((item) => Math.round(item.getBoundingClientRect().height)))
  })`);
}

async function runInteractionChecks(window) {
  window.setContentSize(390, 844);
  await window.webContents.executeJavaScript("document.querySelector('[data-target=\"current\"]').click()");
  await window.webContents.executeJavaScript("document.querySelector('#mobilePause').click()");
  await wait(50);
  const pauseLabel = await window.webContents.executeJavaScript("document.querySelector('#mobilePause').getAttribute('aria-label')");

  await window.webContents.executeJavaScript("document.querySelector('[data-target=\"playlist\"]').click()");
  const queueBefore = await window.webContents.executeJavaScript("document.querySelectorAll('.queue-item').length");
  await window.webContents.executeJavaScript("document.querySelector('.queue-remove').click()");
  await wait(50);
  const queueAfter = await window.webContents.executeJavaScript("document.querySelectorAll('.queue-item').length");

  await window.webContents.executeJavaScript("document.querySelector('[data-target=\"lyrics\"]').click()");
  await wait(50);
  const lyrics = await window.webContents.executeJavaScript(`({
    visible: !document.querySelector('#mobileLyricsText').hidden,
    hasText: document.querySelector('#mobileLyricsText').textContent.trim().length > 0,
    geniusLink: document.querySelector('#geniusLink').href.startsWith('https://genius.com/')
  })`);
  return {pauseLabel, queueBefore, queueAfter, lyrics};
}

app.whenReady().then(async () => {
  await fs.mkdir(OUTPUT, {recursive: true});
  const window = new BrowserWindow({
    width: 390,
    height: 844,
    useContentSize: true,
    show: false,
    frame: false,
    backgroundColor: "#f2f2f7",
    webPreferences: {contextIsolation: true, nodeIntegration: false, sandbox: true}
  });
  await window.loadFile(path.join(ROOT, "frontend", "mobile.html"), {query: {demo: "1"}});
  await wait(350);
  for (const page of PAGES) await capturePage(window, page);
  const widths = [];
  for (const width of [320, 390, 480]) widths.push(await inspectWidth(window, width));
  for (const result of widths) {
    if (result.scrollWidth !== result.clientWidth) throw new Error(`Horizontal overflow at ${result.width}px.`);
    if (result.tabBarWidth !== result.clientWidth) throw new Error(`Tab bar width mismatch at ${result.width}px.`);
    if (result.minimumTouchHeight < 44) throw new Error(`Touch target below 44px at ${result.width}px.`);
  }
  const interactions = await runInteractionChecks(window);
  if (interactions.pauseLabel !== "Resume playback") throw new Error("Current-page pause/resume control did not update.");
  if (interactions.queueBefore !== 2 || interactions.queueAfter !== 1) throw new Error("Playlist remove control did not update the queue.");
  if (!interactions.lyrics.visible || !interactions.lyrics.hasText || !interactions.lyrics.geniusLink) {
    throw new Error("Lyrics result or Genius link did not render.");
  }
  console.log(JSON.stringify({captured: PAGES, widths, interactions}, null, 2));
  window.destroy();
  app.quit();
}).catch((error) => {
  console.error(error);
  app.exit(1);
});
