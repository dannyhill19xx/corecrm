/**
 * Обе темы на новых поверхностях фазы 2 — приёмочный пункт 8 § Density Acceptance.
 *
 * ## Почему отдельный файл, а не узел в существующей спеке
 *
 * Пункт 8 идёт ПОПЕРЁК трёх поверхностей, и каждая из них живёт в своей спеке:
 * панель вопроса и ответа — `ask-stream.spec.ts`, раскрытый источник —
 * `ask-deeplink.spec.ts`, вторая группа ⌘K — `history-search.spec.ts`. Дописать
 * утверждение о палитре в любую из трёх значило бы поселить его там, где его
 * никто не будет искать, и сделать зелень пункта зависящей от того, какой файл
 * прогнали. Завязка входа и `mode: 'serial'` здесь те же, что у соседей.
 *
 * ## НАХОДКА, БЕЗ КОТОРОЙ ЭТОТ ФАЙЛ НЕ ЧИТАЕТСЯ: тему в продукте не ставит НИЧТО
 *
 * Тема реализована классом: `@custom-variant dark (&:is(.dark *))` и блок
 * `.dark { … }` в `src/styles/index.css` — полный зеркальный набор тех же имён
 * токенов. **Ни одна строка продуктового кода этот класс не добавляет:**
 * `grep -rn "classList" frontend/src | grep -c dark` → `0`, а единственный файл
 * во всём `src`, где вообще встречается `dark`, — сам `index.css` (две строки:
 * объявление варианта и блок токенов).
 *
 * Следствие, которое надо знать заранее: **продукт сегодня всегда рисуется
 * СВЕТЛОЙ темой**, потому что светлая стоит в `:root`, а тёмная — под классом,
 * которого никто не ставит. При этом § Color называет тёмную «дефолтом продукта»
 * и приводит её палитру ПЕРВОЙ колонкой. То есть расходятся не цвета, а
 * ЗАЯВЛЕНИЕ и ДЕРЕВО.
 *
 * **Узел ставит класс САМ, и это единственный способ предъявить пункт 8 на этом
 * дереве.** Заводить переключатель тем узел не имеет права: § Color называет обе
 * темы предметом ПРИЁМКИ (решение фазы 1), а не функцией фазы 2, поэтому вопрос
 * «нужен ли переключатель в продукте» адресуется ВЛАДЕЛЬЦУ, а не решается
 * спекой. Находка записана в SUMMARY плана `02-78` с адресатом.
 *
 * ## Что здесь утверждается — три группы, и третья есть невакуумность
 *
 * 1. **Обе темы отрисованы:** ключевые слоты каждой поверхности найдены и видимы
 *    и в светлой, и в тёмной. Это буквально «визуально прогнаны» пункта 8,
 *    переведённое в наблюдаемое.
 * 2. **Текст не совпадает с фоном** ни на одной поверхности ни в одной теме —
 *    включая блок цитаты, `<mark>` подсветки и моноширинную строку версии.
 *    Совпадение цвета текста с цветом фона есть невидимый текст, то есть самый
 *    дешёвый способ «пройти» проверку тёмной темы.
 * 3. **НЕВАКУУМНОСТЬ: вычисленные цвета РАЗЛИЧАЮТСЯ между темами.** Без этого
 *    утверждения узел зелен при теме, которая не применилась ВОВСЕ, — а именно
 *    так и было бы, если класс поставлен не тому элементу, которого ждёт CSS, или
 *    если блок `.dark` не доехал в собранный бандл. Отсутствие различия — ОТКАЗ
 *    узла, а не оговорка.
 *
 * ## Чего здесь НЕТ намеренно
 *
 * **Коэффициенты контраста НЕ считаются.** Пункт 8 требует, чтобы обе темы были
 * ПРОГНАНЫ на трёх поверхностях; расчёт коэффициентов — другое утверждение
 * (§ Accessibility Contract), и заводить его здесь значило бы подменить предмет
 * пункта нормой доступности. Утверждается НЕРАВЕНСТВО цвета текста и фона, а не
 * его величина. Слово «контраст» ниже встречается только в этом объяснении
 * границы.
 *
 * **Скриншотов файл не заводит.** Бинарники в историю эта фаза не добавляет
 * (UAT держит снимки вне репозитория намеренно).
 */

import type { Page } from '@playwright/test'

import { ACCEPTANCE_ENVELOPE, expect, signIn, test } from './fixtures'

test.describe.configure({ mode: 'serial' })

/** Частотное слово корпуса: тема «Сроки приёмки {этап}» стоит у каждой карточки. */
const FREQUENT = 'приёмки'

/**
 * Класс темы — ровно тот, что читает CSS (`src/styles/index.css`).
 *
 * Одно место на весь файл: два литерала «dark», обязанные совпадать, — это тот
 * же класс дефекта, что число в двух домах.
 */
const THEME_CLASS = 'dark'

/** Имена тем в сообщениях. Русские, потому что их читает человек в выводе. */
const LIGHT = 'светлая'
const DARK = 'тёмная'

type Theme = typeof LIGHT | typeof DARK

/** Что именно меряется на поверхности. Имя едет в сообщение отказа. */
interface Probe {
  readonly name: string
  readonly selector: string
}

/** Вычисленные значения одного слота в одной теме. */
interface Reading {
  readonly name: string
  readonly selector: string
  readonly found: boolean
  readonly visible: boolean
  readonly color: string
  readonly background: string
  readonly weight: string
  readonly decoration: string
  readonly font: string
}

/** Снимок поверхности в одной теме: показания плюс состояние корня документа. */
interface Snapshot {
  readonly themed: boolean
  readonly readings: readonly Reading[]
}

/**
 * Поставить тему.
 *
 * Класс ставится КОРНЮ документа: CSS-вариант объявлен как `&:is(.dark *)`, то
 * есть действует на ПОТОМКОВ носителя класса, а токены наследуются оттуда же.
 * Корень — единственный элемент, потомками которого является всё, включая
 * портированные слои (палитра ⌘K, поповеры): поставить класс на `body` значило бы
 * не покрыть то, что рисуется вне него.
 *
 * **Ставится ПОСЛЕ каждого перехода.** `page.goto` пересоздаёт документ целиком,
 * и класс, поставленный до перехода, исчезает вместе с прежним `<html>`.
 */
async function applyTheme(page: Page, theme: Theme): Promise<void> {
  await page.evaluate(
    ({ wanted, cls }) => {
      document.documentElement.classList.toggle(cls, wanted)
    },
    { wanted: theme === DARK, cls: THEME_CLASS },
  )
  // Кадр между постановкой класса и чтением вычисленных значений: каскад
  // применяется браузером, а не оператором присваивания.
  await page.evaluate(
    () => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())),
  )
}

/**
 * Длительность перехода цвета, объявленная реестром: `transition-colors
 * duration-[120ms]` (`components/ui/button.tsx`, `input.tsx`, `NavSidebar.tsx`).
 *
 * Число живёт здесь потому, что от него зависит, что именно читает замер, а не
 * потому, что узел его проверяет. Утверждений о нём нет ни одного.
 */
const COLOR_TRANSITION = 120

/**
 * Снимок, снятый на УСТОЯВШЕМСЯ цвете.
 *
 * **Это исправление собственной ошибки замера, и ошибка была наблюдена.** Первая
 * редакция читала цвета через ОДИН кадр после смены класса, и кнопка «Спросить»
 * приходила в СВЕТЛОЙ теме значением `oklab(0.97 0 0)` — то есть тёмным
 * значением `--foreground` на белом фоне. Продукт при этом цел: у кнопки реестра
 * объявлен `transition-colors duration-[120ms]`, и вычисленный цвет ВО ВРЕМЯ
 * перехода — интерполяция, которую Chrome сериализует как `oklab(...)`. Форма
 * значения и была подсказкой.
 *
 * Цена ошибки не косметическая: замер, снятый посреди перехода, (1) мерит
 * анимацию вместо темы, то есть «цвета различаются» могло бы держаться на
 * интерполяции, а не на теме, и (2) при СРАВНЕНИИ цвета текста с фоном
 * численно, а не строкой, сообщил бы о невидимом тексте, которого в продукте
 * нет. Поэтому снимок берётся ПОВТОРЯЮЩИМСЯ: устоявшийся — тот, который
 * повторился (приём `01-REVIEW § WR-11`, тот же, что у геометрии ленты).
 */
async function settledSnapshot(page: Page, probes: readonly Probe[]): Promise<Snapshot> {
  let previous = await snapshot(page, probes)
  for (let attempt = 0; attempt < 10; attempt += 1) {
    await page.waitForTimeout(COLOR_TRANSITION)
    const current = await snapshot(page, probes)
    if (JSON.stringify(current) === JSON.stringify(previous)) return current
    previous = current
  }
  return previous
}

/**
 * Снять цвета ВСЕХ слотов поверхности ОДНИМ обращением к браузеру.
 *
 * Одно `page.evaluate` на тему — требование замера, а не экономия: цвета,
 * снятые несколькими обращениями, могут прийти из разных кадров, и тогда
 * «различаются между темами» сравнивало бы два момента, а не две темы.
 *
 * **Фон берётся ЭФФЕКТИВНЫЙ, а не собственный.** Большинство слотов фона не
 * имеют вовсе (`rgba(0, 0, 0, 0)`), и сравнение цвета текста с прозрачным
 * «фоном» было бы зелёным всегда — то есть проверкой, которая не может отказать.
 * Поэтому обход идёт вверх по предкам до первого непрозрачного фона: именно его
 * человек и видит под текстом.
 */
async function snapshot(page: Page, probes: readonly Probe[]): Promise<Snapshot> {
  return page.evaluate(
    ({ list, cls }) => {
      // Прозрачным считается ровно то, у чего альфа НУЛЕВАЯ: браузер отдаёт
      // такой фон как `rgba(0, 0, 0, 0)`, а формы с явной альфой — как
      // `… / 0`. Обход останавливается на первом фоне с ненулевой альфой:
      // именно его человек и видит под текстом.
      const transparent = (value: string): boolean => {
        const flat = value.replace(/\s+/g, '')
        return flat === '' || flat === 'transparent' || flat === 'rgba(0,0,0,0)' || /\/0(\.0+)?\)$/.test(flat)
      }
      const backgroundOf = (node: Element): string => {
        let current: Element | null = node
        while (current !== null) {
          const own = getComputedStyle(current).backgroundColor
          if (!transparent(own)) return own
          current = current.parentElement
        }
        return getComputedStyle(document.documentElement).backgroundColor
      }
      return {
        themed: document.documentElement.classList.contains(cls),
        readings: list.map((probe) => {
          const node = document.querySelector(probe.selector)
          if (node === null) {
            return {
              ...probe,
              found: false,
              visible: false,
              color: '',
              background: '',
              weight: '',
              decoration: '',
              font: '',
            }
          }
          const style = getComputedStyle(node)
          return {
            ...probe,
            found: true,
            visible: node.checkVisibility(),
            color: style.color,
            background: backgroundOf(node),
            weight: style.fontWeight,
            // Цвет подчёркивания несёт `--border-strong` у подсветки совпадения
            // (§ Color): это второй нецветовой канал, и он тоже обязан
            // переезжать между темами.
            decoration: `${style.textDecorationLine} ${style.textDecorationColor}`,
            font: style.fontFamily,
          }
        }),
      }
    },
    { list: [...probes], cls: THEME_CLASS },
  )
}

/** Поверхность: как её построить и что на ней мерить. */
interface Surface {
  readonly name: string
  readonly probes: readonly Probe[]
  readonly build: (page: Page) => Promise<void>
}

/** Снятое: поверхность на одном вьюпорте в двух темах. */
interface Measured {
  readonly surface: string
  readonly at: number
  readonly where: string
  readonly light: Snapshot
  readonly dark: Snapshot
}

/** Строка ответа модели, подменённая двойником. Форма — как у сервера. */
function eventFrame(payload: unknown): string {
  return `data: ${JSON.stringify(payload)}\n\n`
}

/**
 * Подменить поток `/api/ask` готовым ответом с двумя источниками.
 *
 * **Это ВТОРАЯ копия завязки, и цена названа здесь.** Первая живёт в
 * `e2e/ask-stream.spec.ts` (`mockStream`) вместе со своими доводами про порядок
 * стадий. Общий дом ей полагается в `e2e/fixtures.ts`, но план `02-78` правит
 * ровно два файла сьюта, и `fixtures.ts` среди них нет: завести дом мимо наряда
 * значило бы тронуть файл, который держит предусловия ВСЕХ спек, ради удобства
 * одной. **Адресат: планирование фазы 3** — свести `mockStream` в общий дом.
 *
 * Живая модель здесь неприменима физически, а не по вкусу: ход агента на этом
 * железе — десятки секунд (§ Constraints), и узел о ЦВЕТАХ ждал бы генерацию.
 */
async function mockAnswer(page: Page, spanId: string): Promise<void> {
  await page.route('**/api/ask', async (route) => {
    await route.fulfill({
      status: 200,
      headers: { 'content-type': 'text/event-stream', 'cache-control': 'no-cache' },
      body:
        eventFrame({ event: 'stage', stage: 'history' }) +
        eventFrame({ event: 'stage', stage: 'retrieval' }) +
        eventFrame({
          event: 'sources',
          sources: [
            { marker: 1, span_id: spanId },
            { marker: 2, span_id: spanId },
          ],
        }) +
        eventFrame({ event: 'stage', stage: 'generation' }) +
        eventFrame({ event: 'token', text: 'Срок приёмки сдвинули на две недели ' }) +
        eventFrame({ event: 'token', text: 'и подтвердили допсоглашением [1]. И [2].' }) +
        eventFrame({ event: 'done', refused: false, turn_ord: 1 }),
    })
  })
}

/** Клиент замера: и фрагмент у него есть, и юрлицо самое длинное из таких. */
interface Chosen {
  readonly clientId: string
  readonly spanId: string
  readonly legalName: string
  readonly responsibleName: string
  readonly enumeration: string
}

/**
 * Выбрать клиента ЗАМЕРОМ по двум условиям сразу.
 *
 * Условие первое — у клиента есть адресуемый фрагмент: без него не построить
 * поверхность «раскрытый источник с подсветкой» (промах ссылки отдаёт обычную
 * страницу без цитаты — `D-18`, и это правильно, но мерить на ней `<mark>` нечего).
 *
 * Условие второе — пункт 9 § Density Acceptance: «все проверки — на эталонных
 * длинных русских строках». Поэтому из клиентов, у которых фрагмент есть,
 * берётся тот, чьё юрлицо ДЛИННЕЕ, и длина печатается. Пиннить строку
 * идентификатором нельзя: гейт привязался бы к профилю сида.
 */
async function chooseCard(page: Page): Promise<Chosen> {
  const found = await page.evaluate(async (query) => {
    const listed = await fetch('/api/clients?limit=100', { credentials: 'include' })
    if (!listed.ok) return { error: `список клиентов ответил ${listed.status}` }
    const clients = ((await listed.json()) as {
      items?: { id: string; legal_name: string; responsible_name: string }[]
    }).items ?? []

    /*
      ВЫДАЧА ЛИСТАЕТСЯ, А НЕ БЕРЁТСЯ ОДНОЙ СТРАНИЦЕЙ, и это тоже требование
      пункта 9. Потолок страницы истории — 20 строк (`history_search.MAX_LIMIT`),
      и на одной странице самое длинное юрлицо оказалось 51 знака, тогда как в
      видимом наборе есть 89. Курсор здесь — тот же, которым продукт исполняет
      «Показать ещё», то есть пул кандидатов расширяется продуктовой
      поверхностью, а не запросом в базу.
    */
    const matches: { client_id: string; span_id: string | null }[] = []
    let historyCursor: string | null = null
    for (let step = 0; step < 5; step += 1) {
      const suffix: string =
        historyCursor === null ? '' : `&history_cursor=${encodeURIComponent(historyCursor)}`
      const searched = await fetch(
        `/api/search?q=${encodeURIComponent(query)}&history_limit=20${suffix}`,
        { credentials: 'include' },
      )
      if (!searched.ok) return { error: `поиск ответил ${searched.status}` }
      const page = ((await searched.json()) as {
        history?: {
          items?: { client_id: string; span_id: string | null }[]
          next_cursor?: string | null
        }
      }).history
      matches.push(...(page?.items ?? []).filter((item) => item.span_id !== null))
      historyCursor = page?.next_cursor ?? null
      if (historyCursor === null) break
    }

    const named = matches
      .map((match) => ({
        match,
        client: clients.find((client) => client.id === match.client_id),
      }))
      .filter((row) => row.client !== undefined)
      .sort((left, right) => (right.client?.legal_name.length ?? 0) - (left.client?.legal_name.length ?? 0))

    const best = named[0]
    if (best === undefined || best.client === undefined) {
      return { error: `ни один клиент выдачи «${query}» не имеет фрагмента` }
    }

    /*
      САМОЕ ДЛИННОЕ ЮРЛИЦО ВИДИМОГО НАБОРА — отдельно от выбранного, потому что
      выбор связан ВТОРЫМ условием (фрагмент обязан разрешиться). Если самое
      длинное юрлицо фрагмента не имеет, пункт 9 на этих поверхностях
      предъявляется на том, что есть, и разрыв обязан быть НАЗВАН, а не сглажен.
    */
    const longest = [...clients].sort(
      (left, right) => right.legal_name.length - left.legal_name.length,
    )[0]
    const longestHasSpan = matches.some((match) => match.client_id === longest?.id)

    return {
      error: '',
      clientId: best.client.id,
      spanId: best.match.span_id ?? '',
      legalName: best.client.legal_name,
      responsibleName: best.client.responsible_name,
      // Печатается ВЫБОР, а не только выбранный: читатель видит и отвергнутых.
      enumeration: named
        .slice(0, 5)
        .map((row) => `${row.client?.legal_name.length ?? 0}`)
        .join(' / '),
      longestResponsible: Math.max(
        ...clients.map((client) => client.responsible_name.length),
        0,
      ),
      longestLegal: longest?.legal_name.length ?? 0,
      longestHasSpan,
      clientsSeen: clients.length,
      matchesSeen: matches.length,
    }
  }, FREQUENT)

  expect(found.error, 'без клиента с фрагментом ни одну поверхность не построить').toBe('')
  const chosen = found as Chosen & {
    readonly longestResponsible: number
    readonly longestLegal: number
    readonly longestHasSpan: boolean
    readonly clientsSeen: number
    readonly matchesSeen: number
  }
  console.log(
    `[02-78] ОТБОР ЗАМЕРОМ: клиент ${chosen.clientId}, юрлицо ${chosen.legalName.length} знаков ` +
      `(«${chosen.legalName}»), ответственный «${chosen.responsibleName}» ` +
      `${chosen.responsibleName.length} знаков. Просмотрено клиентов ${chosen.clientsSeen}, ` +
      `строк выдачи с фрагментом ${chosen.matchesSeen}; длины юрлиц пяти верхних кандидатов: ` +
      `${chosen.enumeration}`,
  )
  console.log(
    `[02-78] ПУНКТ 9 § Density Acceptance — ЧТО ПОПАЛО В КАДР И ЧЕГО НЕ ХВАТИЛО. Эталон ` +
      `объявлен юрлицом в 95 знаков; в видимом наборе самое длинное — ${chosen.longestLegal} ` +
      `знаков, и адресуемый фрагмент у него ${chosen.longestHasSpan ? 'ЕСТЬ' : 'ОТСУТСТВУЕТ'}. ` +
      `В кадр поверхностей 1-3 попало ${chosen.legalName.length} знаков: поверхности 1 и 2 ` +
      'требуют клиента, у которого фрагмент РАЗРЕШАЕТСЯ (иначе нет ни цитаты в строке ' +
      'источника, ни `<mark>` в раскрытом источнике), и это второе условие связывает выбор ' +
      `сильнее длины строки. Самое длинное ФИО ответственного в наборе — ` +
      `${chosen.longestResponsible} знаков; ЭТАЛОННОГО ФИО «Константинопольская-Вишневецкая ` +
      'Анастасия Владимировна» в профиле НЕТ ВОВСЕ (грепом по сиду и по сьюту — ни одного ' +
      'вхождения), а `LONG_LEGAL_NAME` сьюта — 89 знаков против объявленных 95 ' +
      '(унаследованная находка планов `02-72` и `02-77`). АДРЕСАТ: владелец `02-UI-SPEC.md` ' +
      '§ Density Acceptance п. 9 — либо эталон удлиняется в профиле, либо документ признаёт ' +
      'измеренные длины',
  )
  return chosen
}

test.beforeEach(async ({ page, account }) => {
  /*
    ВЬЮПОРТ ЗАВЯЗКИ БЕРЁТСЯ ИЗ ОБЩЕГО ДОМА, а не литералом, — в отличие от
    соседних спек, где литерал в `beforeEach` унаследован и планом `02-77`
    намеренно не тронут. Файл новый, его форму не читает ни одна регулярка
    сторожа домов, поэтому литерала здесь можно не заводить вовсе: эталонное
    разрешение — ПЕРВЫЙ элемент конверта по определению конверта.
  */
  await page.setViewportSize(ACCEPTANCE_ENVELOPE[0])
  await signIn(page, account)
})

test('три новые поверхности фазы отрисованы в ОБЕИХ темах, и цвета между темами РАЗЛИЧАЮТСЯ — на ОБОИХ приёмочных вьюпортах', async ({
  page,
}) => {
  /*
    ПУНКТ 8 § Density Acceptance. Обход: ЧЕТЫРЕ поверхности × ДВЕ темы × ДВА
    приёмочных разрешения из общего дома `ACCEPTANCE_ENVELOPE` (`e2e/fixtures.ts`).

    ПОЧЕМУ ПОВЕРХНОСТЕЙ ЧЕТЫРЕ, А ПУНКТ ГОВОРИТ ПРО ТРИ — это ЗАМЕР, а не
    вольность. Пункт 8 требует «включая блок цитаты, подсветку совпадения и
    моноширинные строки версий». Первые два живут на второй и третьей
    поверхностях. Третьего на трёх поверхностях НЕТ ВОВСЕ: § Typography
    постановляет прямо, что «версия нарезки 2» в провенанс-строке набирается
    Inter с табличными цифрами, а НЕ моно («это русская фраза, а не
    идентификатор»), и единственный адрес моноширинного в дереве —
    `features/system/SystemVersionScreen.tsx` (`grep -rn "font-mono" src` даёт
    четыре строки, все там). Поэтому четвёртой точкой обхода стоит экран
    «О системе»: без неё третье «включая» пункта 8 не предъявлено ничем, а
    предъявить его на провенансе значило бы предъявить не то.

    ПОРЯДОК: СНАЧАЛА ВСЕ ЗАМЕРЫ, ПОТОМ ВСЕ УТВЕРЖДЕНИЯ. Иначе жёсткий отказ на
    первой поверхности второго разрешения оставил бы без чисел три остальные, а
    исход этого узла не измерял до сих пор никто — читателю нужны все числа, а не
    первое несовпавшее. Мягкая форма при этом остаётся на первом разрешении, как
    у соседних узлов конверта.
  */
  // Обход четырёх поверхностей на двух разрешениях в бюджет одного узла по
  // умолчанию (30 с) не влезает. Удлиняется терпение, а не допуск.
  test.setTimeout(300_000)

  const chosen = await chooseCard(page)
  await mockAnswer(page, chosen.spanId)

  const surfaces: readonly Surface[] = [
    {
      name: 'ПОВЕРХНОСТЬ 1 — панель вопроса и ответа (§ Экран 9)',
      probes: [
        { name: 'корень панели', selector: '[data-slot="ask-panel"]' },
        { name: 'поле вопроса', selector: '[data-slot="ask-question"]' },
        { name: 'кнопка «Спросить»', selector: '[data-slot="ask-submit"]' },
        { name: 'область ответа', selector: '[data-slot="ask-answer"]' },
        { name: 'текст ответа', selector: '[data-slot="ask-answer-text"]' },
        { name: 'строка списка источников', selector: '[data-slot="ask-source"]' },
        { name: 'цитата в строке источника', selector: '[data-slot="ask-source-quote"]' },
        {
          name: 'провенанс строки источника',
          selector: '[data-slot="ask-source"] [data-slot="provenance-line"]',
        },
      ],
      build: async (target) => {
        await target.goto(`/clients/${chosen.clientId}`)
        await expect(target.locator('[data-slot="ask-panel"]')).toBeVisible()
        await target.getByLabel('Вопрос о клиенте').fill('что мы обещали по срокам этапа 2')
        await target.getByLabel('Вопрос о клиенте').press('Enter')
        await expect(target.locator('[data-slot="ask-answer"]')).toHaveAttribute(
          'data-state',
          'ready',
        )
        // Строки списка резолвятся АСИНХРОННО и позже `ready` — приём и его
        // разбор записаны в `ask-stream.spec.ts` (`cardWithAnswer`).
        await expect(target.locator('[data-slot="ask-source"]')).toHaveCount(2)
        /*
          ПРЕДУСЛОВИЕ, А НЕ УТВЕРЖДЕНИЕ: цитата и провенанс в строке источника
          появляются, только если фрагмент РАЗРЕШИЛСЯ у этого клиента. Без
          проверки здесь отказ пришёл бы позже и назвал бы «слота нет» вместо
          «фрагмент не разрешился» — то есть обвинил бы тему в том, чего она не
          делала.
        */
        await expect(
          target.locator('[data-slot="ask-source-quote"]').first(),
          'фрагмент не разрешился у выбранного клиента: цитаты в строке источника нет',
        ).toBeVisible()
      },
    },
    {
      name: 'ПОВЕРХНОСТЬ 2 — раскрытый источник с подсветкой (§ Экран 10)',
      probes: [
        { name: 'корень раскрытого источника', selector: '[data-slot="source-viewer"]' },
        { name: 'провенанс раскрытого источника', selector: '[data-slot="provenance-line"]' },
        { name: 'тело письма', selector: '[data-slot="source-text"]' },
        { name: 'БЛОК ЦИТАТЫ', selector: '[data-slot="source-quote"]' },
        { name: 'подпись «Процитировано»', selector: '[data-slot="source-quote"] figcaption' },
        { name: 'ПОДСВЕЧЕННЫЙ ФРАГМЕНТ <mark>', selector: '[data-slot="source-quote"] mark' },
      ],
      build: async (target) => {
        await target.goto(`/clients/${chosen.clientId}?span=${chosen.spanId}`)
        await expect(target.locator('[data-slot="source-quote"] mark')).toHaveCount(1)
        await expect(target.locator('[data-slot="source-quote"] mark')).not.toBeEmpty()
      },
    },
    {
      name: 'ПОВЕРХНОСТЬ 3 — вторая группа ⌘K «В истории» (§ Экран 11)',
      probes: [
        { name: 'корень палитры', selector: '[data-slot="search-palette"]' },
        { name: 'группа «В истории»', selector: '[data-slot="search-group-history"]' },
        { name: 'строка выдачи', selector: '[data-slot="history-result"]' },
        {
          name: 'ПОДСВЕТКА СОВПАДЕНИЯ <mark>',
          selector: '[data-slot="history-result"] [data-slot="search-match"]',
        },
        {
          name: 'провенанс строки выдачи',
          selector: '[data-slot="history-result"] [data-slot="provenance-line"]',
        },
      ],
      build: async (target) => {
        // Палитра открывается ПОВЕРХ карточки выбранного клиента: длинное юрлицо
        // остаётся в кадре, как требует пункт 9.
        await target.goto(`/clients/${chosen.clientId}`)
        await expect(target.locator('[data-slot="ask-panel"]')).toBeVisible()
        await target.keyboard.press('ControlOrMeta+k')
        await expect(target.locator('[data-slot="search-palette"]')).toBeVisible()
        await target.getByRole('combobox').fill(FREQUENT)
        await expect(target.locator('[data-slot="history-result"]').first()).toBeVisible({
          timeout: 10_000,
        })
        await expect(
          target.locator('[data-slot="history-result"] [data-slot="search-match"]').first(),
        ).toBeVisible()
      },
    },
    {
      name: 'ПОВЕРХНОСТЬ 4 — МОНОШИРИННЫЕ СТРОКИ ВЕРСИЙ, экран «О системе»',
      probes: [
        { name: 'версия движка (моно)', selector: '[data-testid="engine-version"]' },
        { name: 'версия эмбеддера (моно)', selector: '[data-testid="embedder"]' },
        { name: 'версия нарезки (моно)', selector: '[data-testid="chunk-version"]' },
        { name: 'версия системного промпта (моно)', selector: '[data-testid="prompt-version"]' },
      ],
      build: async (target) => {
        await target.goto('/system')
        await expect(target.locator('[data-testid="engine-version"]')).toBeVisible()
        // Скелет ожидания подменяет значение: мерить цвет на нём значило бы
        // мерить заглушку, а не строку версии.
        await expect(target.locator('[data-testid="engine-version"]')).not.toBeEmpty()
      },
    },
  ]

  const measured: Measured[] = []

  for (const [at, viewport] of ACCEPTANCE_ENVELOPE.entries()) {
    const where = `вьюпорт ${viewport.width}x${viewport.height}`
    await page.setViewportSize(viewport)

    for (const surface of surfaces) {
      /*
        ВЬЮПОРТ СТАВИТСЯ ДО ПОСТРОЕНИЯ, И ПОВЕРХНОСТЬ СТРОИТСЯ ЗАНОВО. Предмет —
        то, что человек видит на этом разрешении: состав кадра палитры и
        раскладка панели от высоты окна зависят, и построить поверхность один раз,
        а потом менять окно значило бы мерить цвета на раскладке, посчитанной для
        другой высоты.
      */
      await surface.build(page)

      // ТЕМА СТАВИТСЯ ПОСЛЕ ПОСТРОЕНИЯ: переход пересоздаёт документ и уносит
      // класс вместе с прежним корнем.
      await applyTheme(page, LIGHT)
      const light = await settledSnapshot(page, surface.probes)
      await applyTheme(page, DARK)
      const dark = await settledSnapshot(page, surface.probes)
      // Дерево возвращается в то состояние, в котором его показывает продукт.
      await applyTheme(page, LIGHT)

      measured.push({ surface: surface.name, at, where, light, dark })

      for (const [index, reading] of light.readings.entries()) {
        const other = dark.readings[index]
        console.log(
          `[02-78] ${where} · ${surface.name} · ${reading.name}: ` +
            `${LIGHT} текст ${reading.color || '—'} на фоне ${reading.background || '—'}; ` +
            `${DARK} текст ${other?.color ?? '—'} на фоне ${other?.background ?? '—'}; ` +
            `вес ${reading.weight || '—'}/${other?.weight ?? '—'}, ` +
            `подчёркивание ${reading.decoration || '—'} / ${other?.decoration ?? '—'}, ` +
            `начертание ${reading.font || '—'}`,
        )
      }
    }
  }

  /*
    УТВЕРЖДЕНИЯ. Мягкая форма — на ПЕРВОМ разрешении: жёсткая бросает, и красное
    на эталонном скрыло бы числа второго, тогда как отказ обязан назвать ОБА.
  */
  for (const entry of measured) {
    const claim = <T,>(value: T, message: string) =>
      entry.at === 0 ? expect.soft(value, message) : expect(value, message)
    const head = `${entry.where} · ${entry.surface}`

    // Класс темы действительно стоял и действительно снимался — иначе «цвета
    // различаются» проверяло бы два одинаковых состояния.
    claim(entry.light.themed, `${head}: класс темы не снялся перед замером светлой`).toBe(false)
    claim(entry.dark.themed, `${head}: класс темы не встал перед замером тёмной`).toBe(true)

    for (const [index, light] of entry.light.readings.entries()) {
      const dark = entry.dark.readings[index]
      const at = `${head} · ${light.name}`

      // ГРУППА 1: поверхность отрисована в ОБЕИХ темах.
      claim(light.found, `${at}: слота нет в документе (${LIGHT})`).toBe(true)
      claim(dark?.found ?? false, `${at}: слота нет в документе (${DARK})`).toBe(true)
      claim(light.visible, `${at}: слот не виден (${LIGHT})`).toBe(true)
      claim(dark?.visible ?? false, `${at}: слот не виден (${DARK})`).toBe(true)

      // ГРУППА 2: текст не совпадает с фоном. Совпадение есть НЕВИДИМЫЙ ТЕКСТ.
      claim(
        light.color === light.background,
        `${at}: цвет текста СОВПАЛ с фоном (${LIGHT}): ${light.color} на ${light.background} — ` +
          'это невидимый текст, а не вопрос нормы',
      ).toBe(false)
      claim(
        (dark?.color ?? '') === (dark?.background ?? ''),
        `${at}: цвет текста СОВПАЛ с фоном (${DARK}): ${dark?.color ?? '—'} на ` +
          `${dark?.background ?? '—'} — это невидимый текст, а не вопрос нормы`,
      ).toBe(false)

      // ГРУППА 3: НЕВАКУУМНОСТЬ — цвета РАЗЛИЧАЮТСЯ между темами.
      claim(
        `${light.color}|${light.background}|${light.decoration}` ===
          `${dark?.color ?? ''}|${dark?.background ?? ''}|${dark?.decoration ?? ''}`,
        `${at}: вычисленные цвета НЕ РАЗЛИЧАЮТСЯ между темами — ${LIGHT} ` +
          `${light.color} на ${light.background} (подчёркивание ${light.decoration}) против ` +
          `${DARK} ${dark?.color ?? '—'} на ${dark?.background ?? '—'} ` +
          `(подчёркивание ${dark?.decoration ?? '—'}). Значит тема НЕ ПРИМЕНИЛАСЬ, и всё ` +
          'остальное в этом узле зелено по неправильной причине',
      ).toBe(false)
    }
  }

  /*
    МОНОШИРИННОЕ — предъявляется НАЧЕРТАНИЕМ, а не названием слота: иначе
    «моноширинные строки версий» пункта 8 держалось бы на вере в то, что класс
    `font-mono` доехал до собранного бандла.
  */
  for (const entry of measured.filter((row) => row.surface.includes('ПОВЕРХНОСТЬ 4'))) {
    const claim = <T,>(value: T, message: string) =>
      entry.at === 0 ? expect.soft(value, message) : expect(value, message)
    for (const reading of [...entry.light.readings, ...entry.dark.readings]) {
      claim(
        reading.font.includes('JetBrains Mono'),
        `${entry.where} · ${reading.name}: начертание «${reading.font}» не моноширинное — ` +
          'третье «включая» пункта 8 предъявлять нечем',
      ).toBe(true)
    }
  }
})
