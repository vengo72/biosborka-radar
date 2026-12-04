// СЦЕНАРИЙ ДОСТАВКИ СЫРЬЯ: ChiCTR — китайский реестр клинических исследований
// (www.chictr.org.cn). Сайт закрыт WAF для прямых запросов; настоящий браузер проходит
// проверку, и страница сама запрашивает данные у своего сервера. Запускается В БРАУЗЕРНОМ
// ИНСТРУМЕНТЕ (не через shell): вставьте весь файл в вызов инструмента браузера.
//
// Два режима (параметр MODE):
//   "base" — базовые сферы: поиск по терминам сфер на китайском, сырьё на сферу — своя папка.
//            Разбор: python .agents/skills/source-parsers/scripts/radar.py run --source cn_chictr \
//                        --from "data/browser/cn_chictr/base" --base
//   "word" — одно слово QUERY (болезнь, препарат, учреждение). Разбор: … run --source cn_chictr \
//                --from "data/browser/cn_chictr/<QUERY>" [--sphere <id сферы>]
//
// Затем radar.py check. Один вызов инструмента ограничен двумя минутами: при режиме "base"
// берите не больше 5 сфер за вызов (SPHERES = "oncology,cardiology,…") — 10 сфер = два вызова.
//
// Что делает: открывает сайт и от имени страницы выполняет те же запросы, что делает сам сайт:
// поиск (GET searchproj.html, 10 самых свежих исследований на страницу) и карточки
// (GET showproj.html?proj=…), с паузами. Страницы не читаются в контекст — возвращается краткая
// сводка. Ничего не обходится: при отказе сайта сценарий сообщит и остановится.

const MODE = "base";                       // "base" | "word"
const QUERY = "前列腺癌";                  // слово поиска для MODE = "word"
const SPHERES = "all";                    // для MODE = "base": "all" или id сфер через запятую
const CARDS_PER_SPHERE = 4;               // сколько карточек брать на сферу (не больше 5)

// Базовые сферы и их термины на китайском — копия колонки zh из scripts/parsers/profile.py
// (тест tests/test_delivery_scripts.py сверяет обе таблицы).
const BASE_SPHERES = [
  ["oncology", "肿瘤"],
  ["cardiology", "心力衰竭"],
  ["neurology", "卒中"],
  ["psychiatry", "抑郁"],
  ["endocrinology", "糖尿病"],
  ["respiratory", "哮喘"],
  ["gastroenterology", "溃疡性结肠炎"],
  ["rheumatology", "类风湿关节炎"],
  ["infectious", "肝炎"],
  ["nephrology", "慢性肾脏病"],
];

const ROOT = nodeRepl.cwd;
const SITE = "cn_chictr";
const OUT_DIR = ROOT + "/data/browser/" + SITE + "/" + (MODE === "base" ? "base" : QUERY);

const browserPluginRoot = process.env.ZCODE_PLUGIN_ROOT ?? process.env.CLAUDE_PLUGIN_ROOT;
if (!browserPluginRoot) throw new Error("Browser plugin root is unavailable in the node_repl host");
const { join } = await import("node:path");
const { pathToFileURL } = await import("node:url");
const { setupBrowserRuntime } = await import(pathToFileURL(join(browserPluginRoot, "scripts", "browser-client.mjs")).href);
await setupBrowserRuntime({ globals: globalThis });

// 1. Открываем сайт: браузер проходит проверку, страница получает право запрашивать данные
const tab = await agent.browsers.open("https://www.chictr.org.cn/searchproj.html");
await tab.playwright.waitForLoadState({ state: "domcontentloaded" });
await tab.playwright.waitForTimeout(5000);

const wanted = MODE === "base"
  ? (SPHERES === "all" ? BASE_SPHERES : SPHERES.split(",").map((s) => [s.trim(), (BASE_SPHERES.find((x) => x[0] === s.trim()) || [])[1]]))
  : [[null, QUERY]];

// 2. Запускаем в самой странице поиски и карточки теми же запросами, что делает сайт
await tab.playwright.evaluate(({ targets, cardsPerTarget, base }) => {
  window.__job = { done: false };
  (async () => {
    const started = Date.now();
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const blank = {
      title: "", officialname: "", subjectid: "", regstatus: "", regno: "", secondaryid: "", applier: "",
      studyleader: "", createyear: "", sponsor: "", secsponsor: "", sourceofspends: "", studyailment: "",
      studyailmentcode: "", studytype: "", studystage: "", studydesign: "", recruitmentstatus: "", gender: "",
      agreetosign: "", measure: "", country: "", province: "", city: "", institution: "", institutionlevel: "",
      intercode: "", ethicalcommitteesanction: "", whetherpublic: "", minstudyexecutetime: "", maxstudyexecutetime: "",
      btngo: "btn",
    };
    const files = {};   // folder/name → html
    const summary = []; // по одному запросу
    try {
      for (const [sphere, term] of targets) {
        if (!term) { summary.push({ sphere, ошибка: "нет термина сферы" }); continue; }
        const folder = base ? sphere + "/" : "";  // в режиме base на сферу — своя папка
        const params = new URLSearchParams(blank); params.set("title", term);
        const resp = await fetch("searchproj.html?" + params.toString(), { credentials: "include" });
        const listHtml = await resp.text();
        const doc = new DOMParser().parseFromString(listHtml, "text/html");
        const items = []; const seen = new Set();
        for (const a of doc.querySelectorAll("a[href*='showproj.html?proj=']")) {
          const proj = (a.getAttribute("href").match(/proj=(\d+)/) || [])[1];
          if (!proj || seen.has(proj)) continue; seen.add(proj); items.push({ proj });
        }
        const counter = ((doc.body?.innerText || "").match(/共检索到\s*([\d,]+)\s*个/) || [])[1] ?? null;
        const entry = { сфера: sphere, слово: term, http: resp.status, всего: counter, строк: items.length, карточек: 0 };
        if (resp.status !== 200) { entry.ошибка = "список: HTTP " + resp.status; summary.push(entry); continue; }
        if (!items.length) { entry.ошибка = "по слову ничего не найдено"; summary.push(entry); continue; }
        files[folder + "list.html"] = listHtml;
        for (const item of items.slice(0, cardsPerTarget)) {
          await sleep(1500);
          const r = await fetch("showproj.html?proj=" + item.proj, { credentials: "include" });
          if (r.status === 200) { files[folder + "detail_" + item.proj + ".html"] = await r.text(); entry.карточек += 1; }
        }
        summary.push(entry);
        await sleep(1500);
      }
      window.__job = { done: true, summary, files, seconds: Math.round((Date.now() - started) / 1000) };
    } catch (err) { window.__job = { done: true, summary, files, error: String(err), seconds: Math.round((Date.now() - started) / 1000) }; }
  })();
  return "started";
}, { targets: wanted, cardsPerTarget: CARDS_PER_SPHERE, base: MODE === "base" });

// 3. Ждём окончания и забираем результат
for (let i = 0; i < 50; i++) {
  await tab.playwright.waitForTimeout(2000);
  if (await tab.playwright.evaluate(() => window.__job && window.__job.done)) break;
}
const job = await tab.playwright.evaluate(() => window.__job);

// 4. Сохраняем сырьё в файлы — разбирать его будет скрипт радара
const fs = await import("node:fs/promises");
const out = { сайт: SITE, режим: MODE, секунд: job ? job.seconds : null, запросы: job ? job.summary : null };
if (!job || !job.done) {
  out.ошибка = "страница не завершила работу за отведённое время";
} else if (job.error) {
  out.ошибка = job.error;
} else {
  for (const [name, text] of Object.entries(job.files)) {
    const path = OUT_DIR + "/" + name;
    await fs.mkdir(path.slice(0, path.lastIndexOf("/")), { recursive: true });
    await fs.writeFile(path, text, "utf8");
  }
  out.файлов = Object.keys(job.files).length;
  out.каталог = OUT_DIR;
}
nodeRepl.write(JSON.stringify(out, null, 1));
