"""Реестр известных сайтов (доменов) парсинга.

Один сайт — одна запись SourceSpec. Новые домены добавляются сюда (порядок —
в SKILL.md, раздел «Как добавить домен»). Недоступные для прямого HTTP сайты тоже
стоят в реестре с access='blocked' и описанием блокера в notes — чтобы состояние
каждого известного домена было видно в `radar.py list`.

Поля отбора:
- sphere_lang — язык термина базовой сферы, который понимает поиск сайта;
- local_filter — сайт не ищет по словам, адаптер отбирает локально;
- sphere_mapped — сферы, которые адаптер отбирает собственным способом;
- user_query — сайт принимает произвольный запрос пользователя.
"""

from .domains.cde import collect_delivered as collect_cde
from .domains.chictr import collect_delivered as collect_chictr
from .domains.chinadrugtrials import collect_delivered
from .domains.eapo import DEFAULT_QUERY as EAPO_DEFAULT
from .domains.eapo import collect as collect_eapo
from .domains.fips import DEFAULT_QUERY as FIPS_DEFAULT
from .domains.fips import collect as collect_fips
from .domains.google_patents import DEFAULT_QUERY as GOOGLE_DEFAULT
from .domains.google_patents import collect as collect_google
from .domains.grls import DEFAULT_QUERY as GRLS_DEFAULT
from .domains.grls import collect as collect_grls
from .domains.ictrp import collect_with_prefix
from .domains.jrct import collect_trials
from .domains.mhlw import DEFAULT_QUERY as MHLW_DEFAULT, SPHERE_PREFIXES
from .domains.mhlw import collect_price_list
from .domains.pmda import collect_approvals
from .domains.rospatent import collect_patents
from .domains.zakupki import DEFAULT_QUERY as ZAKUPKI_DEFAULT
from .domains.zakupki import collect_purchases
from .domains.us import US_SOURCES
from .runner import BROWSER, SourceSpec

SOURCES: dict[str, SourceSpec] = {}


def _register(spec: SourceSpec) -> None:
    assert spec.id not in SOURCES, f"дубликат id источника: {spec.id}"
    SOURCES[spec.id] = spec


def _blocked_collect(query, fetcher, limit):  # не вызывается: run_source возвращает BLOCKED раньше
    raise RuntimeError("источник не подключён, см. notes в реестре")


for _us_source in US_SOURCES:
    _register(_us_source)


# --- Япония ---

_register(SourceSpec(
    id="jp_jrct",
    title="jRCT: реестр клинических исследований Японии",
    country="jp", kind="trials", access="api",
    collect=collect_trials,
    default_query="", timeout=180, delay=8,
    local_filter=True, user_query=True,
    notes="Прямой сайт jrct.mhlw.go.jp: поиск и карточка обычным GET (английская выдача). "
          "Базовый прогон берёт одну ленту свежих исследований за день и отбирает сферы по ней; "
          "запрос пользователя — прямой поиск. 26.11.2026 после серии автоматических поисков сайт "
          "закрыл поиск ответом 403 (CloudFront) — сайт просит не собирать данные массово. "
          "Лента свежих живьём не проверена. Домен rctportal.niph.go.jp из этой сети недоступен.",
))

_register(SourceSpec(
    id="jp_uminctr",
    title="UMIN-CTR: реестр клинических исследований Японии (через WHO ICTRP)",
    country="jp", kind="trials", access="api",
    collect=collect_with_prefix("JPRN-UMIN"),
    default_query="JPRN*", local_filter=True, user_query_local=True, user_query=True,
    notes="Прямой сайт UMIN не разведывался. Зеркало ICTRP неполное: 26.11.2026 в выгрузке 437 записей "
          "UMIN, все с обновлением 2026 года; названия только на английском, японские термины сфер "
          "ничего не находят. Отбор по сфере и по запросу — локальный.",
))

_register(SourceSpec(
    id="jp_mhlw",
    title="MHLW: прейскурант лекарств 薬価基準収載品目リスト",
    country="jp", kind="approvals", access="file",
    collect=collect_price_list,
    default_query=MHLW_DEFAULT, timeout=40, user_query=True,
    sphere_mapped=tuple(SPHERE_PREFIXES), window_mode="diff",
    notes="Ежемесячный Excel, качается Range-чанками (сервер обрывает соединение после ~16 КБ). "
          "Накопительный прейскурант: в недельное окно попадают только позиции, которых не было "
          "в прошлом срезе (window_mode='diff'); первый срез — базовый, со всеми позициями сферы. "
          "Показаний в файле нет. "
          "Сферы сопоставлены по составу групп кодов — предположение, см. domains/mhlw.py.",
))

_register(SourceSpec(
    id="jp_pmda",
    title="PMDA: список одобренных препаратов (List of Approved Drugs)",
    country="jp", kind="approvals", access="file",
    collect=collect_approvals,
    default_query="", user_query=True,
    sphere_lang="en", sphere_mapped=("oncology",),
    notes="Накопительный PDF 2004–2026; поисковик iyakuSearch рендерится только JS. "
          "Свежие одобрения — вверху среза. Проверено 26.11.2026.",
))

# --- Китай ---

_register(SourceSpec(
    id="cn_chictr",
    title="ChiCTR: китайский реестр клинических исследований",
    country="cn", kind="trials", access=BROWSER, collect=collect_chictr,
    default_query="",
    notes="Прямой сайт закрыт WAF для прямых запросов, настоящий браузер проходит. Работает "
          "схемой «браузер доставляет сырьё, скрипт разбирает»: сценарий browser/cn_chictr.deliver.js, "
          "затем run --source cn_chictr --from <каталог>. В реестре 135 251 исследование, поиск — по "
          "названию на китайском, 10 самых свежих на страницу; карточка на китайском и английском. "
          "Прежний канал через зеркало WHO ICTRP оставлен в коде (domains/ictrp.py): зеркало неполное "
          "и запрещено ВОЗ к коммерческому использованию. Проверено 26–27.11.2026.",
))

_register(SourceSpec(
    id="cn_nmpa",
    title="NMPA: платформа данных зарегистрированных препаратов",
    country="cn", kind="approvals", access="blocked", collect=_blocked_collect,
    default_query="",
    notes="Антибот RiverSecurity: HTTP 412 с JS-проверкой вместо данных; домен "
          "data.nmpa.gov.cn не существует, поиск на www.nmpa.gov.cn/datasearch. "
          "26.11.2026 встроенный браузер получает от сайта пустой документ даже после "
          "перезагрузки и долгого ожидания — антибот его не пропускает. Не обходился. "
          "Регистрации препаратов Китая покрывает каталог CDE (cn_cde).",
))

_register(SourceSpec(
    id="cn_cde",
    title="CDE: каталог зарегистрированных химических лекарств 化学药品目录集",
    country="cn", kind="approvals", access=BROWSER, collect=collect_cde,
    default_query="",
    notes="Сайт закрыт антиботом RiverSecurity для прямых запросов, настоящий браузер проходит. "
          "Работает схемой «браузер доставляет сырьё, скрипт разбирает»: сценарий "
          "browser/cn_cde.deliver.js, затем run --source cn_cde --from <каталог>. Без слова поиска "
          "отдаются самые свежие по дате одобрения (17 968 записей на 26.11.2026); поиск — по названию "
          "на китайском или английском и по действующему веществу. В карточке английское название, "
          "ингредиент, номер заявки, статус продаж. Охват — одна страница за вызов. Проверено 26.11.2026.",
))

_register(SourceSpec(
    id="cn_chinadrugtrials",
    title="chinadrugtrials: обязательный реестр клинических исследований Китая",
    country="cn", kind="trials", access=BROWSER, collect=collect_delivered,
    default_query="",
    notes="Сайт закрыт антиботом RiverSecurity для прямых запросов, настоящий браузер проходит. "
          "Работает схемой «браузер доставляет сырьё, скрипт разбирает»: агент выполняет сценарий "
          "из references/browser-delivery.md, затем run --source cn_chinadrugtrials --from <каталог>. "
          "Поиск — по болезни, препарату или компании; 20 свежих исследований на страницу; есть "
          "официальная выгрузка страницы в Excel. В карточке есть даты, заявитель, фаза, страны. "
          "Проверено 26.11.2026.",
))

# --- Россия ---

_register(SourceSpec(
    id="ru_zakupki",
    title="ЕИС закупки: закупки и контракты на лекарства",
    country="ru", kind="purchases", access="html",
    collect=collect_purchases,
    default_query=ZAKUPKI_DEFAULT, user_query=True,
    notes="Серверный HTML-поиск: объявления (до 5 страниц по pageNumber) и реестры контрактов 44-ФЗ и "
          "223-ФЗ с карточками и позициями (наименование, МНН, количество, цена; вкладка подгружает "
          "позиции фрагментом — адаптер читает и его). С началом недельного окна поиск датой размещения "
          "фильтруется на сайте; у контрактов даты следят из карточки. Запрос — МНН или торговое "
          "наименование, поэтому по сферам источник не ищет; базовый запрос «абиратерон» — пример, "
          "задайте под задачу. Поставщик договора 223-ФЗ в реестре не публикуется; телефоны и ФИО ИП "
          "в запись не берутся. Доработано 01.12.2026 («абиратерон»: объявления и контракты, закон и "
          "заказчик заполнены).",
))

_register(SourceSpec(
    id="ru_rospatent",
    title="Роспатент: Поисковая платформа",
    country="ru", kind="patents", access="key",
    collect=collect_patents,
    default_query="abiraterone", user_query=True, sphere_lang="en", key_env="ROSPATENT_API_KEY",
    notes="POST /patsearch/v0.2/search, без ключа отвечает 401. Ключ — в .env (ROSPATENT_API_KEY). "
          "НЕ ПРОВЕРЕНО: заголовок авторизации и структура ответа — адаптер перебирает варианты. "
          "01.12.2026 ключа у владельца нет (.env отсутствует). Пока ключа нет, патенты РФ берут запасные "
          "домены без ключа: ru_eapo (евразийские патенты и часть российских), ru_google_patents "
          "(поиск по названию с фильтром РФ), ru_fips (официальный статус по номеру).",
))

_register(SourceSpec(
    id="ru_google_patents",
    title="Google Patents: патенты РФ по названию (официальный статус — открытый реестр ФИПС)",
    country="ru", kind="patents", access="blocked", collect=collect_google,
    default_query=GOOGLE_DEFAULT, user_query=True, timeout=60,
    notes="Запасной путь без ключа Роспатента, закрыт антиботом: 01.12.2026 Google Patents отвечает "
          "страницей «Sorry… automated queries» (HTTP 503) на автоматические запросы к выдаче поиска "
          "(/xhr/query, фильтр country=RU). Не обходился. Адаптер написан и проверен разведкой (JSON с "
          "номером, названием, патентообладателем, датами и оценкой статуса; выданным патентам добавляется "
          "официальный статус из ФИПС) — включается доступом access='api', если владелец получит "
          "разрешение Google. По поручению владельца от 02.12.2026 выдача Google Patents разрешено смотреть "
          "вручную во встроенном браузере (один-два поиска за сеанс, без скриптов) — порядок в "
          "references/domains.md; найденные номера проверяются статусом через ru_fips. Данные по РФ "
          "запаздывают примерно на три месяца — только для досье. "
          "УСЛОВИЯ: внутренний адрес сервиса Google, условия использования запрещают автоматический "
          "доступ без разрешения. Изобретатели в запись не берутся.",
))

_register(SourceSpec(
    id="ru_fips",
    title="ФИПС: открытый реестр патентов — официальный статус по номеру",
    country="ru", kind="patents", access="html",
    collect=collect_fips,
    default_query=FIPS_DEFAULT, user_query=True, timeout=60,
    notes="Открытые реестры new.fips.ru/registers-web (реестр изобретений RUPAT), напрямую без капчи. "
          "Реестр ищет только по номеру регистрации, дате публикации или индексу МПК — по названию и "
          "патентообладателю поиска нет, поэтому запрос = номер патента (можно несколько через запятую). "
          "В карточке: патентообладатель, название, заявка и даты, МПК, статус и дата его изменения. "
          "Базовый запрос — пример номера, задайте под задачу. Авторы и адрес для переписки в запись "
          "не берутся. Проверено 01.12.2026.",
))

_register(SourceSpec(
    id="ru_grls",
    title="ГРЛС: государственный реестр лекарственных средств",
    country="ru", kind="approvals", access="html",
    collect=collect_grls,
    default_query=GRLS_DEFAULT, user_query=True, timeout=90,
    notes="Прямой ASP.NET WebForms без антибота (grls.roszdravnadzor.gov.ru не существует). Поиск хранится "
          "в сессии: POST формы → GET страницы результатов (таблица по дате регистрации по убыванию); "
          "карточка — держатель РУ, производители, АТХ; показания — из PDF инструкции (page-method "
          "AddInstrImg). Запрос — МНН, торговое наименование или номер РУ, поэтому по сферам источник "
          "не ищет; базовый запрос «абиратерон» — пример, задайте под задачу. Общего счётчика сайт "
          "не даёт: охват — одна страница (до --limit, максимум 100 строк). Проверено 01.12.2026.",
))

_register(SourceSpec(
    id="ru_cr",
    title="Клинические рекомендации Минздрава (cr.minzdrav.gov.ru)",
    country="ru", kind="guidelines", access="blocked", collect=_blocked_collect,
    default_query="",
    notes="SPA на Vue; в скриптах найдены адреса API apicr.minzdrav.gov.ru и "
          "apiapprovecr.minzdrav.gov.ru, но пути запросов не установлены. Проверено 26.11.2026.",
))

_register(SourceSpec(
    id="ru_emiss",
    title="ЕМИСС: статистика заболеваемости (fedstat.ru)",
    country="ru", kind="statistics", access="blocked", collect=_blocked_collect,
    default_query="",
    notes="Данные отдаются только после сессии JS-интерфейса; документированного API "
          "с ключом не найдено. Идентификатор показателя по заболеванию не установлен. "
          "Проверено 26.11.2026.",
))

_register(SourceSpec(
    id="ru_eapo",
    title="ЕАПВ: евразийские патенты на изобретения",
    country="ru", kind="patents", access="api",
    collect=collect_eapo,
    default_query="", user_query=True, sphere_lang="ru", timeout=60,
    notes="Открытый JSON-API приложения реестра (POST /pubservices/prod/inventions/patents/search), без ключа. "
          "Поиск — подстрока в названии (русском и латинском); для базовых сфер — русские термины с отбором "
          "публикаций за недельное окно на самом сайте. В записи: номера патента и заявки, название, заявители, "
          "даты подачи и публикации, МПК, статус (ACTIVE, INACTIVE…) и действие по РФ. Охват — одна страница "
          "выдачи (до --limit). Попадаются российские национальные патенты без карточки — неполный срез, не "
          "замена Роспатенту. Изобретатели и поверенные в запись не берутся. Проверено 01.12.2026.",
))
