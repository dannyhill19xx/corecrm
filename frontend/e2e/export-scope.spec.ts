/**
 * Пункт 8 § Density Acceptance: **выгрузка отдаёт РОВНО ВИДИМОЕ.**
 *
 * ## Почему проба обязана быть с СУЖЕННЫМ фасетом
 *
 * Контракт называет это дословно: «проба без сужения фасета проверяет
 * выгрузку, а не рубеж видимости». Файл, у которого столько же строк, сколько
 * на доске, при ОТКРЫТОМ фасете ничего не утверждает: доска и файл читают одну
 * и ту же выдачу, и совпадение получается по построению. Предмет — **рубеж**, и
 * он виден только там, где выдача сужена и сужение обязано доехать до файла.
 *
 * ## Три факта, и по отдельности ни один не достаточен
 *
 * 1. **С суженным фасетом** число строк файла равно числу строки охвата.
 * 2. **Без сужения** — то же равенство. Это ВТОРАЯ половина: она показывает,
 *    что первая проверяла именно рубеж, а не длину файла вообще. Проба, зелёная
 *    только в одном из двух состояний, называет дефектом само сужение.
 * 3. **Под двумя акторами на ОДНОМ И ТОМ ЖЕ фасете** числа РАЗНЫЕ, и у того,
 *    кто видит меньше, их меньше. Это то, чего не покажут ни (1), ни (2):
 *    рубеж видимости держит сервер (`P10-26`), а не фасет в адресе, и файл
 *    обязан уважать его так же, как экран.
 *
 * ## Число строки охвата — число СЕРВЕРА, а не отрисованного
 *
 * Окно колонки — 40 (`BOARD_WINDOW`), а в файл уезжают все видимые сделки.
 * Строка охвата печатает сумму `deal_count` всех колонок (`ExportButton`,
 * `StageBoard`), и ровно это число обязано оказаться в файле. Считать строки
 * файла по карточкам на экране было бы сравнением окна с выгрузкой.
 *
 * ## Разделитель файла спрашивается У СЕРВЕРА, а не набирается здесь
 *
 * `DELIMITER` живёт в `backend/src/corecrm/app/exports.py` и помечен там
 * `[ASSUMED]` A3. Второй его экземпляр в сценарии разошёлся бы с первым ровно
 * в день, когда ручной пункт приёмки (задача 3 плана `10-27`) этот выбор
 * изменит, — и сценарий остался бы зелёным, считая строки не по тому знаку.
 */

import { execSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import type { Download, Page } from '@playwright/test'

import { expect, signIn, test, type AccountRole } from './fixtures'

test.describe.configure({ mode: 'serial' })

/** Корень репозитория: спеки живут в `frontend/e2e`. */
const REPO_ROOT = join(process.cwd(), '..')

/** Исходник, который ВЛАДЕЕТ разделителем и BOM выгрузки. */
const EXPORTS_MODULE = join(REPO_ROOT, 'backend', 'src', 'corecrm', 'app', 'exports.py')

/**
 * Разделитель, прочитанный у сервера.
 *
 * Форма объявления (`DELIMITER: Final = ";"`) читается регуляркой: «НЕ НАЙДЕНО»
 * считается РАСХОЖДЕНИЕМ, а не умолчанием, — иначе переименование константы
 * тихо превратило бы сценарий в проверку запятой.
 */
function serverDelimiter(): string {
  const source = readFileSync(EXPORTS_MODULE, 'utf8')
  const found = /^DELIMITER:\s*Final\s*=\s*"(.)"/m.exec(source)
  expect(
    found,
    `в ${EXPORTS_MODULE} не найдено объявление DELIMITER: сценарий не знает, ` +
      'по какому знаку сервер режет строки, и считал бы их по догадке',
  ).not.toBeNull()
  return (found as RegExpExecArray)[1] as string
}

/** Сколько строк ДАННЫХ в файле: без шапки и без хвостовой пустой строки. */
function dataRows(text: string): number {
  const body = text.replace(/^﻿/, '')
  const lines = body.split(/\r?\n/).filter((line) => line !== '')
  return Math.max(0, lines.length - 1)
}

/** Число из строки охвата «Выгрузится то, что видно сейчас: {N} …». */
async function scopeNumber(page: Page): Promise<number> {
  const printed = await page.locator('[data-testid="export-scope"]').innerText()
  const digits = printed.replace(/[^0-9]/g, '')
  expect(digits, `строка охвата не несёт числа: «${printed}»`).not.toBe('')
  return Number.parseInt(digits, 10)
}

/** Нажать «Выгрузить в файл» и вернуть текст файла. */
async function downloadCsv(page: Page): Promise<string> {
  const started = page.waitForEvent('download', { timeout: 120_000 })
  await page.locator('[data-slot="export-button"]').click()
  const file: Download = await started
  const path = await file.path()
  expect(path, 'браузер не сохранил файл выгрузки').not.toBeNull()
  return readFileSync(path as string, 'utf8')
}

/** Открыть доску и дождаться строки охвата (она появляется вместе с числом). */
async function openBoard(page: Page, search = ''): Promise<void> {
  await page.goto(`/deals${search}`)
  await expect(page.locator('[data-slot="stage-board"]')).toBeVisible()
  await expect(page.locator('[data-testid="export-scope"]')).toBeVisible()
}

async function boardFor(page: Page, role: AccountRole, search = ''): Promise<void> {
  await signIn(page, role)
  await openBoard(page, search)
}

test.beforeEach(async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
})

/* -------------------------------------------------------------------------- */
/* Факт 1 — суженный фасет                                                     */
/* -------------------------------------------------------------------------- */

test('пункт 8, факт 1: с СУЖЕННЫМ фасетом число строк файла равно строке охвата', async ({
  page,
}) => {
  test.setTimeout(240_000)

  /*
    АДМИНИСТРАТОР, А НЕ УЧЁТКА ПРОГОНА, и это не удобство: фасет
    «Ответственный» РИСУЕТСЯ ТОЛЬКО ТОГДА, когда людей в выдаче больше одного
    (`ResponsibleFacet`: `options.length < MIN_OPTIONS` → `null`). У менеджера
    в видимой выдаче ровно он сам — сужать нечем, и первый прогон этого
    сценария упёрся в отсутствующую кнопку. Рубеж видимости от этого не
    страдает: его проверяет факт 3, где акторов двое.
  */
  await boardFor(page, 'admin')
  const wide = await scopeNumber(page)

  // Сужаем фасет продуктовым путём: меню «Ответственный» → первый человек.
  await page.locator('[data-slot="responsible-facet"]').click()
  const menu = page.locator('[role="menu"]')
  await expect(menu).toBeVisible()
  const people = menu.locator('[role="menuitem"]')
  const count = await people.count()
  expect(
    count,
    'в фасете «Ответственный» меньше двух пунктов: сузить нечем, и проба свелась бы ' +
      'к проверке выгрузки вместо рубежа видимости',
  ).toBeGreaterThan(1)
  await people.nth(1).click()

  await page.waitForURL(/responsible=/)
  await expect(page.locator('[data-testid="export-scope"]')).toBeVisible()

  /*
    ЧИСЛО ЧИТАЕТСЯ ПОСЛЕ ТОГО, КАК ДОСКА ПЕРЕСПРОСИЛА СЕРВЕР, и это найдено
    красным прогоном: узел прочитал 560 сразу после смены адреса, а в файле,
    скачанном следом, оказалось 60. Строка охвата в тот момент несла ещё
    ПРОШЛУЮ выдачу — то есть узел сравнил бы файл со стариком и обвинил
    продукт в утечке, которой нет.

    Ожидается СМЕНА числа, а не пауза: если число не сменится за срок, это уже
    дефект продукта («фасет до строки охвата не доезжает»), и текст отказа
    говорит именно это.
  */
  const narrow = await (async () => {
    const until = Date.now() + 30_000
    while (Date.now() < until) {
      const now = await scopeNumber(page)
      if (now !== wide) return now
      await page.waitForTimeout(250)
    }
    return wide
  })()
  const narrowed = new URL(page.url()).searchParams.get('responsible') ?? ''

  const text = await downloadCsv(page)
  const rows = dataRows(text)
  const delimiter = serverDelimiter()
  const header = text.replace(/^﻿/, '').split(/\r?\n/)[0] ?? ''

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 п.8 факт 1] фасет ${narrowed.slice(0, 8)}…: охват ${narrow} ` +
      `(без сужения было ${wide}), строк в файле ${rows}; разделитель сервера ` +
      `«${delimiter}», колонок в шапке ${header.split(delimiter).length}`,
  )

  expect(
    narrow,
    `сужение фасета не изменило охват (${wide} → ${narrow}): либо выбранный человек ` +
      'отвечает за всё, либо фасет до чтения не доехал — в обоих случаях рубеж не проверен',
  ).toBeLessThan(wide)
  expect(
    rows,
    `в файле ${rows} строк против ${narrow} в строке охвата. Экран и файл обязаны ` +
      'говорить одно число: расхождение здесь — это либо утечка невидимого, либо ' +
      'обещание объёма, которого человек не получит',
  ).toBe(narrow)
  expect(
    header.split(delimiter).length,
    'шапка файла не режется разделителем сервера ни на одну колонку',
  ).toBeGreaterThan(1)
})

/* -------------------------------------------------------------------------- */
/* Факт 2 — вторая половина пробы: без сужения то же равенство                 */
/* -------------------------------------------------------------------------- */

test('пункт 8, факт 2: БЕЗ сужения равенство тоже держится', async ({ page }) => {
  test.setTimeout(240_000)

  await boardFor(page, 'admin')
  const wide = await scopeNumber(page)
  const text = await downloadCsv(page)
  const rows = dataRows(text)

  // eslint-disable-next-line no-console
  console.log(`[10-27 п.8 факт 2] без фасета: охват ${wide}, строк в файле ${rows}`)

  expect(
    rows,
    `без сужения в файле ${rows} строк против ${wide} в строке охвата. Факт 1 без этого ` +
      'факта не отличал бы «рубеж уехал» от «выгрузка вообще считает не то»',
  ).toBe(wide)
})

/* -------------------------------------------------------------------------- */
/* Факт 3 — рубеж видимости: два актора, один фасет, разные числа              */
/* -------------------------------------------------------------------------- */

test('пункт 8, факт 3: у актора, видящего меньше, строк в файле МЕНЬШЕ', async ({ page }) => {
  test.setTimeout(300_000)

  /*
    Фасет у обоих ОДИН И ТОТ ЖЕ — открытый. Разница в числах может прийти
    только из рубежа видимости на сервере, и это ровно то, что проверяется:
    файл обязан уважать его так же, как экран.
  */
  await boardFor(page, 'admin')
  const wideAdmin = await scopeNumber(page)
  const adminRows = dataRows(await downloadCsv(page))

  await boardFor(page, 'manager')
  const wideManager = await scopeNumber(page)
  const managerRows = dataRows(await downloadCsv(page))

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 п.8 факт 3] администратор: охват ${wideAdmin}, строк ${adminRows}; ` +
      `менеджер: охват ${wideManager}, строк ${managerRows}`,
  )

  expect(adminRows, 'файл администратора не равен его же строке охвата').toBe(wideAdmin)
  expect(managerRows, 'файл менеджера не равен его же строке охвата').toBe(wideManager)
  expect(
    managerRows,
    `менеджер выгрузил ${managerRows} строк против ${adminRows} у администратора на ТОМ ЖЕ ` +
      'фасете. Равенство здесь означало бы, что файл отдаёт больше видимого — ' +
      'и заметить это по экрану нельзя',
  ).toBeLessThan(adminRows)
})

/* -------------------------------------------------------------------------- */
/* Машинная половина ручного пункта: байты файла                               */
/* -------------------------------------------------------------------------- */

/**
 * Что можно проверить БЕЗ Excel — проверяется здесь, а не обещается словами.
 *
 * Ручной пункт приёмки (задача 3 плана `10-27`) закрывает ровно одно:
 * раскладку по колонкам НАСТОЯЩИМ Excel русской локали. Всё остальное —
 * байты — машинно проверяемо, и оставлять его человеку значило бы просить
 * человека делать работу машины.
 */
test('байты выгрузки: BOM на месте, разделитель серверный, экранирование формул живо', async ({
  page,
}) => {
  test.setTimeout(240_000)

  await boardFor(page, 'admin')
  const text = await downloadCsv(page)
  const delimiter = serverDelimiter()

  const bom = text.startsWith('﻿')
  const lines = text.replace(/^﻿/, '').split(/\r?\n/)
  const header = lines[0] ?? ''
  const columns = header.split(delimiter).length
  const cyrillic = /[А-Яа-яЁё]/.test(text)
  const leadingEquals = lines.filter((line) => /(^|[;,])"?=/.test(line)).length

  // eslint-disable-next-line no-console
  console.log(
    `[10-27 байты] BOM ${bom ? 'есть' : 'НЕТ'}; разделитель «${delimiter}»; ` +
      `колонок в шапке ${columns}; кириллица ${cyrillic ? 'читается' : 'НЕ читается'}; ` +
      `строк, начинающихся с «=» в ячейке: ${leadingEquals}; шапка: ${header}`,
  )

  expect(bom, 'BOM пропал: решение 8 владельца — «Excel откроет кириллицу без мастера»').toBe(true)
  expect(columns, 'шапка не режется серверным разделителем ни на одну колонку').toBeGreaterThan(1)
  expect(cyrillic, 'в файле нет кириллицы — проверять открытие в Excel не на чем').toBe(true)
  expect(
    leadingEquals,
    'в файле есть ячейка, начинающаяся с «=» БЕЗ экранирования: Excel выполнит её как формулу',
  ).toBe(0)
})

/* -------------------------------------------------------------------------- */
/* Сторож паритета: разделитель у сервера ОДИН                                 */
/* -------------------------------------------------------------------------- */

test('сторож: разделитель выгрузки объявлен ровно в одном месте сервера', async () => {
  const declared = execSync(
    `git grep -c "^DELIMITER: Final" -- backend/src/corecrm || true`,
    { cwd: REPO_ROOT, encoding: 'utf8' },
  ).trim()

  // eslint-disable-next-line no-console
  console.log(`[10-27 сторож разделителя] объявлений DELIMITER в backend: ${declared || 'нет'}`)

  expect(
    declared.split('\n').filter((line) => line !== '').length,
    'объявлений разделителя стало больше одного: ручной пункт A3 изменит один из них, ' +
      'и второй останется молча при старом знаке',
  ).toBe(1)
})
