// СЦЕНАРИЙ ДОСТАВКИ СЫРЬЯ: CDE — 化学药品目录集, каталог зарегистрированных химических
// лекарственных препаратов Китая (www.cde.org.cn/hymlj). Запускается В БРАУЗЕРНОМ
// ИНСТРУМЕНТЕ (не через shell): вставьте весь файл в вызов инструмента браузера.
//
// Как пользоваться:
//   1. Параметры:
//        NAME        — название препарата на китайском или английском (можно оставить пусто);
//        INGREDIENT  — действующее вещество на китайском;
//        PAGE_SIZE   — записей на страницу (сайт допускает 10–90);
//        LIMIT       — сколько карточек взять (не больше 15 за вызов).
//      Без NAME и INGREDIENT сайт отдаёт первые записи списка — наблюдались самые свежие
//      по дате одобрения. Для радара это режим «свежие регистрации в Китае».
//   2. Запустите. Файлы лягут в data/browser/cn_cde/<слово или latest>/.
//   3. Разберите их скриптом:
//      python .agents/skills/source-parsers/scripts/radar.py run --source cn_cde --from "data/browser/cn_cde/<каталог>"
//      затем radar.py check
//
// Что делает: открывает сайт (настоящий браузер проходит проверку антибота) и от имени
// страницы выполняет те же два запроса, что делает сам сайт: список (POST /hymlj/getList)
// и карточки (POST /hymlj/getInfoById). Данные не читаются в контекст — возвращается
// только краткая сводка. Ничего не обходится: при отказе сайта сценарий сообщает и остановится.

const NAME = "";
const INGREDIENT = "";
const PAGE_SIZE = 20;
const LIMIT = 5;

const WORD = (NAME || INGREDIENT || "latest").trim();
const ROOT = nodeRepl.cwd;
const OUT_DIR = ROOT + "/data/browser/cn_cde/" + WORD;

const browserPluginRoot = process.env.ZCODE_PLUGIN_ROOT ?? process.env.CLAUDE_PLUGIN_ROOT;
if (!browserPluginRoot) throw new Error("Browser plugin root is unavailable in the node_repl host");
const { join } = await import("node:path");
const { pathToFileURL } = await import("node:url");
const { setupBrowserRuntime } = await import(pathToFileURL(join(browserPluginRoot, "scripts", "browser-client.mjs")).href);
await setupBrowserRuntime({ globals: globalThis });

// 1. Открываем сайт: браузер проходит проверку антибота, страница получает право запрашивать данные
const tab = await agent.browsers.open("https://www.cde.org.cn/hymlj/listpage/9cd8db3b7530c6fa0c86485e563f93c7");
await tab.playwright.waitForLoadState({ state: "domcontentloaded" });
await tab.playwright.waitForTimeout(5000);

// 2. Запускаем в самой странице список и карточки теми же запросами, что делает сайт
await tab.playwright.evaluate(({ name, ingredient, pageSize, limit }) => {
  window.__job = { done: false };
  (async () => {
    try {
      const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
      const form = new URLSearchParams({
        pageNum: "1", pageSize: String(pageSize), ypmc: name, pzrq1: "", pzrq2: "", spm: "", hxcf: ingredient,
        sccs: "", pzwh: "", ssxkzcyr: "", gg: "", jx: "", sllb: "", cbzj: "",
        classId: "9cd8db3b7530c6fa0c86485e563f93c7",
      });
      const resp = await fetch("/hymlj/getList", { method: "POST", body: form, credentials: "include" });
      const listText = await resp.text();
      const payload = JSON.parse(listText);
      if (resp.status !== 200 || payload.code !== 200) {
        window.__job = { done: true, error: `список: HTTP ${resp.status}, code ${payload.code}, ${payload.msg}` };
        return;
      }
      const records = payload.data.records || [];
      if (!records.length) {
        window.__job = { done: true, error: "по запросу ничего не найдено" };
        return;
      }
      const files = { "list.json": listText };
      let delivered = 0;
      for (const rec of records.slice(0, limit)) {
        await sleep(1500);
        const r = await fetch("/hymlj/getInfoById", {
          method: "POST", body: new URLSearchParams({ idCode: rec.idCode }), credentials: "include",
        });
        const text = await r.text();
        if (r.status === 200 && JSON.parse(text).code === 200) {
          files["detail_" + rec.idCode + ".json"] = text;
          delivered += 1;
        }
      }
      window.__job = { done: true, total: payload.data.total, pages: payload.data.pages, rows: records.length, delivered, files };
    } catch (err) {
      window.__job = { done: true, error: String(err) };
    }
  })();
  return "started";
}, { name: NAME, ingredient: INGREDIENT, pageSize: PAGE_SIZE, limit: LIMIT });

// 3. Ждём окончания и забираем результат
for (let i = 0; i < 40; i++) {
  await tab.playwright.waitForTimeout(2000);
  if (await tab.playwright.evaluate(() => window.__job && window.__job.done)) break;
}
const job = await tab.playwright.evaluate(() => window.__job);

// 4. Сохраняем сырьё в файлы — разбирать его будет скрипт радара
const fs = await import("node:fs/promises");
const summary = { сайт: "CDE 目录 зарегистрированных препаратов", запрос: WORD, страница: PAGE_SIZE };
if (!job || !job.done || job.error) {
  summary.ошибка = job ? job.error : "страница не завершила работу за отведённое время";
} else {
  await fs.mkdir(OUT_DIR, { recursive: true });
  Object.assign(summary, { всего_по_запросу: job.total, страниц: job.pages, строк_на_странице: job.rows, карточек_доставлено: job.delivered });
  for (const [name, text] of Object.entries(job.files)) await fs.writeFile(OUT_DIR + "/" + name, text, "utf8");
  summary.файлов = Object.keys(job.files).length;
  summary.каталог = OUT_DIR;
}
nodeRepl.write(JSON.stringify(summary, null, 1));
