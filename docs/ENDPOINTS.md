# Эндпоинты LinkedIn (guest, без логина)

Найдены через DevTools → Network на `linkedin.com/jobs/search` без авторизации. Проверено 2026-11-13.

Общие заголовки: обычный браузерный `User-Agent` + `Accept-Language: en-US`. Cookies и токены не нужны.

## 1. Поиск вакансий

```
GET https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search
    ?keywords=Python%20Developer&location=United%20States&geoId=103644278&start=0
```

- Ответ - HTML-фрагмент: список `<li>` с карточками `div.base-search-card[data-entity-urn="urn:li:jobPosting:{id}"]`.
- Поля карточки:
  - id (`data-entity-urn`);
  - title (`.base-search-card__title`);
  - компания (`.base-search-card__subtitle a`, ссылка `/company/{slug}`);
  - локация (`.job-search-card__location`);
  - дата (`time[datetime]`);
  - логотип (`img[data-delayed-url]`);
  - зарплата (`.job-search-card__salary-info`, если указана);
  - url (`a.base-card__full-link`).
- **10 карточек на страницу.** `start` - смещение по записям, а не номер страницы: `start=25` пересекается с `start=20`, поэтому шаг 10.
- **Потолок выдачи 1000:** последний валидный `start=990`, при `start>=1000` приходит **HTTP 400**.
- Пустая страница - 200 и ~26 байт (`<!DOCTYPE html>` без карточек). Внутри выдачи такие ответы иногда бывают случайно (на `start=500` пришёл пустой ответ, повтор вернул 10 карточек), поэтому пустую страницу нужно повторять 1-2 раза, прежде чем считать выдачу законченной.

### Фильтры (что реально работает в guest API)

| Параметр | Работает | Комментарий |
|---|---|---|
| `geoId` + `location` | да | страна, штат, метро-зона, город |
| `f_TPR=r{секунды}` | да | любое окно: `r3600`, `r86400`, `r604800`, `r2592000`. Окна кумулятивные («за последние N сек») |
| `f_E` (опыт), `f_WT` (remote/hybrid), `f_JT` (тип занятости), `sortBy` | **нет** | выдача идентична запросу без фильтра |

Счётчик «N results» есть только на публичной странице `/jobs/search` (`.results-context-header__job-count`), но он грубый («11,000+», «5,000+») и не реагирует на фильтры. Поэтому для слайсера не используем. Признак переполнения среза: выдача дошла до `start=990` и он непустой.

### Слайсинг (обход лимита 1000)

Пример для «Python Developer»:

- USA целиком: больше 11k, упирается в потолок;
- Texas за 24 ч (`r86400`): ~500;
- Texas за неделю (`r604800`): упирается в потолок 1000.

Стратегия (`jobs/services/slicer.py`):

1. Страна целиком → если упёрлись в потолок, дробим по штатам (`jobs/data/us_states.json`, 51 geoId).
2. Штат → если переполнен, сужаем окно `f_TPR`: 30 дней → 7 дней → 1 день.
3. Срез, переполненный и за 1 день, дальше не дробится (в логе предупреждение). На прогоне по США таких не было: 98 срезов, все дочитаны до конца.

Пересечения срезов не страшны: upsert по `linkedin_job_id`.

## 2. Детали вакансии

```
GET https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{jobId}
```

HTML ~35-60 KB. Поля:

| Поле | Селектор |
|---|---|
| title | `h2.top-card-layout__title` |
| компания + ссылка | `a.topcard__org-name-link` (→ slug) |
| локация | `span.topcard__flavor--bullet` |
| давность публикации | `.posted-time-ago__text` («7 hours ago») |
| кол-во откликов | `.num-applicants__caption` («Over 200 applicants») |
| описание (HTML) | `div.show-more-less-html__markup` |
| Seniority level / Employment type / Job function / Industries | `li.description__job-criteria-item` (h3 = ключ, span = значение) |
| зарплата | `.salary`, `.compensation__salary` (если указана) |
| способ отклика | наличие `apply-button__offsite` (внешний сайт) / Easy Apply |

- Прямая ссылка на внешний сайт для отклика скрыта за логином (кнопка открывает sign-in modal), поэтому сохраняем только тип отклика.
- Публичная страница `/jobs/view/{id}` для гостя JSON-LD `JobPosting` больше не содержит, нового не даёт и весит ~330 KB. Не используем.
- Закрытая вакансия отдаётся с плашкой «No longer accepting applications», удалённая - 404. Обе сохраняются со статусом `closed` (на прогоне 95 из 5087).

## 3. Компания

```
GET https://www.linkedin.com/company/{slug}
```

- JSON-LD `Organization`: name, url, sameAs (сайт), logo, description, numberOfEmployees (точное число), address (street, locality, region, postalCode, country), slogan.
- Блок About (`div[data-test-id^="about-us__"]`): website, industry, size («51-200 employees»), headquarters, organizationType, foundedOn, specialties.
- Подписчики: `h3.top-card-layout__first-subline` («Tampa, Florida 1,668 followers»).
- **Самое защищённое место:** 2 из 4 запросов подряд получили **HTTP 999**. Повтор через ~15 сек частично проходит. Голый curl без заголовков получил 403 с Cloudflare-челленджем.

  Решение: отдельная очередь компаний с бОльшими задержками (5-10 сек), при 999 - пауза и повтор позже. Челленджи не обходим. Если страница компании недоступна, остаются данные из вакансии: name, slug, url, logo, industries.

## 4. geoId (typeahead)

```
GET https://www.linkedin.com/jobs-guest/api/typeaheadHits
    ?origin=jserp&typeaheadType=GEO&geoTypes=COUNTRY_REGION&query=Germany
```

- JSON: `[{"id": "101282230", "type": "GEO", "displayName": "Germany"}, ...]`.
- `geoTypes`: `COUNTRY_REGION`, `ADMIN_DIVISION_1` (штат), `ADMIN_DIVISION_2` (округ), `MARKET_AREA` (метро), `POPULATED_PLACE` (город).
- Собрано: `jobs/data/countries.json` (20 стран), `jobs/data/us_states.json` (51). USA = `103644278`.
- Typeahead один раз отдал 429 на ~20-й запрос подряд, через 30 сек отработал.

## Лимиты и баны (без прокси)

| Эндпоинт | Наблюдение |
|---|---|
| search | 80 запросов подряд с интервалом ~1.6 сек - все 200, банов нет |
| jobPosting | ~10 запросов с интервалом 2-3.5 сек - все 200 |
| company | 999 на каждом втором запросе даже с паузой 2-3 сек |
| typeahead | 429 после ~20 запросов с интервалом ~2 сек |

Коды бана: **429**, **999** (LinkedIn), **403** с «Just a moment...» (Cloudflare), редирект на `/authwall` или `/login`. Все обрабатываем одинаково: пауза с экспоненциальным ростом, после N подряд - остановка с сохранением прогресса и повтор позже.

## Fixtures

`jobs/tests/fixtures/`:

- `search_page.html` - 10 карточек;
- `search_empty.html` - пустая страница;
- `job_detail.html`, `job_detail_2.html` - детали вакансий;
- `company_full.html` - малая компания, есть founded и followers;
- `company_large.html` - крупная компания (CGI).
