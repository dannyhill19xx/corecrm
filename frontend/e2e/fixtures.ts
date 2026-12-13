/**
 * Предусловия браузерного сьюта — **объявленные, а не подразумеваемые** (D-76).
 *
 * ## Что было не так
 *
 * Зелень сьюта зависела от двух вещей, которых он про себя не говорил.
 *
 * 1. **Под какой учётной записью его запустили.** Одной командой
 *    `npx playwright test` сьют давал `37 passed, 1 failed, 1 did not run`:
 *    `custom-field.spec.ts` требует администратора, а переменные окружения несли
 *    менеджера. Полные 39 из 39 воспроизводились только «двухучётной
 *    процедурой» — руками, двумя запусками с разным окружением. Связь назвал ещё
 *    план `01-17` («стоит закрепить тестом в следующей фазе, а не оставлять
 *    совпадением») и не закрепил.
 * 2. **На каком профиле сида загружены данные.** На `small` узел
 *    `history-feed.spec.ts` про скраббер краснел (самая старая засечка `2023-11`
 *    против ожидаемой `≤ 2023-10`), на `large` был зелёным. Обнаружено при
 *    пересчёте фазы планом `01-22` и записано в `deferred-items.md`.
 * 3. **Есть ли доступ к БД контура.** `ask-deeplink.spec.ts` читал
 *    `CORECRM_E2E_PSQL` прямо у себя и сам решал пропустить узел про пересборку
 *    индекса. Пятое условие, о котором сьют молчал, — после учётки, профиля
 *    сида, чужого клиента и вторых учётных данных. Объявлено ниже
 *    ({@link CONTOUR_SQL}) вместе с адресатом прогона.
 *
 * Прогон, зелень которого зависит от необъявленных условий, свидетельством не
 * является: он не отличает «продукт работает» от «сегодня повезло с окружением».
 *
 * ## Что здесь сделано
 *
 * * **Учётки названы ролями.** Спека просит `manager` или `admin`, а не читает
 *   `CORECRM_E2E_*` по месту. Какая переменная за какой ролью стоит, объявлено
 *   один раз — здесь. Ровно поэтому в спеках `process.env` больше нет ни разу.
 * * **Учётка выбирается ПРОЕКТОМ, а не процедурой.** `playwright.config.ts`
 *   объявляет два проекта, и одна команда прогоняет весь сьют целиком.
 *   Двухучётная процедура `01-17` перестала быть процедурой.
 * * **Профиль сида проверяется один раз за прогон и падением, а не пропуском.**
 *   Пропуск означал бы «сьют считается пройденным» — то есть ровно ту
 *   недостоверность, из-за которой D-76 и заведён. Проверяется он у источника
 *   (глубина ленты первой карточки), а не по красному узлу где-то в середине
 *   прогона, из которого причина не читается.
 *
 * ## Чего здесь НЕТ намеренно
 *
 * Отсутствие учётных данных по-прежнему даёт **пропуск с причиной**, а не
 * падение: «нечего проверять» и «проверено» обязаны различаться в выводе, и это
 * свойство сьюта с плана `01-06`. Разница с профилем сида существенная: без
 * учётки контур не поднят вовсе и проверять физически нечего, а с загруженным не
 * тем профилем контур поднят, сьют выполняется и лжёт о результате.
 */

import { expect, test as base, type Page } from '@playwright/test'

/**
 * Кто запускает спеку. Имя роли — единственное, что спека про учётку знает.
 *
 * `neighbour` — третья роль, и она НЕ с сида (план `11-20`). Это первый
 * администратор ВТОРОГО контура, заведённого продуктовой командой
 * `bin/corecrm tenant create`: приёмка фазы 11 меряет то, чего на одном контуре
 * не бывает вовсе, — числа вкладки «Здоровье» у тенанта A при работе тенанта B
 * (проба 5) и имя контура в 32 знака в верхней панели (проба 7). Сид контуров с
 * таким именем не заводит, а пароль первого администратора команда печатает
 * один раз, поэтому учётка приезжает переменными, как две остальные.
 *
 * `chooser` — четвёртая роль, и тоже НЕ с сида (план `12-20`, задача Б UI-SPEC
 * фазы 12). Это одна почта с одним паролем в ДВУХ контурах, заведённых
 * `bin/corecrm tenant create --admin-password`: вход такой учёткой отвечает 409 с
 * выбором контура (`11-21`), и только так снимается третий путь «экран входа без
 * бренда». Сид двух контуров с общей учёткой не заводит; войти ею без выбора
 * контура нельзя, поэтому {@link signIn} для неё не годится — спека зовёт
 * {@link credentialsOf} и заполняет форму сама.
 */
export type AccountRole = 'manager' | 'admin' | 'neighbour' | 'chooser'

interface AccountDeclaration {
  /** Как роль называется на сиде — для текста пропуска, а не для логики. */
  readonly onSeed: string
  readonly emailVariable: string
  readonly passwordVariable: string
}

/**
 * Соответствие «роль → переменные окружения». Единственное место, где оно
 * записано.
 *
 * Администратор приезжает во ВТОРОЙ паре переменных, а не в первой, и это не
 * произвол: `revert.spec.ts` уже использует `CORECRM_E2E_SECOND_*` как «того,
 * кто видит больше», и переименование пар сломало бы документированную процедуру
 * `01-17` ради косметики.
 */
const ACCOUNTS: Readonly<Record<AccountRole, AccountDeclaration>> = {
  manager: {
    onSeed: 'manager-8',
    emailVariable: 'CORECRM_E2E_EMAIL',
    passwordVariable: 'CORECRM_E2E_PASSWORD',
  },
  admin: {
    onSeed: 'admin',
    emailVariable: 'CORECRM_E2E_SECOND_EMAIL',
    passwordVariable: 'CORECRM_E2E_SECOND_PASSWORD',
  },
  neighbour: {
    onSeed: 'нет на сиде — первый администратор контура из bin/corecrm tenant create',
    emailVariable: 'CORECRM_E2E_NEIGHBOUR_EMAIL',
    passwordVariable: 'CORECRM_E2E_NEIGHBOUR_PASSWORD',
  },
  chooser: {
    onSeed: 'нет на сиде — одна учётка в двух контурах из bin/corecrm tenant create (ответ 409)',
    emailVariable: 'CORECRM_E2E_CHOOSER_EMAIL',
    passwordVariable: 'CORECRM_E2E_CHOOSER_PASSWORD',
  },
}

export interface Credentials {
  readonly email: string
  readonly password: string
}

/** Профиль сида, на котором сьют является свидетельством. */
export const REQUIRED_SEED_PROFILE = 'large'

/**
 * Самая старая запись первой карточки обязана быть не новее этого месяца.
 *
 * Это тот же порог, по которому меряет скраббер в `history-feed.spec.ts`: глубина
 * ленты — три года (D-15), и сентябрь 2023 обязан быть достижим за одно действие.
 * Здесь он спрашивается у источника, поэтому неверный профиль называет себя сам.
 */
export const OLDEST_MONTH_AT_MOST = '2023-10'

const PROFILE_DEMAND =
  `сьют требует профиль ${REQUIRED_SEED_PROFILE}: ` +
  `самая старая засечка ожидается ≤ ${OLDEST_MONTH_AT_MOST}. ` +
  `Загрузите его командой: bin/corecrm seed --profile ${REQUIRED_SEED_PROFILE}`

/**
 * Одно приёмочное разрешение. Тип общий затем, чтобы узлы ПЕЧАТАЛИ вьюпорт в
 * своих сообщениях, а не опирались на `beforeEach` молча.
 */
export interface AcceptanceViewport {
  readonly width: number
  readonly height: number
}

/**
 * КОНВЕРТ ПРИЁМОЧНЫХ РАЗРЕШЕНИЙ — общий дом для ВСЕХ браузерных спек.
 *
 * **Что это.** Конверт § Density Acceptance `02-UI-SPEC.md`: пара разрешений, на
 * которой приёмочные пункты секции ОБЯЗАНЫ держаться. Эталонное первое (1440×900),
 * второе добавлено планом `02-62` после того, как человек нашёл нарушение пункта 2
 * именно на нём (UAT фазы 2, § Tests, тест 7).
 *
 * **Это ДВЕ ТОЧКИ, а не диапазон, и тип это утверждает.** Кортеж из двух, а не
 * массив: третье разрешение не «расширит охват», а не соберётся компилятором.
 * Свойство объявляется на двух измеренных точках, и ниже второй из них оно НЕ
 * объявляется вовсе — так сказано прозой пункта 2, и это названная граница, а не
 * пробел.
 *
 * **Проба 1279×720 в конверт НЕ ВХОДИТ.** Она живёт отдельной константой
 * `NARROW_VIEWPORT` в `e2e/ask-stream.spec.ts` вместе со своим доводом: там
 * мерится то, что раскладка ОБЯЗАНА выдержать ниже порога широкой раскладки, а не
 * приёмочное свойство. Дописать её сюда нельзя по двум причинам сразу —
 * приёмочного свойства она не объявляет, и сторож домов читает заявление конверта
 * шаблоном на РОВНО ДВЕ пары чисел.
 *
 * **Почему числа при этом ЕЩЁ РАЗ стоят литералами в `ask-stream.spec.ts`, и
 * убирать их нельзя.** Там они объявлены как `REFERENCE_VIEWPORT` и
 * `SECOND_VIEWPORT`, и эту ФОРМУ читает регуляркой сторож домов
 * (`src/features/ask/AskAnswer.test.tsx`, describe «сторож: приёмочный минимум
 * ленты и конверт разрешений объявлены ОДИН раз»). Присвоить их из этого дома
 * значило бы сделать шаблон ненайденным, а «НЕ НАЙДЕНО» сторож считает
 * РАСХОЖДЕНИЕМ — то есть отказ сказал бы «величина уехала» там, где уехал ФОРМАТ.
 * Ложно-красный этого класса фаза уже платила. Поэтому связь трёх домов держит
 * УТВЕРЖДЕНИЕ, а не присваивание: сторож сводит этот дом, константы спеки и прозу
 * пункта и краснеет на расхождении любого из них.
 */
export const ACCEPTANCE_ENVELOPE: readonly [AcceptanceViewport, AcceptanceViewport] = [
  { width: 1440, height: 900 },
  { width: 1280, height: 720 },
]

/**
 * Клиент, ответственный за которого — НЕ вошедший человек.
 *
 * Нужен `nonexistence.spec.ts`, чтобы «чужая запись» вообще существовала: без
 * него проверяется только несуществующий идентификатор, то есть половина
 * правила 4 § Экрана 8.
 */
export const FOREIGN_CLIENT: {
  readonly id: string | undefined
  readonly hint: string
} = {
  id: process.env.CORECRM_E2E_FOREIGN_CLIENT_ID,
  hint: process.env.CORECRM_E2E_FOREIGN_CLIENT_HINT ?? 'Северный Стандарт',
}

/**
 * ПЯТОЕ предусловие сьюта: команда доступа к БД контура.
 *
 * Оно было необъявленным — `ask-deeplink.spec.ts` читал `CORECRM_E2E_PSQL` по
 * месту и решал за сьют сам, — тогда как четыре остальных (учётка ролью, профиль
 * сида, чужой клиент, вторые учётные данные) объявлены здесь. Условие, о котором
 * сьют молчит, и есть тот способ, которым его зелень перестаёт быть
 * свидетельством: она перестаёт отличать «продукт работает» от «сегодня повезло
 * с окружением».
 *
 * **Пропуск остаётся пропуском, и это разница с профилем сида.** Без доступа к
 * базе проверять физически нечего: пересборка нарезки продуктовой поверхностью
 * не выражается вовсе (у индексатора нет HTTP-входа), и единственный честный
 * способ её изобразить — положить строки другой версии прямо в базу.
 *
 * **У прогона назван адресат.** Узел «ссылка переживает пересборку индекса»
 * закрывает клаузу критерия 2 требования `ASK-04` — «после пересборки индекса
 * ссылка ведёт туда же». Прогоняет его **задача 3 плана `02-28`** на уже
 * поднятом контуре профиля `large`. Объявить предусловие и не назвать, кто узел
 * прогонит, значило бы оставить `ASK-04` без сквозного свидетельства, а строку
 * карты валидации — без адреса.
 */
export const CONTOUR_SQL: string | undefined = process.env.CORECRM_E2E_PSQL

/**
 * Команда доступа к БД контура — или `null`, если её НЕТ.
 *
 * **ПУСТАЯ переменная означает НЕЗАДАННУЮ, и это правило проекта, а не вкус
 * (`IN-02`, ревью волн 19-23).** Прежняя форма спрашивала ровно
 * `CONTOUR_SQL !== undefined`, то есть на `CORECRM_E2E_PSQL=` (пусто) отвечала
 * «доступ есть». Дальше узел не пропускался, а ИСПОЛНЯЛСЯ и падал внутри
 * `execSync('')` — то есть отказ называл не тот дефект: вместо «пятое предусловие
 * сьюта не выполнено» читатель получал ошибку запуска пустой команды. Соседнее
 * правило существует и непусто: `backend/tests/conftest.py::resolve_service`
 * своей докстрокой объявляет пустую строку незаданной, и все резолверы проекта
 * читаются так же.
 *
 * Дом правила ОДИН — эта функция. `hasContourSql` спрашивает её же, и спека берёт
 * команду отсюда, а не читает `CONTOUR_SQL` по месту: два чтения одной переменной
 * с разным правилом и есть тот канал, которым «пропуск» и «падение» разъезжаются.
 */
export function contourSql(): string | null {
  const declared = (CONTOUR_SQL ?? '').trim()
  return declared === '' ? null : declared
}

/** Есть ли доступ к БД контура. Узел, которому он нужен, спрашивает это. */
export function hasContourSql(): boolean {
  return contourSql() !== null
}

/**
 * Текст пропуска: называет и переменную, и способ её задать, и адресата прогона.
 *
 * Форма та же, что у {@link missingAccountReason}: причина обязана читаться из
 * вывода прогона, а не из плана.
 */
export const MISSING_CONTOUR_SQL =
  'нужна команда доступа к БД контура: CORECRM_E2E_PSQL, например ' +
  '"docker exec -i corecrm-p10-db psql -qtAX -U corecrm -d corecrm". ' +
  'Пересборка нарезки продуктовой поверхностью не выражается: у индексатора нет ' +
  'HTTP-входа, и другого способа изобразить смену chunker_version нет. ' +
  'Прогон с заданной переменной — задача 3 плана 02-28, требование ASK-04'

/**
 * ШЕСТОЕ предусловие (план `12-20`, задача Г UI-SPEC фазы 12): команда, печатающая
 * вывод `corecrm version` В КОНТЕЙНЕРЕ контура, например
 * `docker exec corecrm-api-1 corecrm version`.
 *
 * Задача Г требует, чтобы «О системе» печатала ТУ ЖЕ строку версии, что колесо,
 * установленное в образ. Экран и ручка `/api/system/version` — один источник
 * (процесс `api`); второй, независимый от HTTP, есть только у оператора — вывод
 * подкоманды в контейнере. Сравнивать экран с литералом в спеке значило бы
 * проверить спеку, а не колесо.
 *
 * **Отсутствие — падение, а не пропуск:** узел без этой команды не доказывает
 * задачу Г ничем, и пропуск был бы зелёным ни о чём. Пустая строка — незаданная
 * (правило `IN-02`, как у {@link contourSql}).
 */
export function versionCommand(): string | null {
  const declared = (process.env.CORECRM_E2E_VERSION_COMMAND ?? '').trim()
  return declared === '' ? null : declared
}

/** Учётные данные роли. `null` — их в окружении нет. */
export function credentialsOf(role: AccountRole): Credentials | null {
  const declared = ACCOUNTS[role]
  const email = process.env[declared.emailVariable]
  const password = process.env[declared.passwordVariable]
  if (!email || !password) return null
  return { email, password }
}

/** Есть ли в окружении учётка этой роли. Спеки со второй учёткой спрашивают её. */
export function hasAccount(role: AccountRole): boolean {
  return credentialsOf(role) !== null
}

function missingAccountReason(role: AccountRole): string {
  const declared = ACCOUNTS[role]
  return (
    `нужен поднятый контур с сидом и учётка «${role}» (на сиде — ${declared.onSeed}): ` +
    `${declared.emailVariable} и ${declared.passwordVariable}`
  )
}

/**
 * Итог проверки профиля сида. Считается ОДИН раз за процесс-воркер, а воркер у
 * сьюта один (`workers: 1` — вход отзывает все сессии человека, см. конфиг).
 */
type SeedVerdict = { readonly ok: true } | { readonly ok: false; readonly reason: string }

let seedVerdict: SeedVerdict | null = null

type Probe =
  | { readonly stage: 'ok'; readonly oldest: string }
  | { readonly stage: 'empty' }
  | { readonly stage: 'login'; readonly status: number }
  | { readonly stage: 'clients'; readonly status: number }
  | { readonly stage: 'history'; readonly status: number }

/**
 * Глубина ленты первой карточки — глазами БРАУЗЕРА, а не node'ового клиента.
 *
 * Cookie сессии выдаётся с `Secure` (`api/auth.py`), и node'овый
 * `APIRequestContext` её по http не отправляет вовсе: проверка отвечала `401` и
 * обвиняла профиль сида в том, чего он не делал. Chrome для `localhost` и
 * `127.0.0.1` считает происхождение доверенным и cookie принимает — то есть
 * единственный клиент, который здесь говорит правду, это сам браузер. Заодно
 * запрос идёт ровно тем путём, которым ходит приложение.
 *
 * **Вход тоже идёт запросом, а не формой.** Помощник {@link signIn} ждёт
 * перехода на список клиентов, и на профиле, где такой учётки нет вовсе, он
 * упёрся бы в таймаут ожидания адреса — то есть предусловие сообщало бы «не
 * дождался страницы» вместо «не тот профиль». Причина обязана быть в тексте
 * отказа, иначе харнесс повторяет ровно ту ошибку, которую закрывает.
 */
async function measureSeedDepth(page: Page, login: Credentials): Promise<SeedVerdict> {
  const refuse = (detail: string): SeedVerdict => ({
    ok: false,
    reason: `${PROFILE_DEMAND}\nЧто увидел сьют: ${detail}`,
  })

  // Относительным адресам нужно происхождение: без перехода страница `about:blank`.
  await page.goto('/login')

  const probe: Probe = await page.evaluate(async (credentials) => {
    const entered = await fetch('/api/auth/login', {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(credentials),
    })
    if (!entered.ok) return { stage: 'login' as const, status: entered.status }

    const listed = await fetch('/api/clients', { credentials: 'include' })
    if (!listed.ok) return { stage: 'clients' as const, status: listed.status }
    const first = ((await listed.json()) as { items?: { id: string }[] }).items?.[0]
    if (first === undefined) return { stage: 'empty' as const }

    // Первая карточка, а не произвольная: именно её открывают спеки, и именно её
    // глубину меряет скраббер.
    const history = await fetch(`/api/clients/${encodeURIComponent(first.id)}/history`, {
      credentials: 'include',
    })
    if (!history.ok) return { stage: 'history' as const, status: history.status }
    const feed = (await history.json()) as { oldest_at?: string | null }
    return { stage: 'ok' as const, oldest: feed.oldest_at ?? '' }
  }, login)

  if (probe.stage === 'login') {
    return refuse(
      `учётка ${login.email} не входит (ответ ${probe.status}). ` +
        'Либо пароль не тот, либо на загруженном профиле сида такой учётки нет вовсе',
    )
  }
  if (probe.stage === 'clients') return refuse(`список клиентов отвечает ${probe.status}`)
  if (probe.stage === 'empty') return refuse('список клиентов пуст — сид не загружен вовсе')
  if (probe.stage === 'history') return refuse(`лента первой карточки отвечает ${probe.status}`)

  const oldest = probe.oldest.slice(0, 7)
  if (oldest === '') return refuse('у первой карточки нет истории вовсе')
  if (oldest > OLDEST_MONTH_AT_MOST) {
    return refuse(`самая старая запись первой карточки — ${oldest}`)
  }
  return { ok: true }
}

export interface SuiteOptions {
  /**
   * Учётка, под которой идёт проект. Задаётся в `playwright.config.ts`, а не в
   * спеке: выбор учётки — свойство прогона, а не свойство сценария.
   */
  readonly account: AccountRole
}

export const test = base.extend<SuiteOptions & { readonly contour: void }>({
  account: ['manager', { option: true }],

  /**
   * Предусловия прогона. Автоматическая фикстура: спеке не нужно помнить, что
   * их надо попросить, — забытая просьба и была бы тем самым необъявленным
   * условием.
   */
  contour: [
    async ({ account, page }, use, testInfo) => {
      const login = credentialsOf(account)
      testInfo.skip(login === null, missingAccountReason(account))
      if (login === null) return

      if (seedVerdict === null) {
        seedVerdict = await measureSeedDepth(page, login)
        // Замер входил в контур, поэтому страница осталась вошедшей. Узлу это
        // состояние не принадлежит: `login.spec.ts` начинается с экрана входа, а
        // вошедшего человека маршрут с него уводит. Возвращаем страницу в то
        // состояние, в котором её ожидает любой узел, — предусловие не имеет
        // права быть ещё и условием.
        await page.context().clearCookies()
      }
      // Падение, а не пропуск: пропущенный узел считается пройденным, и сьют
      // снова стал бы зелёным на данных, на которых он ничего не проверяет.
      if (!seedVerdict.ok) throw new Error(seedVerdict.reason)

      await use()
    },
    { auto: true },
  ],
})

export { expect }

/**
 * Войти под ролью.
 *
 * Cookie гасится ПЕРЕД заходом на `/login`: экран входа для уже вошедшего
 * человека перенаправляет на точку входа, и формы, которую ждёт спека, на
 * странице не появляется вовсе.
 *
 * ## Вход ведёт на `/activity`, а не на `/clients` (фаза 6, `UI-01`)
 *
 * Точка входа продукта переехала планом фазы 6 (`app/routes.tsx::ENTRY_POINT`),
 * а помощник продолжал ждать `**\/clients` — и ждал его до таймаута. Следствие
 * было НЕ ЛОКАЛЬНЫМ: `signIn` зовут ВСЕ браузерные спеки, то есть весь сьют не
 * мог войти вовсе, и каждый его узел падал в `beforeEach` с сообщением про
 * навигацию. Найдено планом `09-13` при первом прогоне телефонии; починено там
 * же, потому что без входа не снимается ни одно число приёмки.
 *
 * **Список клиентов при этом остаётся обещанием помощника**, и это не
 * инерция: `history-feed.spec.ts`, `ask-*.spec.ts` и `nonexistence.spec.ts`
 * нажимают строку клиента СРАЗУ после входа. Помощник поэтому делает два шага —
 * дожидается настоящей точки входа и переходит на список, — а не подменяет
 * ожидание вторым адресом: первое утверждает, что вход СОСТОЯЛСЯ, второе
 * готовит обстановку.
 */
export async function signIn(page: Page, role: AccountRole): Promise<void> {
  const login = credentialsOf(role)
  if (login === null) throw new Error(missingAccountReason(role))

  await page.context().clearCookies()
  await page.goto('/login')
  await page.getByLabel('Электронная почта').fill(login.email)
  await page.getByLabel('Пароль').fill(login.password)
  await page.getByRole('button', { name: 'Войти' }).click()
  await page.waitForURL('**/activity')
  await page.goto('/clients')
  await page.waitForURL('**/clients')
}
