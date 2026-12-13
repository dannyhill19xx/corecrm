/**
 * Приёмка фазы 11, пробы 6 и 7 § Density Acceptance (`11-UI-SPEC.md`): право на
 * вкладку «Здоровье» и имя контура в верхней панели — замером в браузере.
 *
 * ## Проба 6 — ДВА НАСТОЯЩИХ ВХОДА, а не подмена прав в состоянии
 *
 * Ряд вкладок и маршрут читают состояние СЕССИИ (`SettingsLayout.tsx` фильтрует
 * `TABS` по `me.capabilities`, `routes.tsx` уводит с `/settings/health` без
 * права). Подменённый набор прав в браузере проверил бы фильтр, а не то, что
 * сервер выдал администратору `contour:read`, а менеджеру — нет. Поэтому входов
 * два, учётками сида: администратор (`admin`) и менеджер (`manager`).
 * Предмет пробы от темы и конверта не зависит (ряд и адрес — не геометрия), и
 * она гонится однократно, на эталонном разрешении.
 *
 * ## Проба 7 — имя в 32 знака не рвёт панель; 33 знака отвергает КОМАНДА
 *
 * Половина вторая снимается НЕ здесь, и это не пропуск: имя в 33 знака до
 * экрана не доезжает по построению — его отвергает команда заведения
 * `bin/corecrm tenant create` (P11-14), то есть свидетель — код возврата
 * команды, а не браузер. Замер плана `11-20`: `bin/corecrm tenant create --name
 * '<33 знака>'` → **код 78** и строка «Имя контура длиннее 32 знаков: оно стоит в
 * верхней панели целиком и не обрезается — сократите его»; тенантов в базе до и
 * после — одно и то же число. Экран обрезки не делает ни одной (правило 9 линта),
 * поэтому если 33 знака когда-нибудь доедут, это будет дефект команды, а не
 * вёрстки.
 *
 * Половина первая — здесь, на контуре, заведённом ТОЙ ЖЕ командой с именем ровно
 * в 32 знака (`neighbour` в `fixtures.ts`). Длина имени не объявляется, а
 * читается со страницы и утверждается первой: спека, прогнанная на контуре с
 * коротким именем, иначе была бы зелёной ни о чём. Замер — на ОБОИХ конвертах
 * (`ACCEPTANCE_ENVELOPE`) и в ОБЕИХ темах: тема меняет цвет, а не геометрию, но
 * пункт объявлен на обеих, и прогон двух — дешевле довода, почему хватит одной.
 *
 * Что значит «не рвёт»: видимое имя стоит ОДНОЙ строкой (`getClientRects` — один
 * прямоугольник, высота 20 = Label 13/20), не обрезано (`scrollWidth ≤
 * clientWidth`), панель держит свои 56px и не переполнена по горизонтали, а имя
 * не наезжает на поле поиска.
 *
 * ## Как гнать
 *
 * ```
 * cd frontend
 * CORECRM_E2E_EMAIL=… CORECRM_E2E_PASSWORD=… \
 * CORECRM_E2E_SECOND_EMAIL=… CORECRM_E2E_SECOND_PASSWORD=… \
 * CORECRM_E2E_NEIGHBOUR_EMAIL=… CORECRM_E2E_NEIGHBOUR_PASSWORD=… \
 * npx playwright test e2e/tenant-identity.spec.ts \
 *   --grep-invert 'стадии видны РАНЬШЕ токенов|Остановить» доступна'
 * ```
 */

import type { Page } from '@playwright/test'

import { ACCEPTANCE_ENVELOPE, expect, signIn, test } from './fixtures'

test.describe.configure({ mode: 'serial' })

const THEME_CLASS = 'dark'

/** Сколько вкладок у администратора с `contour:read` и у человека без него. */
const TABS_WITH_HEALTH = 8
const TABS_WITHOUT_HEALTH = 7
const HEALTH_TAB = 'Здоровье'

/** P11-14: имя контура на входе ограничено 32 знаками. */
const CONTOUR_NAME_MAX = 32
/** Верхняя панель — `AppShell.tsx`, не трогается фазой. */
const TOP_BAR_HEIGHT = 56
/** Label 13/20: одна строка имени. */
const NAME_LINE_HEIGHT = 20

async function setTheme(page: Page, theme: 'light' | 'dark'): Promise<void> {
  await page.evaluate(
    ({ wanted, cls }) => {
      document.documentElement.classList.toggle(cls, wanted)
    },
    { wanted: theme === 'dark', cls: THEME_CLASS },
  )
  await page.evaluate(() => new Promise<void>((resolve) => requestAnimationFrame(() => resolve())))
}

async function tabTitles(page: Page): Promise<string[]> {
  const tabs = page.locator('[data-slot="settings-tab"]')
  await expect(tabs.first()).toBeVisible()
  return (await tabs.allTextContents()).map((title) => title.trim())
}

test('проба 6: «Здоровье» есть у администратора и нет у менеджера — двумя настоящими входами', async ({
  page,
}) => {
  test.setTimeout(120_000)
  await page.setViewportSize({ width: 1440, height: 900 })
  const report: string[] = []

  // Администратор: восемь вкладок, «Здоровье» последней; прямой заход открывает её.
  await signIn(page, 'admin')
  await page.goto('/settings/team')
  const adminTabs = await tabTitles(page)
  report.push(`администратор: ${adminTabs.length} вкладок — ${adminTabs.join(' · ')}`)
  expect(adminTabs, 'у администратора с contour:read вкладок не восемь').toHaveLength(TABS_WITH_HEALTH)
  expect(adminTabs.at(-1), '«Здоровье» не последняя вкладка администратора').toBe(HEALTH_TAB)

  await page.goto('/settings/health')
  await expect(page.locator('[data-slot="health-settings"]')).toBeVisible()
  const adminLanded = new URL(page.url()).pathname
  const current = await page.locator('[data-slot="settings-tab"][aria-current="page"]').textContent()
  report.push(`администратор, прямой заход /settings/health → ${adminLanded}, текущая вкладка «${current?.trim()}»`)
  expect(adminLanded).toBe('/settings/health')
  expect(current?.trim()).toBe(HEALTH_TAB)

  // Менеджер: семь вкладок, «Здоровья» нет; прямой заход уводит на «Команду».
  await signIn(page, 'manager')
  await page.goto('/settings/team')
  const managerTabs = await tabTitles(page)
  report.push(`менеджер: ${managerTabs.length} вкладок — ${managerTabs.join(' · ')}`)
  expect(managerTabs, 'у менеджера вкладок не семь').toHaveLength(TABS_WITHOUT_HEALTH)
  expect(managerTabs, 'у менеджера в ряду есть «Здоровье»').not.toContain(HEALTH_TAB)

  await page.goto('/settings/health')
  await page.waitForURL('**/settings/team')
  const managerLanded = new URL(page.url()).pathname
  report.push(`менеджер, прямой заход /settings/health → ${managerLanded}`)
  expect(managerLanded, 'прямой заход без права не увёл на /settings/team').toBe('/settings/team')
  await expect(page.locator('[data-slot="health-settings"]')).toHaveCount(0)

  // eslint-disable-next-line no-console
  console.log(`[11-20 проба 6]\n  ${report.join('\n  ')}`)
})

test('проба 7: имя контура в 32 знака стоит в панели одной строкой на обоих конвертах и в обеих темах', async ({
  page,
}) => {
  test.setTimeout(240_000)
  const report: string[] = []

  for (const viewport of ACCEPTANCE_ENVELOPE) {
    for (const theme of ['light', 'dark'] as const) {
      await page.setViewportSize({ width: viewport.width, height: viewport.height })
      await signIn(page, 'neighbour')
      await setTheme(page, theme)
      const where = `${viewport.width}x${viewport.height}/${theme}`

      const owner = page.locator('[data-testid="tenant-name"]')
      await expect(owner).toBeVisible()

      const measured = await page.evaluate(async () => {
        const bar = document.querySelector<HTMLElement>('[data-slot="top-bar"]')
        const holder = document.querySelector<HTMLElement>('[data-testid="tenant-name"]')
        const visible = holder?.querySelector<HTMLElement>('[aria-hidden="true"]') ?? null
        const spoken = holder?.querySelector<HTMLElement>('.sr-only') ?? null
        const search = bar?.querySelector<HTMLElement>('input') ?? null
        const me = (await (await fetch('/api/me', { credentials: 'include' })).json()) as {
          tenant_name?: string
        }
        const box = visible?.getBoundingClientRect()
        const searchBox = search?.getBoundingClientRect()
        return {
          served: me.tenant_name ?? null,
          text: visible?.textContent ?? null,
          spoken: spoken?.textContent ?? null,
          rects: visible?.getClientRects().length ?? 0,
          // Высота СТРОКИ — у держателя: он элемент флекс-ряда и потому блочный, его
          // высота и есть строка Label 13/20. Внутренний `span` строчный, и его
          // прямоугольник — область глифов шрифта 13px (16px), а не строка.
          height: holder?.getBoundingClientRect().height ?? 0,
          right: box?.right ?? 0,
          // Обрезку меряет БЛОЧНЫЙ держатель (элемент флекс-ряда), а не строчный
          // ребёнок: у строчного бокса `clientWidth` и `scrollWidth` равны нулю по
          // CSSOM, и прежнее «0 > 0» было ложным всегда (WR-45 ревью фазы 11).
          // Вторая мера — ширина глифов против ширины коробки держателя:
          // `text-overflow: ellipsis` не меняет ни прямоугольников, ни текста.
          clipped: holder === null ? null : holder.scrollWidth > holder.clientWidth,
          textWidth: box?.width ?? 0,
          holderWidth: holder?.clientWidth ?? 0,
          barHeight: bar?.getBoundingClientRect().height ?? 0,
          barOverflow: bar === null ? null : bar.scrollWidth - bar.clientWidth,
          searchLeft: searchBox?.left ?? null,
          // Ширины пяти элементов панели и зазор между ними — живой счёт D-11-33
          // (контракт P11-14 считал 770 из 1280, разметка — 850).
          children:
            bar === null
              ? []
              : Array.from(bar.children).map((child) =>
                  Math.round(child.getBoundingClientRect().width),
                ),
          gap: bar === null ? null : getComputedStyle(bar).columnGap,
          padding: bar === null ? null : getComputedStyle(bar).paddingLeft,
        }
      })

      const line =
        `${where}: имя «${measured.text}» (${[...(measured.text ?? '')].length} знаков, ` +
          `с сервера «${measured.served}»), прямоугольников ${measured.rects}, высота ` +
          `${measured.height}, обрезано ${measured.clipped} (глифы ${measured.textWidth.toFixed(1)} ` +
          `в коробке ${measured.holderWidth}), панель ${measured.barHeight}px, ` +
          `переполнение панели ${measured.barOverflow}px, правый край имени ${measured.right.toFixed(1)} ` +
          `против левого края поиска ${measured.searchLeft?.toFixed(1)}; ширины элементов панели ` +
          `${measured.children.join(' + ')}, зазор ${measured.gap}, поля ${measured.padding}`
      report.push(line)
      // eslint-disable-next-line no-console
      console.log(`[11-20 проба 7] ${line}`)

      // Предпосылка первой: проба на коротком имени зелена ни о чём.
      expect(
        [...(measured.text ?? '')].length,
        `${where}: на экране имя не в ${CONTOUR_NAME_MAX} знака — проба снята не на том контуре`,
      ).toBe(CONTOUR_NAME_MAX)
      expect(measured.text, `${where}: панель печатает не то имя, что отдаёт /api/me`).toBe(
        measured.served,
      )
      expect(measured.spoken, `${where}: доступное имя не «Контур {имя}»`).toBe(
        `Контур ${measured.served}`,
      )

      expect(measured.rects, `${where}: имя контура перенесено на вторую строку`).toBe(1)
      expect(measured.height, `${where}: высота строки имени не Label 13/20`).toBe(NAME_LINE_HEIGHT)
      expect(measured.clipped, `${where}: имя обрезано — правило 9 линта запрещает обрезку`).toBe(false)
      // Допуск — один пиксель: `clientWidth` округлён до целого, а ширина глифов
      // дробная (проба срывом в Chromium: 300.4 в коробке 300 у целого имени,
      // 300.4 в коробке 100 у держателя с `truncate max-w-[100px]`).
      expect(
        measured.textWidth,
        `${where}: глифы имени шире коробки держателя — имя обрезано (правило 9 линта)`,
      ).toBeLessThanOrEqual(measured.holderWidth + 1)
      expect(measured.barHeight, `${where}: верхняя панель не 56px`).toBe(TOP_BAR_HEIGHT)
      expect(measured.barOverflow, `${where}: верхняя панель переполнена по горизонтали`).toBeLessThanOrEqual(0)
      expect(measured.searchLeft, `${where}: поля поиска в панели нет`).not.toBeNull()
      expect(
        measured.right,
        `${where}: имя контура наезжает на поле поиска`,
      ).toBeLessThanOrEqual(measured.searchLeft ?? 0)
    }
  }

  expect(report, 'проба 7 прогнана не на всех четырёх сочетаниях конверта и темы').toHaveLength(4)
})
