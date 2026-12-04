// СЦЕНАРИЙ ДОСТАВКИ СЫРЬЯ: chinadrugtrials — обязательный реестр клинических исследований Китая.
// Сайт закрыт антиботом для прямых запросов; настоящий браузер проходит проверку, и страница
// сама запрашивает данные у своего сервера. Этот сценарий запускается ИМЕННО В БРАУЗЕРНОМ
// ИНСТРУМЕНТЕ (не через shell): вставьте весь файл в вызов инструмента браузера.
//
// Как пользоваться:
//   1. Впишите QUERY — одно слово поиска НА КИТАЙСКОМ: болезнь, препарат или компания
//      (например 前列腺癌 — рак предстательной железы, 糖尿病 — диабет).
//      Для базовой сферы термин на китайском показывает `radar.py list --spheres`.
//   2. При необходимости измените LIMIT — сколько карточок взять (свежие сверху, не больше 15 за вызов).
//   3. Запустите. Файлы лягут в data/browser/cn_chinadrugtrials/<QUERY>/.
//   4. Разберите их скриптом:
//      python .agents/skills/source-parsers/scripts/radar.py run --source cn_chinadrugtrials --from "data/browser/cn_chinadrugtrials/<QUERY>"
//      затем radar.py check
//
// Что делает: открывает сайт, от имени страницы отправляет форму поиска (список, 20 свежих
// исследований) и запросы карточек — теми же запросами, что делает сам сайт, с паузами.
// Данные страницы не читаются в контекст: в ответ возвращается только краткая сводка.
// Ничего не обходится: если сайт покажет капчу или отказ — сценарий сообщит об этом и остановится.

const QUERY = "前列腺癌";
const LIMIT = 10;

const ROOT = nodeRepl.cwd;
const OUT_DIR = ROOT + "/data/browser/cn_chinadrugtrials/" + QUERY;

const browserPluginRoot = process.env.ZCODE_PLUGIN_ROOT ?? process.env.CLAUDE_PLUGIN_ROOT;
if (!browserPluginRoot) throw new Error("Browser plugin root is unavailable in the node_repl host");
const { join } = await import("node:path");
const { pathToFileURL } = await import("node:url");
const { setupBrowserRuntime } = await import(pathToFileURL(join(browserPluginRoot, "scripts", "browser-client.mjs")).href);
await setupBrowserRuntime({ globals: globalThis });

// 1. Открываем сайт: браузер проходит проверку антибота, страница получает право запрашивать данные
const tab = await agent.browsers.open("https://www.chinadrugtrials.org.cn/clinicaltrials.prosearch.dhtml");
await tab.playwright.waitForLoadState({ state: "domcontentloaded" });
await tab.playwright.waitForTimeout(5000);

// 2. Запускаем в самой странице список и карточки теми же запросами, что делает сайт
await tab.playwright.evaluate(({ query, limit }) => {
  window.__job = { done: false };
  (async () => {
    try {
      const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
      const form = new URLSearchParams({
        keywords: query, reg_no: "", indication: "", case_no: "", drugs_name: "", drugs_type: "",
        appliers: "", communities: "", researchers: "", agencies: "", state: "",
        currentpage: "1", sort: "desc", sort2: "", rule: "CTR", secondLevel: "0", id: "", ckm_index: "",
      });
      const resp = await fetch("/clinicaltrials.searchlist.dhtml", { method: "POST", body: form, credentials: "include" });
      const listHtml = await resp.text();
      if (resp.status !== 200) { window.__job = { done: true, error: "список: HTTP " + resp.status }; return; }
      const doc = new DOMParser().parseFromString(listHtml, "text/html");
      const items = [];
      const seen = new Set();
      for (const a of doc.querySelectorAll("table a[id][onclick*='getDetail']")) {
        if (seen.has(a.id)) continue;
        seen.add(a.id);
        items.push({ reg_no: a.textContent.trim(), hash: a.id, row: a.getAttribute("name") });
      }
      if (!items.length) { window.__job = { done: true, error: "в списке нет строк — возможно, по запросу ничего не найдено или изменилась разметка" }; return; }
      const files = { "list.html": listHtml };
      for (const item of items.slice(0, limit)) {
        await sleep(1500);
        const body = new URLSearchParams(form);
        body.set("id", item.hash);
        body.set("ckm_index", item.row);
        const r = await fetch("/clinicaltrials.searchlistdetail.dhtml", { method: "POST", body, credentials: "include" });
        files["detail_" + item.reg_no + ".html"] = { status: r.status, html: await r.text() };
      }
      const counter = (doc.querySelector("main")?.innerText || "").match(/共\s*\d+\s*页[，,]\s*共\s*\d+\s*条记录/);
      window.__job = { done: true, listStatus: resp.status, items: items.length, counter: counter ? counter[0] : null, files };
    } catch (err) {
      window.__job = { done: true, error: String(err) };
    }
  })();
  return "started";
}, { query: QUERY, limit: LIMIT });

// 3. Ждём окончания и забираем результат
for (let i = 0; i < 30; i++) {
  await tab.playwright.waitForTimeout(2000);
  if (await tab.playwright.evaluate(() => window.__job && window.__job.done)) break;
}
const job = await tab.playwright.evaluate(() => window.__job);

// 4. Сохраняем сырьё в файлы — разбирать его будет скрипт радара
const fs = await import("node:fs/promises");
const summary = { сайт: "chinadrugtrials", запрос: QUERY, файлы: [] };
if (!job || !job.done || job.error) {
  summary.ошибка = job ? job.error : "страница не завершила работу за отведённое время";
} else {
  await fs.mkdir(OUT_DIR, { recursive: true });
  summary.список = "HTTP " + job.listStatus;
  summary.строк_в_списке = job.items;
  summary.счётчик_сайта = job.counter;
  for (const [name, data] of Object.entries(job.files)) {
    const text = typeof data === "string" ? data : data.html;
    await fs.writeFile(OUT_DIR + "/" + name, text, "utf8");
    summary.файлы.push(`${name} (${text.length} символов${typeof data === "string" ? "" : ", HTTP " + data.status})`);
  }
  summary.каталог = OUT_DIR;
}
nodeRepl.write(JSON.stringify(summary, null, 1));
