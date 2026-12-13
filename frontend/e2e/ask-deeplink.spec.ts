/**
 * «Год назад» проверяется АДРЕСОМ, а не глазами (D-36, ASK-04).
 *
 * **Почему это нельзя проверить в jsdom.** Всё, ради чего файл существует, —
 * про раскладку и про настоящий браузер: доехала ли прокрутка до цели, не
 * прыгнула ли лента при догрузке вверх, сколько акцентных рельсов ВИДНО на
 * экране одновременно. jsdom не раскладывает ничего из этого.
 *
 * **Профиль сида — объявленное предусловие** (`e2e/fixtures.ts`, D-76): на
 * неверном профиле сьют падает с текстом про профиль, а не краснеет здесь по
 * непонятной причине. Учётка выбирается ПРОЕКТОМ (`playwright.config.ts`), а не
 * читается из окружения по месту, — оба свойства унаследованы от плана `02-03`
 * и здесь не переизобретаются.
 *
 * **Адрес фрагмента добывается продуктовой поверхностью, а не подсаживается.**
 * `GET /api/search?q=` (план `02-09`) отдаёт строки «В истории» вместе с
 * `span_id` — тем самым, который стоит в ссылке из ответа модели. Значит
 * проверяется ровно та ссылка, которую человек получит, а не сочинённая тестом.
 *
 * **Счётчик акцентных рельсов сужен до ВИДИМЫХ (`checkVisibility`).** Несужённый
 * счётчик возвращал `1` на сломанном экране, и это сужение доказано срывом в
 * плане `01-23`. Раскрытое событие ровно одно (D-66), поэтому и рельс на экране
 * обязан быть один — но узел, считающий узлы в DOM, зелен и тогда, когда второй
 * рельс лежит в невидимой строке виртуализатора.
 */

import type { Page } from '@playwright/test'
import { execSync } from 'node:child_process'

import {
  ACCEPTANCE_ENVELOPE,
  MISSING_CONTOUR_SQL,
  contourSql,
  expect,
  hasContourSql,
  signIn,
  test,
} from './fixtures'

test.describe.configure({ mode: 'serial' })

/**
 * Частотное слово корпуса: тема «Сроки приёмки {этап}» стоит у КАЖДОЙ карточки
 * сида (`seed/noise.py`). То же слово берёт `history-search.spec.ts`.
 */
const FREQUENT = 'приёмки'

/** Идентификатор несуществующего фрагмента: форма верная, строки нет. */
const ABSENT_SPAN = '00000000-0000-4000-8000-000000000000'

/**
 * Версия нарезки, которой в продукте нет: её кладёт только этот узел.
 *
 * Команда доступа к БД контура объявлена ПРЕДУСЛОВИЕМ в `fixtures.ts`
 * ({@link contourSql}) — там же, где четыре остальных, — и там же назван
 * адресат её прогона. Читать переменную окружения по месту значило бы держать
 * пятое условие сьюта необъявленным: ровно так и было до плана `02-20`.
 */
const REBUILD_VERSION = 'e2e-rebuild'

interface Match {
  readonly client_id: string
  readonly event_id: string
  readonly source_id: string
  readonly span_id: string | null
  readonly occurred_at: string
}

/**
 * САМАЯ СТАРАЯ строка «В истории», у которой есть фрагмент.
 *
 * Самая старая, а не первая попавшаяся, и это не вкус: критерий фазы говорит про
 * письмо ГОДИЧНОЙ давности, а у свежего письма нет ленты выше него — то есть
 * узел про догрузку вверх проверял бы пустоту и был бы зелёным по той же
 * причине, по которой зелен выключенный гейт.
 *
 * Запрос идёт из браузера, а не node'овым клиентом: cookie сессии выдаётся с
 * `Secure`, и по http node её не отправляет вовсе (разбор — в `fixtures.ts`).
 */
async function firstMatchWithSpan(page: Page): Promise<Match> {
  const found = await page.evaluate(async (query) => {
    const response = await fetch(`/api/search?q=${encodeURIComponent(query)}&history_limit=20`, {
      credentials: 'include',
    })
    if (!response.ok) return { error: response.status }
    const body = (await response.json()) as { history?: { items?: Match[] } }
    const items = (body.history?.items ?? [])
      .filter((item) => item.span_id !== null)
      .sort((left, right) => left.occurred_at.localeCompare(right.occurred_at))
    return { match: items[0] ?? null, seen: items.length }
  }, FREQUENT)

  expect(
    'error' in found ? `поиск ответил ${String(found.error)}` : 'ok',
    'поиск по истории обязан отвечать: без него адреса фрагмента взять неоткуда',
  ).toBe('ok')
  const match = 'match' in found ? found.match : null
  expect(match, `среди строк «В истории» нет ни одной с фрагментом (${FREQUENT})`).not.toBeNull()
  return match as Match
}

/** Открыть карточку по адресу фрагмента — так, как её откроет человек по ссылке. */
async function openSpan(page: Page, match: Pick<Match, 'client_id'>, span: string) {
  await page.goto(`/clients/${match.client_id}?span=${span}`)
}

const feedItem = (page: Page) => page.locator('[data-slot="feed-item"]')
const openedSource = (page: Page) => page.locator('[data-slot="source-viewer"]')
const quote = (page: Page) => page.locator('[data-slot="source-quote"]')

/**
 * Геометрия прокрутки ленты.
 *
 * Считать СТРОКИ в DOM для наблюдения за догрузкой нельзя: их число задано
 * окном виртуализатора плюс `overscan` и от длины списка не зависит вовсе.
 * Первая редакция узла ждала их роста — вставка происходила, а узел её не
 * видел.
 */
async function feedGeometry(page: Page): Promise<{
  readonly scrollTop: number
  readonly scrollHeight: number
  readonly clientHeight: number
}> {
  return page.evaluate(() => {
    const feed = document.querySelector('[data-slot="history-feed"]')
    const nodes =
      feed === null ? [] : ([feed, ...feed.querySelectorAll('*')] as HTMLElement[])
    const scroller = nodes.find((node) => node.scrollHeight > node.clientHeight + 10)
    return {
      scrollTop: scroller?.scrollTop ?? -1,
      scrollHeight: scroller?.scrollHeight ?? -1,
      clientHeight: scroller?.clientHeight ?? -1,
    }
  })
}

/**
 * Верх раскрытого источника относительно кадра. По нему и меряется «прыжок».
 *
 * Повторяющееся утверждение, а не один замер (`01-REVIEW § WR-11`): узел уже в
 * DOM раньше, чем у него появляется коробка, — виртуализатор в этот момент
 * досчитывает смещение. Один замер проверял бы момент, а не положение.
 */
async function openedTop(page: Page): Promise<number> {
  let top = Number.NaN
  await expect
    .poll(
      async () => {
        const box = await openedSource(page).first().boundingBox()
        if (box !== null) top = box.y
        return box !== null
      },
      { timeout: 10_000, message: 'раскрытого источника нет на экране — прыжок мерить не на чем' },
    )
    .toBe(true)
  return top
}

function sql(statement: string): string {
  // Команда берётся у РЕЗОЛВЕРА, а не у переменной: правило «пустая = незаданная»
  // живёт одним домом в `fixtures.ts` (`IN-02`). Прежняя форма читала
  // `CONTOUR_SQL === undefined` здесь и `!== undefined` там — два чтения одной
  // переменной с разным правилом, из-за которых пустая команда доезжала до
  // `execSync` вместо пропуска с объявленной причиной.
  const command = contourSql()
  if (command === null) throw new Error(MISSING_CONTOUR_SQL)
  return execSync(command, { input: statement, encoding: 'utf8' }).trim()
}

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
})

test('приход на холодную доводит до цели за НОЛЬ действий — на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  const match = await firstMatchWithSpan(page)

  /*
    ПЕРВАЯ ПОЛОВИНА пункта 4 § Density Acceptance на ОБОИХ разрешениях конверта
    (план `02-77`). Разрешения берутся из общего дома `ACCEPTANCE_ENVELOPE`
    (`e2e/fixtures.ts`), а не литералами: одно число в четырёх домах — то, против
    чего в этом репозитории заведён отдельный сторож.

    ВЬЮПОРТ СТАВИТСЯ ДО ПРИХОДА, И ПРИХОД ПОВТОРЯЕТСЯ ЦЕЛИКОМ. Здесь перезагрузка
    не помеха, а СУТЬ: предмет пункта — приход «на холодную», то есть по адресу и
    без предыстории. Смена вьюпорта на уже доехавшей странице измеряла бы
    поведение прокрутки, посчитанное для другой высоты окна.

    ПОЧЕМУ ВТОРОЕ РАЗРЕШЕНИЕ НЕ ЭКВИВАЛЕНТНО ПЕРВОМУ. На 720px в окно влезает
    меньше строк ленты, и «доводит до цели» проверяется в условии, где цель может
    оказаться за краем кадра: нижняя кромка проверяется против ВЫСОТЫ ЭТОГО окна, а
    не против 900 литералом. Литерал 900 в прежней редакции делал утверждение
    бессмысленным на любом другом вьюпорте — оно было бы слабее ровно на разницу
    высот.

    «НОЛЬ ДЕЙСТВИЙ» — свойство ТЕЛА этого узла, и проверяется он грепом, а не
    утверждением: между `openSpan` (переход по адресу) и утверждениями ниже нет ни
    одного `click`, `press`, `fill` или `wheel`. Число печатается рядом с замером,
    чтобы читатель вывода видел его вместе с остальными.
  */
  for (const [at, viewport] of ACCEPTANCE_ENVELOPE.entries()) {
    const where = `вьюпорт ${viewport.width}x${viewport.height}`
    /*
      Мягкая форма для ПЕРВОГО разрешения: жёсткая бросает, и красное на эталонном
      скрыло бы исход второго целиком, тогда как отказ обязан назвать ОБА.
    */
    const check = at === 0 ? expect.soft : expect

    await page.setViewportSize(viewport)
    await openSpan(page, match, match.span_id as string)

    // Событие раскрыто само, фрагмент подсвечен, и всё это — без единого клика.
    await check(openedSource(page), `${where}: раскрытого события нет`).toHaveCount(1)
    await check(quote(page), `${where}: цитаты фрагмента не видно`).toBeVisible()
    await check(quote(page).locator('mark'), `${where}: подсветки фрагмента нет`).toHaveCount(1)
    await check(quote(page).locator('mark'), `${where}: подсветка пуста`).not.toBeEmpty()

    /*
      Пятый шаг § Deep-link: фокус там же, где взгляд.

      Повторяющееся утверждение вместо одного замера (`01-REVIEW § WR-11`):
      прокрутка к цели асинхронна, строка приезжает в окно виртуализатора не тем
      же кадром, что ответ сервера, и один замер проверял бы скорость машины
      наравне с переводом фокуса.
    */
    await expect
      .poll(
        () =>
          page.evaluate(() => ({
            slot: document.activeElement?.getAttribute('data-slot') ?? '',
            text: document.activeElement?.textContent ?? '',
          })),
        { message: `${where}: фокус не на раскрытом источнике` },
      )
      .toEqual({ slot: 'toggle-source', text: 'Свернуть' })

    // Целевое событие видно, а не «где-то в ленте».
    const box = await openedSource(page).first().boundingBox()
    console.log(
      `[02-77] ${where}: цель доведена за 0 действий человека; верх раскрытого события ` +
        `${(box?.y ?? -1).toFixed(1)}px при высоте окна ${viewport.height}px`,
    )
    check(box, `${where}: раскрытый источник за пределами кадра`).not.toBeNull()
    check(box?.y ?? -1, `${where}: цель ушла за ВЕРХ кадра`).toBeGreaterThanOrEqual(0)
    check(
      box?.y ?? 10_000,
      `${where}: цель ушла за НИЗ кадра — в окно этой высоты она не попала`,
    ).toBeLessThan(viewport.height)
  }
})

test('ссылка переживает пересборку индекса (ASK-04)', async ({ page }) => {
  // Предусловие объявлено в `fixtures.ts` вместе с четырьмя остальными; здесь
  // узел только спрашивает, выполнено ли оно, и текст пропуска берёт оттуда же.
  test.skip(!hasContourSql(), MISSING_CONTOUR_SQL)

  const match = await firstMatchWithSpan(page)
  const span = match.span_id as string

  await openSpan(page, match, span)
  const before = await quote(page).locator('mark').innerText()
  expect(before.length).toBeGreaterThan(0)

  /*
    Пересборка: строки НОВОЙ версии ложатся РЯДОМ со старыми, старые не
    трогаются. Именно это свойство и делает ссылку вечной (`0003_domain_shape`:
    уникальности по `(source_id, ord)` нет, и это требование, а не пропуск).

    Копирование идёт через временную таблицу, а не перечислением колонок:
    состав `content_span` менялся в фазе 2 (ревизия `0008`), и узел, знающий
    список колонок наизусть, краснел бы на следующей же правке схемы по причине,
    к ASK-04 отношения не имеющей.
  */
  sql(`
    begin;
    create temp table _rebuilt on commit drop as
      select * from public.content_span
       where source_id = '${match.source_id}' and chunker_version <> '${REBUILD_VERSION}';
    update _rebuilt set id = gen_random_uuid(), chunker_version = '${REBUILD_VERSION}';
    insert into public.content_span select * from _rebuilt;
    commit;
  `)

  const versions = sql(
    `select chunker_version, count(*) from public.content_span
      where source_id = '${match.source_id}' group by chunker_version order by chunker_version;`,
  )
  // Обе версии на месте, и старая не потеряла ни строки: «рядом», а не «вместо».
  expect(versions).toContain(REBUILD_VERSION)
  expect(versions.split('\n').length).toBeGreaterThan(1)

  // ТОТ ЖЕ адрес — та же подсвеченная цитата.
  await openSpan(page, match, span)
  await expect(quote(page)).toBeVisible()
  expect(await quote(page).locator('mark').innerText()).toBe(before)

  /*
    Сегмент «ссылка на прежнюю версию нарезки» здесь НЕ проверяется, и это не
    упущение узла. Активная версия нарезки живёт в
    `backend/src/corecrm/app/chunking.py` и ни в одну поверхность API не
    выведена: браузеру сравнивать версию спана не с чем. Отметка реализована в
    `SourceViewer` и покрыта узлами по проп; поставить её без знания активной
    версии значило бы сказать про нарезку то, чего мы не знаем. Ограничение
    вынесено владельцу в `02-10-SUMMARY.md`.
  */
})

test('промах ссылки даёт обычную ленту и одну строку-метку', async ({ page }) => {
  const match = await firstMatchWithSpan(page)
  await openSpan(page, match, ABSENT_SPAN)

  const miss = page.locator('[data-slot="span-miss"]')
  await expect(miss).toHaveCount(1)
  await expect(miss).toHaveText('Фрагмент не найден. Возможно, ссылка устарела.')

  // Лента при этом на месте и начата с начала, а раскрытого нет ничего.
  await expect(feedItem(page).first()).toBeVisible()
  await expect(openedSource(page)).toHaveCount(0)
})

test('акцентный рельс цитаты — не больше одного ВИДИМОГО в любой момент', async ({ page }) => {
  const match = await firstMatchWithSpan(page)
  await openSpan(page, match, match.span_id as string)
  await expect(quote(page)).toBeVisible()

  /** Сколько рельсов ВИДНО. Сужение доказано срывом в плане `01-23`. */
  const visibleRails = () =>
    page
      .locator('[data-slot="source-quote"]')
      .evaluateAll((nodes) => nodes.filter((node) => node.checkVisibility()).length)

  /*
    Повторяющееся утверждение, а не один замер (`01-REVIEW § WR-11`):
    `reconcileScroll` досчитывает смещение по мере измерения реальных высот, и
    целевая строка успевает выйти из кадра и вернуться. Один замер посреди этого
    проверял бы момент, а не свойство.
  */
  await expect.poll(visibleRails).toBe(1)

  // И при переключении между двумя раскрытыми: раскрытие второго сворачивает
  // первое (D-66), поэтому второго рельса не появляется даже на кадр.
  const others = page.locator('[data-slot="toggle-source"]', { hasText: 'Показать исходник' })
  if ((await others.count()) > 0) {
    await others.first().click()
    await expect(page.locator('[data-slot="source-viewer"]')).toHaveCount(1)
    await expect.poll(visibleRails).toBeLessThanOrEqual(1)
  }
})

test('догрузка вверх не двигает то, что человек видит — на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  const match = await firstMatchWithSpan(page)

  /*
    Слушатель ставится ДО перехода: если догрузка вверх начинается сама, она
    начинается сразу по отрисовке окна вокруг цели.

    ПРЕЖНЯЯ ПОСЫЛКА ЭТОГО УЗЛА ОПРОВЕРГНУТА ЗАМЕРОМ (план `02-77`), и записано это
    здесь, потому что иначе следующий читатель будет искать дефект не там. Прежний
    текст утверждал: «догрузка вверх начинается сама… четыре запроса `after=` в
    первую секунду… ждать „прокрутите вверх, тогда догрузится“ бессмысленно».
    Сегодняшний прогон даёт НОЛЬ запросов `after=` на ОБОИХ приёмочных разрешениях,
    и узел краснеет на собственном предусловии. Дословный адрес снятой посылки —
    `git show 588f5b3:frontend/e2e/ask-deeplink.spec.ts`.

    ПОЧЕМУ НОЛЬ — снято пробником, а не выведено: окно вокруг цели отдаёт
    `newer_cursor` НЕПУСТЫМ (то есть страницы новее цели существуют), но приходит
    оно с `target_index` 25 из 40 элементов. Лента открывается прокрученной К ЦЕЛИ,
    строка с индексом 0 в окно виртуализатора не попадает вовсе, и `loadNewer`
    (`HistoryFeedPanel.tsx`) не вызывается никем. То есть догрузка вверх на этом
    дереве требует ровно того, что прежний текст называл бессмысленным, — САМОЙ
    ПРОКРУТКИ ВВЕРХ, которой этот узел не делает.

    ЭТО НАХОДКА С АДРЕСАТОМ, А НЕ ПРЕДМЕТ ЭТОГО ПЛАНА. План `02-77` добавляет
    пункту 6 второй приёмочный вьюпорт; заставить узел прокручивать три страницы
    (как говорит § Density Acceptance п. 6 дословно) значит ПЕРЕДЕЛАТЬ то, что узел
    измеряет: после прокрутки вверх цель уходит вниз за кадр НАМЕРЕННО, и оба
    утверждения про кромки кадра теряют смысл в их нынешней форме. Такому узлу нужен
    свой предмет наблюдения (позиция ВИДИМОЙ строки против вставленной высоты), то
    есть отдельный план. Допуск 36px и оба утверждения здесь НЕ ослаблены и не
    расширены.

    Регистрация ОДНА на узел, а счёт обнуляется в начале каждого прохода: второй
    слушатель на той же странице считал бы одни и те же запросы дважды.
  */
  const upward: string[] = []
  /*
    ВСЕ запросы ленты собираются РЯДОМ с догрузками вверх, и это не украшение
    вывода. Отказ «ни одного запроса догрузки вверх» сам по себе не отличает три
    разных состояния: лента не запрашивалась вовсе, лента запрашивалась и вернула
    окно БЕЗ курсора новее (тогда `loadNewer` не вызывается по построению —
    `HistoryFeedPanel.tsx`, `loaded?.newerCursor == null`), либо параметр
    догрузки переименован и фильтр устарел. Печатать надо то, что различает.
  */
  const feedRequests: string[] = []
  page.on('request', (request) => {
    const url = request.url()
    if (url.includes('/history')) feedRequests.push(url)
    if (url.includes('after=')) upward.push(url)
  })

  /*
    ДВА ВЬЮПОРТА ИЗ ОБЩЕГО ДОМА (план `02-77`): § Density Acceptance п. 6 объявлен
    на приёмочном конверте вместе со всей секцией, а мерился на одном разрешении из
    `beforeEach` — то есть на 1280×720 догрузку вверх не проверял никто.

    ВЬЮПОРТ СТАВИТСЯ ДО ПРИХОДА, И ПРИХОД ПОВТОРЯЕТСЯ ЦЕЛИКОМ — выбор предметный, а
    не стилистический, и он ПРОТИВОПОЛОЖЕН выбору пункта 3
    (`ask-stream.spec.ts`, плотная полоса), где вьюпорт меняется БЕЗ перезагрузки.
    Предмет здесь — поведение виртуализатора при догрузке, а оно зависит от того,
    СКОЛЬКО СТРОК влезло в окно на момент прихода: окно виртуализатора и его
    `overscan` считаются от высоты кадра, и вместе с ними меняется число страниц,
    которые лента дотягивает сама. Сменить вьюпорт на уже доехавшей странице значило
    бы измерить компенсацию сдвига, посчитанную для ДРУГОЙ высоты окна, и назвать это
    поведением на втором разрешении.

    ЧИСЛО СТРАНИЦ ДОГРУЗКИ НЕ ЗАДАЁТСЯ УЗЛОМ ВОВСЕ, и это надо знать заранее: узел
    ждёт, пока лента новее цели исчерпается сама, и печатает, сколько страниц пришло.
    Пункт 6 говорит про «вверх на 3 страницы»; здесь это не параметр, а НАБЛЮДЕНИЕ, и
    менять его этот план не имеет права — утверждение узла про отсутствие скачка, а
    не про число страниц.
  */
  for (const [at, viewport] of ACCEPTANCE_ENVELOPE.entries()) {
    const where = `вьюпорт ${viewport.width}x${viewport.height}`
    upward.length = 0
    feedRequests.length = 0

    await page.setViewportSize(viewport)
    await openSpan(page, match, match.span_id as string)
    await expect(openedSource(page)).toHaveCount(1)

    const opened = await openedTop(page)

    // Дождаться, пока догрузка ВВЕРХ закончится: тишина в 1.5 с без новых
    // запросов `after=` и означает, что лента новее цели исчерпана.
    let settled = upward.length
    for (let attempt = 0; attempt < 12; attempt += 1) {
      await page.waitForTimeout(500)
      if (upward.length === settled && attempt > 1) break
      settled = upward.length
    }

    /*
      ПРЕДУСЛОВИЕ ЗАМЕРА, И ОНО МЯГКОЕ НА ОБОИХ РАЗРЕШЕНИЯХ — в отличие от
      утверждений ниже, где мягкая форма стоит только на первом.

      Довод предметный: невыполненное ПРЕДУСЛОВИЕ — это «мерить нечего», а не
      «свойство сломано», и жёсткая форма здесь стоила бы чисел ВСЕХ последующих
      разрешений. Прогон `02-77` наблюдал ровно это: предусловие не выполнено на
      обоих вьюпортах, и при жёсткой форме второй вьюпорт не напечатал бы ни одного
      числа. Ослаблением это не является: мягкое утверждение валит узел так же, и
      вакуум зелёным не становится — без догрузок «смещение 0.0px» верно ПО
      ПОСТРОЕНИЮ, а не по свойству, и печать называет число догрузок рядом.
    */
    expect
      .soft(
        upward.length,
        `${where}: ни одного запроса догрузки вверх — мерить нечего. Запросы ленты, которые ` +
          `узел ВИДЕЛ (${feedRequests.length}): ${feedRequests.join(' | ') || 'ни одного'}`,
      )
      .toBeGreaterThan(0)

    const claim = (value: number, message: string) =>
      at === 0 ? expect.soft(value, message) : expect(value, message)

    const geometry = await feedGeometry(page)

    /*
      ГЛАВНОЕ УТВЕРЖДЕНИЕ, и оно про то, что видит человек.

      За время догрузки в ленту СВЕРХУ вставлены страницы новее цели — на этом
      контуре это тысячи пикселей содержимого (замер: высота ленты 22 264 →
      27 476, смещение прокрутки 19 771 → 25 027, то есть смещение выросло ровно
      на вставленное). Без компенсации сдвига смещение осталось бы прежним, и
      целевое письмо уехало бы вниз на всю высоту вставленного — то есть за кадр.

      Поэтому проверяется буквально: раскрытый источник по-прежнему НА ЭКРАНЕ и
      его положение не изменилось больше, чем на половину строки ленты.

      МЯГКАЯ ФОРМА ДЛЯ ПЕРВОГО РАЗРЕШЕНИЯ: жёсткая бросает, и красное на эталонном
      скрыло бы число второго, тогда как отказ обязан назвать ОБА.
    */
    const after = await openedTop(page)
    const drift = Math.abs(after - opened)

    console.log(
      `[D-62] ${where}: смещение раскрытого события за ${upward.length} догрузок вверх: ` +
        `${drift.toFixed(1)}px (верх ${opened.toFixed(1)} → ${after.toFixed(1)}; ` +
        `scrollTop ${geometry.scrollTop}, высота ленты ${geometry.scrollHeight}, ` +
        `окно ${geometry.clientHeight})`,
    )

    // Допуск — половина минимальной высоты строки ленты (72px): всё, что больше,
    // человек видит как рывок. Допуск ОДИН на оба разрешения: он выведен из высоты
    // строки ленты, а она от размера окна не зависит ни одним слагаемым.
    claim(drift, `${where}: раскрытое событие уехало на ${drift.toFixed(1)}px`).toBeLessThan(36)
    claim(after, `${where}: раскрытое событие ушло за верх кадра`).toBeGreaterThan(0)
    claim(after, `${where}: раскрытое событие ушло за низ кадра`).toBeLessThan(viewport.height)
  }
})

test('приход по ссылке не делает ни одного внешнего запроса', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.hostname !== 'localhost' && url.hostname !== '127.0.0.1') external.push(request.url())
  })

  const match = await firstMatchWithSpan(page)
  await openSpan(page, match, match.span_id as string)
  await expect(quote(page)).toBeVisible()

  await page.mouse.move(700, 500)
  await page.mouse.wheel(0, 2000)
  await page.waitForTimeout(300)

  expect(external).toEqual([])
})
