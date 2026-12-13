/**
 * Экран 3 — правка реквизитов в настоящем браузере (`CLIENT-12`).
 *
 * **Почему этот файл существует, хотя есть 16 зелёных юнит-тестов.** jsdom не
 * считает вычисленные стили и не раскладывает текст: утверждения «текст ошибки
 * набран цветом `--destructive`», «цифры табличные» и «в полке ровно одна
 * акцентная кнопка» там недоказуемы в принципе — любая такая проверка вычисляла
 * бы ожидаемое из того же кода, который проверяет. Плюс здесь впервые
 * участвуют настоящие CSRF-рубеж, cookie сессии и заголовки отказа: `Origin`
 * ставит браузер, и подделать его в jsdom значит проверить не то.
 *
 * **Спека — предусловие сценария отката плана `01-14`:** «правка реквизита →
 * запись в ленте → откат возвращает прежнее значение» начинается с действия,
 * которого до этого плана не существовало.
 *
 * ## Здесь и только здесь проверяется D-22
 *
 * Правило § Accent reserved for, пункт 1, считается **по экрану, а не по
 * региону**: на карточке в любой момент ровно одна кнопка залита акцентом.
 * Реализация — набор открытых редакторов (`src/features/clients/editing.ts`) и
 * условный вариант кнопки у шапки и у трёх «Сохранить».
 *
 * **Статический гейт этого не проверяет ВОВСЕ.** Правило 4
 * `src/test/design-lint.test.ts` ищет ЛИТЕРАЛЬНЫЕ имена классов (`bg-accent` и
 * т. п.), а вариант кнопки едет через `cva` и под регулярку не попадает.
 * Зелёный `design-lint` не является свидетельством соблюдения акцента —
 * единственный рубеж это узлы «в правке акцент у „Сохранить“…» и «два открытых
 * редактора не дают двух заливок» ниже. Гейт, который не проверяет, и тест,
 * который проверяет, обязаны знать друг о друге, иначе первый читается как
 * гарантия.
 *
 * Предусловия — учётка и профиль сида — объявлены в `e2e/fixtures.ts` (D-76).
 */

import { expect, signIn, test } from './fixtures'

/**
 * Спека идёт последовательно по той же причине, что `clients.spec.ts`: вход
 * отзывает ВСЕ действующие сессии человека (`01-06`, threat_flag
 * session-fixation), и два браузера одной учёткой гасят cookie друг другу.
 */
test.describe.configure({ mode: 'serial' })

/** Веса контрольного разряда 10-значного ИНН. Копия — `domain/ru_identifiers.py`. */
const INN10_WEIGHTS = [2, 4, 10, 3, 5, 9, 4, 6, 8]

/**
 * Достроить контрольный разряд к девяти цифрам.
 *
 * Это **генератор фикстуры**, а не второй валидатор: спеке нужен ИНН, который
 * заведомо проходит проверку и заведомо не занят сидом. Константа вместо
 * генератора привязала бы спеку к конкретному набору данных, а «взять значение
 * из сида» не дало бы проверить путь «ввёл новое — сохранилось».
 */
function withChecksum(prefix: string): string {
  const sum = INN10_WEIGHTS.reduce((acc, weight, index) => acc + weight * Number(prefix[index]), 0)
  return `${prefix}${((sum % 11) % 10).toString()}`
}

/** Два валидных ИНН. Спека берёт тот, который отличается от текущего значения,
 *  поэтому повторный прогон делает настоящую правку, а не пустое сохранение. */
const INN_A = withChecksum('771234567')
const INN_B = withChecksum('771234568')

/** То же и для КПП с ОГРН: у них контрольной суммы нет, есть форма. */
const KPP_A = '502401001'
const KPP_B = '770701001'
const OGRN_A = '1027700070518'
const OGRN_B = '1027700132195'

/** Тот же ИНН с испорченным контрольным разрядом. */
function broken(inn: string): string {
  return `${inn.slice(0, 9)}${((Number(inn[9]) + 1) % 10).toString()}`
}

/** Копия `INVALID_TAX_ID` из `src/lib/copy.ts` и `domain/client.py`. */
const INVALID_TAX_ID = 'Проверьте ИНН — значение не подходит.'

const EDIT_CTA = 'Изменить'
const SAVE_CTA = 'Сохранить'
const CANCEL_CTA = 'Отмена'

const COMMAND_URL = '/api/commands/client.update_fields'

/** Эталонные длинные русские строки § Copywriting Contract. */
const LONG_LEGAL_NAME =
  'Общество с ограниченной ответственностью ' +
  '«Производственное объединение Северный Стандарт»'
const LONG_ADDRESS =
  '127015, город Москва, внутригородская территория муниципальный округ ' +
  'Бутырский, улица Новодмитровская, дом 2, корпус 1, помещение 412'

test.beforeEach(async ({ page, account }) => {
  await page.setViewportSize({ width: 1440, height: 900 })
  await signIn(page, account)
  await page.locator('[data-slot="client-row"]').first().click()
  await page.waitForURL('**/clients/**')
  await expect(page.locator('[data-slot="facts-shelf"]')).toBeVisible()
})

/** Секция реквизитов в раскрытой правой полке — именно она, а не схлопнутая копия. */
function requisites(page: import('@playwright/test').Page) {
  return page.locator('[data-slot="facts-shelf"] [data-slot="requisites-section"]')
}

test('в просмотре полка остаётся утверждённой раскладкой § Экрана 3b', async ({ page }) => {
  const section = requisites(page)
  await expect(section).toHaveAttribute('data-editing', 'false')

  // Четыре пары, ровно как в утверждённом макете: ИНН, КПП, ОГРН, юрадрес.
  await expect(section.locator('[data-slot="requisite-field"]')).toHaveCount(4)

  // На ЭКРАНЕ ровно одна акцентная кнопка, и в просмотре это «Написать
  // заметку» в шапке (§ Accent reserved for, пункт 1 называет её поимённо).
  // Ноль здесь был бы тем самым дефектом, который нашёл план 01-07: карточка
  // без единой первичной кнопки.
  await expectAccentButtons(page, 1)
  await expect(page.locator('[data-slot="add-note"]')).toHaveCSS(
    'background-color',
    await accentColour(page),
  )

  // Прежняя проверка «в полке акцента нет» не потерялась — она стала отдельной
  // строкой. § Экран 3b говорит буквально «There is NO accent colour anywhere
  // in this panel», и это утверждение о ПОЛКЕ, а не об экране.
  const shelfButtons = page.locator('[data-slot="facts-shelf"]').getByRole('button')
  const shelfCount = await shelfButtons.count()
  // Непустота: в просмотре в полке есть кнопки «Изменить». Ноль означал бы, что
  // проверка ниже не проверяет ничего.
  expect(shelfCount).toBeGreaterThan(0)
  for (let index = 0; index < shelfCount; index += 1) {
    await expect(shelfButtons.nth(index)).not.toHaveCSS(
      'background-color',
      await accentColour(page),
    )
  }
})

test('отмена возвращает прежнее значение и не отправляет команду', async ({ page }) => {
  const commands: string[] = []
  page.on('request', (request) => {
    if (request.url().includes(COMMAND_URL)) commands.push(request.method())
  })

  const section = requisites(page)
  const before = (await section.locator('[data-field="inn"] dd').textContent())?.trim()

  await section.getByRole('button', { name: EDIT_CTA }).click()
  await section.getByLabel('ИНН', { exact: true }).fill(INN_A)
  await section.getByRole('button', { name: CANCEL_CTA }).click()

  await expect(section).toHaveAttribute('data-editing', 'false')
  expect((await section.locator('[data-field="inn"] dd').textContent())?.trim()).toBe(before)
  expect(commands).toEqual([])
})

test('неверная контрольная сумма показывает текст под полем, а правка сохраняется', async ({
  page,
}) => {
  const section = requisites(page)
  const current = (await section.locator('[data-field="inn"] dd').textContent())?.trim()
  const target = current === INN_A ? INN_B : INN_A

  await section.getByRole('button', { name: EDIT_CTA }).click()

  // --- состояние «ошибка валидации» ---
  const field = section.getByLabel('ИНН', { exact: true })
  await field.fill(broken(target))
  await section.getByRole('button', { name: SAVE_CTA }).click()

  const alert = section.locator('[data-field="inn"] [role="alert"]')
  await expect(alert).toHaveText(INVALID_TAX_ID)
  // Текст стоит НИЖЕ поля, а не рядом и не над ним (§ Экран 3).
  const fieldBox = await field.boundingBox()
  const alertBox = await alert.boundingBox()
  expect(alertBox?.y ?? 0).toBeGreaterThan(fieldBox?.y ?? 0)

  // Цвет ошибки — токен `--destructive`, а не литерал и не акцент (§ Color).
  //
  // Сравнивать с СЫРЫМ значением токена нельзя: в `index.css` он записан как
  // `oklch(70% .19 25)`, а `getComputedStyle` возвращает нормализованное
  // `oklch(0.7 0.19 25)` — тот же цвет, другая запись, и сравнение строк
  // краснеет на верной вёрстке. Поэтому токен прогоняется через тот же
  // нормализатор: применяется к пробному элементу, и читается уже computed.
  const destructive = await page.evaluate(() => {
    const probe = document.createElement('span')
    probe.style.color = getComputedStyle(document.documentElement)
      .getPropertyValue('--destructive')
      .trim()
    document.body.append(probe)
    const normalized = getComputedStyle(probe).color
    probe.remove()
    return normalized
  })
  await expect(alert).toHaveCSS('color', destructive)

  // Поле помечено невалидным и связано с текстом ошибки программно: цвет
  // никогда не единственный носитель различия (WCAG 1.4.1).
  await expect(field).toHaveAttribute('aria-invalid', 'true')
  const describedBy = await field.getAttribute('aria-describedby')
  expect(describedBy).toBe(await alert.getAttribute('id'))

  // Введённое значение осталось: набирать заново — наказание за опечатку.
  await expect(field).toHaveValue(broken(target))

  // --- состояние «сохранение» и возврат в просмотр ---
  await field.fill(target)
  const accepted = page.waitForResponse(
    (response) => response.url().includes(COMMAND_URL) && response.request().method() === 'POST',
  )
  await section.getByRole('button', { name: SAVE_CTA }).click()
  expect((await accepted).status()).toBe(200)

  await expect(section).toHaveAttribute('data-editing', 'false')
  await expect(section.locator('[data-field="inn"] dd')).toHaveText(target)

  // Шапка карточки перечитана: она показывает то же значение, что полка.
  await expect(page.locator('[data-slot="card-header"]')).toContainText(target)
})

test('правка трёх реквизитов уходит ОДНИМ запросом со всеми ключами', async ({ page }) => {
  const bodies: Record<string, unknown>[] = []
  page.on('request', (request) => {
    if (!request.url().includes(COMMAND_URL)) return
    bodies.push(JSON.parse(request.postData() ?? '{}') as Record<string, unknown>)
  })

  const section = requisites(page)
  await section.getByRole('button', { name: EDIT_CTA }).click()

  // Каждое из трёх значений выбирается ОТЛИЧНЫМ от текущего: повторный прогон
  // спеки идёт по уже правленной карточке, и константы дали бы «изменений нет»
  // — форма справедливо не отправила бы команду, а спека упала бы на пустом
  // месте. Наблюдалось на втором прогоне.
  const currentInn = await section.getByLabel('ИНН', { exact: true }).inputValue()
  const currentKpp = await section.getByLabel('КПП', { exact: true }).inputValue()
  const currentOgrn = await section.getByLabel('ОГРН', { exact: true }).inputValue()
  const inn = currentInn === INN_A ? INN_B : INN_A
  const kpp = currentKpp === KPP_A ? KPP_B : KPP_A
  const ogrn = currentOgrn === OGRN_A ? OGRN_B : OGRN_A

  await section.getByLabel('ИНН', { exact: true }).fill(inn)
  await section.getByLabel('КПП', { exact: true }).fill(kpp)
  await section.getByLabel('ОГРН', { exact: true }).fill(ogrn)

  const accepted = page.waitForResponse((response) => response.url().includes(COMMAND_URL))
  await section.getByRole('button', { name: SAVE_CTA }).click()
  expect((await accepted).status()).toBe(200)
  await expect(section).toHaveAttribute('data-editing', 'false')

  // Единица отката — действие, а не поле (D-12): три поля обязаны уехать одним
  // вызовом, иначе на ленте появятся три записи и три кнопки «Откатить».
  expect(bodies).toHaveLength(1)
  expect(bodies[0].fields).toEqual({ inn, kpp, ogrn })
})

test('на экране ровно одна акцентная кнопка, подписи видны, цифры табличные', async ({
  page,
}) => {
  const section = requisites(page)
  await section.getByRole('button', { name: EDIT_CTA }).click()

  // § Accent reserved for, пункт 1, в границе D-22: на ЭКРАНЕ заливка одна, и в
  // режиме правки она принадлежит «Сохранить», а не «Написать заметку».
  // Ноль акцента был бы тем же дефектом, что нашёл план 01-07.
  await expectAccentButtons(page, 1)

  // Подпись видна ВСЕГДА, включая заполненное состояние (§ Typography).
  for (const label of ['Название юридического лица', 'ИНН', 'КПП', 'ОГРН', 'Юридический адрес']) {
    await expect(section.getByText(label, { exact: true })).toBeVisible()
  }

  // Табличные цифры у реквизитов и НЕ моноширинное начертание.
  const typography = await section
    .getByLabel('ИНН', { exact: true })
    .evaluate((node) => {
      const style = getComputedStyle(node)
      return { numeric: style.fontVariantNumeric, family: style.fontFamily }
    })
  expect(typography.numeric).toContain('tabular-nums')
  expect(typography.family).toContain('Inter')
  expect(typography.family).not.toContain('JetBrains Mono')

  // Ошибок пока нет — деструктив на экране не появляется до отказа.
  await expect(section.locator('[role="alert"]')).toHaveCount(0)
})

test('в правке акцент у «Сохранить», а «Написать заметку» нейтральна', async ({ page }) => {
  const accent = await accentColour(page)
  const addNote = page.locator('[data-slot="add-note"]')
  const section = requisites(page)

  // Исходное состояние: заливка у шапки. Без этой строки узел прошёл бы и на
  // карточке, где акцента не было изначально, — то есть доказывал бы не переход,
  // а факт.
  await expect(addNote).toHaveCSS('background-color', accent)

  await section.getByRole('button', { name: EDIT_CTA }).click()
  await expect(section).toHaveAttribute('data-editing', 'true')

  // Заливка ушла к «Сохранить», и на экране она по-прежнему одна.
  await expectAccentButtons(page, 1)
  await expect(addNote).not.toHaveCSS('background-color', accent)
  await expect(section.getByRole('button', { name: SAVE_CTA })).toHaveCSS(
    'background-color',
    accent,
  )

  // Выход из правки возвращает акцент шапке. Признак «идёт правка», не умеющий
  // сниматься, оставил бы карточку без первичной кнопки навсегда.
  await section.getByRole('button', { name: CANCEL_CTA }).click()
  await expect(section).toHaveAttribute('data-editing', 'false')
  await expectAccentButtons(page, 1)
  await expect(addNote).toHaveCSS('background-color', accent)
})

test('два открытых редактора не дают двух заливок', async ({ page }) => {
  // Случай, который сам D-22 не разбирает, но который порождается его
  // формулировкой «в любой момент ровно одна». Владелец акцента — редактор,
  // открытый ПОСЛЕДНИМ (`src/features/clients/editing.ts`).
  //
  // Второй редактор здесь — «Ответственный», а не «Кастомные поля»: определений
  // кастомных полей в сиде нет вовсе (`app.custom_field_def` пуст), секция
  // показывает пустое состояние и кнопки «Изменить» не предлагает. Свойство от
  // выбора пары редакторов не зависит, а узел на несуществующей кнопке был бы
  // пропущен, а не зелён.
  const accent = await accentColour(page)
  const section = requisites(page)
  const responsible = page.locator('[data-slot="facts-shelf"] [data-slot="responsible-section"]')

  await section.getByRole('button', { name: EDIT_CTA }).click()
  await expect(section).toHaveAttribute('data-editing', 'true')

  await responsible.getByRole('button', { name: EDIT_CTA }).click()
  await expect(responsible).toHaveAttribute('data-editing', 'true')

  // Оба ОТКРЫТЫ одновременно — утверждается прямо, иначе узел прошёл бы
  // потому, что второй редактор не открылся, а не потому, что правило работает.
  await expect(section).toHaveAttribute('data-editing', 'true')
  expect(await section.getByRole('button', { name: SAVE_CTA }).count()).toBe(1)
  expect(await responsible.getByRole('button', { name: SAVE_CTA }).count()).toBe(1)

  // Две кнопки «Сохранить» на экране — и ровно одна заливка. Акцент у открытого
  // последним, у первого — нейтральный `default`.
  await expectAccentButtons(page, 1)
  await expect(responsible.getByRole('button', { name: SAVE_CTA })).toHaveCSS(
    'background-color',
    accent,
  )
  await expect(section.getByRole('button', { name: SAVE_CTA })).not.toHaveCSS(
    'background-color',
    accent,
  )
  await expect(page.locator('[data-slot="add-note"]')).not.toHaveCSS('background-color', accent)

  // Закрытие открытого последним возвращает акцент предыдущему, а не гасит его.
  await responsible.getByRole('button', { name: CANCEL_CTA }).click()
  await expect(responsible).toHaveAttribute('data-editing', 'false')
  await expectAccentButtons(page, 1)
  await expect(section.getByRole('button', { name: SAVE_CTA })).toHaveCSS(
    'background-color',
    accent,
  )

  await section.getByRole('button', { name: CANCEL_CTA }).click()
  await expect(section).toHaveAttribute('data-editing', 'false')
})

test('пересечение xl в правке не оставляет экран без акцентной кнопки', async ({ page }) => {
  // `01-REVIEW § CR-02`. Полка отрисована ДВАЖДЫ и переключается CSS-ом, а
  // регистрация редактора до плана `01-23` не знала про видимость: пересечение
  // 1280px в правке оставляло скрытую копию зарегистрированной навсегда, шапка
  // снимала с себя акцент, и акцентных кнопок на экране становилось НОЛЬ.
  //
  // Это единственное место, где проверяется согласованность числа в JS
  // (`ClientCard.FACTS_SHELF_BREAKPOINT`) с брейкпойнтом `xl` в CSS: в jsdom
  // раскладки нет, и там это недоказуемо в принципе.
  const accent = await accentColour(page)
  const section = requisites(page)
  const addNote = page.locator('[data-slot="add-note"]')

  await section.getByRole('button', { name: EDIT_CTA }).click()
  await expect(section).toHaveAttribute('data-editing', 'true')
  await expectAccentButtons(page, 1)
  await expect(section.getByRole('button', { name: SAVE_CTA })).toHaveCSS(
    'background-color',
    accent,
  )

  // --- вниз через порог: полка прячется, акцент обязан вернуться шапке ---
  await page.setViewportSize({ width: 1180, height: 900 })
  await expect(page.locator('[data-slot="facts-shelf"]')).toBeHidden()

  await expectAccentButtons(page, 1)
  await expect(addNote).toHaveCSS('background-color', accent)

  // --- обратно вверх: акцент возвращается «Сохранить», правка не потерялась ---
  await page.setViewportSize({ width: 1440, height: 900 })
  await expect(page.locator('[data-slot="facts-shelf"]')).toBeVisible()
  await expect(section).toHaveAttribute('data-editing', 'true')

  await expectAccentButtons(page, 1)
  await expect(section.getByRole('button', { name: SAVE_CTA })).toHaveCSS(
    'background-color',
    accent,
  )
  await expect(addNote).not.toHaveCSS('background-color', accent)

  await section.getByRole('button', { name: CANCEL_CTA }).click()
  await expect(section).toHaveAttribute('data-editing', 'false')
})

test('эталонные длинные русские строки не ломают полку', async ({ page }) => {
  // § Copywriting: кириллица длиннее латиницы на 10–15%, и ни один контейнер не
  // имеет права ломаться на этих строках. jsdom этого не покажет — он не
  // раскладывает текст.
  const section = requisites(page)
  await section.getByRole('button', { name: EDIT_CTA }).click()

  await section.getByLabel('Название юридического лица', { exact: true }).fill(LONG_LEGAL_NAME)
  await section.getByLabel('Юридический адрес', { exact: true }).fill(LONG_ADDRESS)

  const overflow = await page.evaluate(() => {
    const shelf = document.querySelector('[data-slot="facts-shelf"]') as HTMLElement
    return {
      shelf: shelf.scrollWidth > shelf.clientWidth,
      page: document.documentElement.scrollWidth > window.innerWidth,
      width: shelf.getBoundingClientRect().width,
    }
  })
  expect(overflow.shelf).toBe(false)
  expect(overflow.page).toBe(false)
  expect(overflow.width).toBe(360)

  // Подпись поля осталась видимой рядом со своим значением.
  await expect(section.getByText('Название юридического лица', { exact: true })).toBeVisible()

  await section.getByRole('button', { name: CANCEL_CTA }).click()
  await expect(section).toHaveAttribute('data-editing', 'false')
})

test('правка карточки не делает ни одного внешнего запроса', async ({ page }) => {
  const external: string[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.hostname !== 'localhost' && url.hostname !== '127.0.0.1') external.push(request.url())
  })

  const section = requisites(page)
  await section.getByRole('button', { name: EDIT_CTA }).click()
  await section.getByLabel('Короткое название', { exact: true }).fill('Импульс')
  await section.getByRole('button', { name: CANCEL_CTA }).click()

  expect(external).toEqual([])
})

/**
 * Значение токена `--accent` в том же виде, в каком его отдаёт
 * `getComputedStyle().backgroundColor`.
 *
 * Вынесено отдельно, чтобы нормализация жила в ОДНОМ месте: её потребителей
 * теперь двое — счётчик и проверка «в полке акцента нет».
 */
async function accentColour(page: import('@playwright/test').Page): Promise<string> {
  return page.evaluate(() => {
    // Токен `--accent` записан в `index.css` как `oklch(85% .13 165)`, а
    // `getComputedStyle(node).backgroundColor` возвращает нормализованное
    // `oklch(0.85 0.13 165)`. Сравнение сырого токена с computed-значением не
    // совпадает НИКОГДА — счётчик возвращал 0 на любой вёрстке, и проверка
    // «акцента нет» была вакуумно зелёной. Поэтому токен прогоняется через тот
    // же нормализатор: применяется к пробному элементу и читается уже computed.
    const raw = getComputedStyle(document.documentElement).getPropertyValue('--accent').trim()

    // Защита от вакуумности №1: токен обязан существовать. Если тема
    // переименует переменную, счётчик молча начал бы возвращать ноль на любой
    // вёрстке, и все ожидания ниже стали бы бессмысленными.
    if (raw === '') {
      throw new Error('токен --accent не объявлен на :root — замер акцента был бы вакуумным')
    }

    const probe = document.createElement('span')
    probe.style.backgroundColor = raw
    document.body.append(probe)
    const accent = getComputedStyle(probe).backgroundColor
    probe.remove()

    // Защита от вакуумности №2: токен обязан РАЗРЕШИТЬСЯ в цвет. Нечитаемое
    // значение браузер молча отбрасывает, и проба остаётся прозрачной — тогда
    // счётчик считал бы прозрачные узлы, то есть половину страницы.
    if (accent === '' || accent === 'rgba(0, 0, 0, 0)') {
      throw new Error(`токен --accent (${raw}) не разрешился в цвет: проба осталась прозрачной`)
    }

    return accent
  })
}

/**
 * Сколько ВИДИМЫХ кнопок на экране залито акцентом.
 *
 * **Область обхода — документ, предмет — видимая часть экрана, и это не одно и
 * то же.** D-22 (`01-UI-SPEC.md:281`) говорит «на ЭКРАНЕ»; до плана `01-23`
 * докстрока приравнивала экран к документу, а счётчик считал в том числе
 * скрытые кнопки. Цена ошибки измерена: `01-REVIEW § CR-02` — пересечение
 * брейкпойнта `xl` в правке оставляет акцент на «Сохранить» СКРЫТОЙ копии
 * полки, на экране акцентных кнопок ноль, а этот счётчик вернул бы 1 и узел
 * был бы зелёным на сломанном экране. Расходились не число и факт, а понятие и
 * его замер.
 *
 * **Считаются именно кнопки, а не любые узлы.** Пункты 3 и 4 того же закрытого
 * списка прямо РАЗРЕШАЮТ акцент на неинтерактивных индикаторах: полоса
 * активного пункта навигации (`src/components/NavSidebar.tsx`, есть на каждом
 * маршруте за логином) и текущая позиция скраббера времени
 * (`src/components/TimeScrubber.tsx`, внутри ленты карточки). Счёт по всем узлам
 * не дал бы единицы никогда, и правило стало бы недостижимым.
 *
 * Три вероятных «ремонта» этого счётчика запрещены все, и по одной причине —
 * они молча заново открывают разрыв, ради которого D-22 и поднят: сузить
 * область обратно до полки (тест перестанет мерить экран), подогнать число под
 * факт (`toBe(3)` сломается на первом же маршруте без скраббера) и **считать
 * скрытые узлы** (счётчик перестанет мерить экран во второй раз, теперь
 * незаметно).
 *
 * Считается вычисленный `background-color` против значения токена `--accent`, а
 * не наличие класса: класс `bg-accent`, не породивший CSS, дал бы зелёную
 * проверку на прозрачной кнопке — ровно тот тихий отказ, от которого защищает
 * правило 8 гейта дизайн-системы.
 */
async function accentNodes(page: import('@playwright/test').Page): Promise<number> {
  const accent = await accentColour(page)
  return page.evaluate((accent) => {
    const all = Array.from(document.querySelectorAll('button, [role="button"]'))

    // Отрисованность спрашивается у браузера, а не выводится из стилей узла:
    // `getComputedStyle(node).backgroundColor` внутри предка с `display:none`
    // возвращает ЗАЯВЛЕННЫЙ цвет, то есть скрытая акцентная кнопка неотличима
    // от видимой. Отсутствие метода — падение, а не тихий `?.`: иначе сужение
    // молча исчезнет и вернётся ровно та вакуумность, из-за которой правка и
    // делается.
    const visible = all.filter((node) => {
      if (typeof node.checkVisibility !== 'function') {
        throw new Error('браузер не умеет checkVisibility — замер акцента был бы вакуумным')
      }
      return node.checkVisibility({ checkVisibilityCSS: true, checkOpacity: true })
    })

    // Защита от вакуумности №3. Прежний сторож — возврат отрицательного числа
    // при отсутствии полки — исчез вместе с границей полки, и без замены тест
    // на пустой странице отвечал бы нулём: «акцента нет» стало бы неотличимо
    // от «страница не отрисовалась». С плана `01-23` требуется ВИДИМАЯ кнопка:
    // «на странице есть кнопки, но ни одной на экране» — это тоже неотрисованная
    // страница, просто её труднее заметить.
    // Форма та же, что у самопроверки гейта дизайн-системы и у
    // `assert tables` в `test_db_guards.py`: падение, а не молчание.
    if (visible.length === 0) {
      throw new Error('на экране нет ни одной видимой кнопки — замер акцента был бы вакуумным')
    }

    return visible.filter((node) => getComputedStyle(node).backgroundColor === accent).length
  }, accent)
}

/**
 * На экране ровно `expected` акцентных кнопок — в устоявшемся состоянии.
 *
 * `expect.poll`, а не одиночный `expect(await accentNodes(page))`, и причина
 * измерена, а не предположена: кнопка анимирует смену цвета
 * (`transition-colors duration-[120ms]`, `src/components/ui/button.tsx`), а
 * `getComputedStyle` в середине перехода возвращает ПРОМЕЖУТОЧНЫЙ цвет —
 * равный ни акценту, ни фону. Одиночный замер сразу после клика ловил именно
 * его: после «Отмена» счётчик давал 0, пока шапка докрашивалась обратно.
 *
 * D-22 говорит о СОСТОЯНИЯХ экрана («в просмотре — „Написать заметку“, в правке
 * — „Сохранить“»), а не о кадрах перехода между ними, и замер обязан мерить то
 * же понятие.
 *
 * Защиты от вакуумности этим не смягчаются: они бросают исключение, а не
 * возвращают число, и `expect.poll` доводит его до падения теста.
 */
async function expectAccentButtons(
  page: import('@playwright/test').Page,
  expected: number,
): Promise<void> {
  await expect.poll(() => accentNodes(page)).toBe(expected)
}
