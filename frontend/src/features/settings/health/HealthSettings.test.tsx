/**
 * Экран 41 «Настройки → Здоровье» — восьмая вкладка, строго read-only.
 *
 * **Узлы стоят НА ФИКСТУРАХ ответа, собранных из ТИПОВ** (`api-types.d.ts`):
 * фикстура, набранная руками без типа, переживёт день, когда поле переименуют,
 * и узел останется зелёным о форме, которой больше нет. Живой сервер — предмет
 * `11-20` (браузер), а не этого файла: подменённый ответ доказывает, что экран
 * умеет напечатать слово, и ничего не говорит о том, что сервер умеет его
 * вывести (§ Цепочка звеньев критерия 4, звено 8).
 *
 * **Узлы по ИСХОДНИКУ дерева читают файлы как текст** — форма
 * `TelephonySettings.test.tsx`. Два из них (арифметика над датами и таблицы)
 * охраняют ОТСУТСТВИЕ, а отсутствие по отрисованному дереву не меряется:
 * порог, посчитанный во фронтенде, на фикстуре выглядит ровно так же, как
 * слово, присланное сервером.
 *
 * **Имена классов, отсутствие которых утверждается, собраны из частей** —
 * довод `ChannelStub.test.tsx`: узел, утверждающий отсутствие акцента или
 * моноширинного, не имеет права сам попадать в счёт гейтов `design-lint`.
 */

import { QueryClientProvider } from '@tanstack/react-query'
import { createMemoryHistory } from '@tanstack/react-router'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { AppRouter, createAppRouter, createQueryClient } from '@/app/router'
import { resetSession, signIn, useSession } from '@/features/auth/session'
import {
  CONTOUR_HEALTH_KEY,
  HEALTH_CAPABILITY,
  HEALTH_ERRORS_SHOWN,
  HEALTH_POLL_INTERVAL_MS,
  fetchContourHealth,
  HealthRequestError,
  type ChannelHealthRow,
  type ComponentHealthRow,
  type ContourHealthView,
  type ErrorGroup,
} from '@/features/settings/health/api'
import { HealthErrorRow } from '@/features/settings/health/HealthErrorRow'
import { HealthRow } from '@/features/settings/health/HealthRow'
import { HealthSettings, toHealthView } from '@/features/settings/health/HealthSettings'
import {
  CHANNEL_STUB,
  CHANNEL_STUB_UNKNOWN,
  CTA_RETRY,
  CTA_SHOW_MORE,
  CTA_SIGN_OUT,
  EMPTY_HEALTH_ERRORS_BODY,
  EMPTY_HEALTH_ERRORS_TITLE,
  EMPTY_VALUE,
  ERROR_LOAD,
  HEALTH_AS_OF,
  HEALTH_COMPONENTS,
  HEALTH_DONE_24H,
  HEALTH_ERRORS_WINDOW,
  HEALTH_FIRST_AT,
  HEALTH_LAST_SUCCESS,
  HEALTH_NO_SUCCESS_YET,
  HEALTH_PENDING,
  HEALTH_REPEATS,
  HEALTH_SECTION_CHANNELS,
  HEALTH_SECTION_ENGINE,
  HEALTH_SECTION_ERRORS,
  HEALTH_SECTION_PASSES,
  HEALTH_SECTION_QUEUES,
  HEALTH_STATES,
  HEALTH_SUBTITLE,
  HEALTH_UNITS,
  NOT_FOUND_TITLE,
  SETTINGS_TABS_LABEL,
  SETTINGS_TAB_AGENT,
  SETTINGS_TAB_FIELDS,
  SETTINGS_TAB_HEALTH,
  SETTINGS_TAB_MAIL,
  SETTINGS_TAB_MESSENGERS,
  SETTINGS_TAB_PIPELINE,
  SETTINGS_TAB_TASK_STAGES,
  SETTINGS_TAB_TEAM,
  SETTINGS_TAB_TELEPHONY,
  SYSTEM_MODEL_CONFIGURED,
  SYSTEM_MODEL_DOWN,
  SYSTEM_MODEL_NOT_CONFIGURED,
  SYSTEM_MODEL_UP,
} from '@/lib/copy'
import { formatDateTime } from '@/lib/datetime'
import { meFixture } from '@/test/meFixture'

/* ====================================================================== */
/* Фикстуры — из типов ответа, а не руками.                               */
/* ====================================================================== */

const AT = '2026-09-07T06:14:00Z'
const FIRST_AT = '2026-09-07T05:03:00Z'
const AS_OF = '2026-09-07T11:02:00Z'

/** То, что напечатает экран, — тем же форматтером, что у экрана: часовой пояс узла не трогается. */
const WHEN = formatDateTime(AT) ?? AT
const FIRST_WHEN = formatDateTime(FIRST_AT) ?? FIRST_AT

function component(key: string, overrides: Partial<ComponentHealthRow> = {}): ComponentHealthRow {
  return {
    key,
    state: 'working',
    pending: 0,
    done_24h: 4,
    last_success_at: AT,
    success_traced: true,
    channel: null,
    ...overrides,
  }
}

function channel(key: string, overrides: Partial<ChannelHealthRow> = {}): ChannelHealthRow {
  return {
    channel: key,
    state: 'working',
    stub_reason: null,
    last_success_at: AT,
    done_24h: 38,
    ...overrides,
  }
}

function group(overrides: Partial<ErrorGroup> = {}): ErrorGroup {
  return {
    component: 'agent',
    code: 'agent.account_missing',
    reason: 'В тенанте нет учётки с ролью агента.',
    repeats: 12,
    first_at: FIRST_AT,
    last_at: AT,
    ...overrides,
  }
}

/**
 * Обычная вкладка (состояние 1): по строке каждого рода, у которого своя
 * форма, — очередь с ожидающими, проход с каналом, проход без следа, канал
 * работающий, молчащий и заглушенный, движок и одна группа ошибок.
 */
function view(overrides: Partial<ContourHealthView> = {}): ContourHealthView {
  return {
    as_of: AS_OF,
    errors_window_days: 7,
    queues: [
      component('agent', { state: 'stuck', pending: 12, done_24h: 0 }),
      component('indexer'),
    ],
    channels: [
      channel('email', { state: 'silent', done_24h: 0 }),
      channel('telegram'),
      channel('whatsapp', {
        state: 'off',
        stub_reason: 'no_public_endpoint',
        last_success_at: null,
        done_24h: null,
      }),
    ],
    engine: { model: 'available', done_24h: null, last_success_at: null },
    passes: [
      // Как ответил бы сервер с быстрой задачи `261108-u11`: у прохода-опроса числа
      // нет (единица — прогон, прогонов продукт не записывает); записи — у строки канала.
      component('tgingest', { channel: 'telegram', pending: null, done_24h: null }),
      // Как ответил бы сервер: у записи `sweep` адреса успеха нет (`11-27`, D-11-32).
      component('sweep', {
        state: 'waiting',
        pending: null,
        done_24h: null,
        last_success_at: null,
        success_traced: false,
      }),
    ],
    errors: [group()],
    ...overrides,
  }
}

/* ====================================================================== */
/* Узлы по исходнику дерева — общая машинка.                              */
/* ====================================================================== */

const TREE = join(process.cwd(), 'src', 'features', 'settings', 'health')

interface TreeFile {
  readonly name: string
  readonly text: string
}

/** Файлы дерева, которые едут в поставку. Тесты сами называют запрещённое и из скана исключены. */
function treeSources(): TreeFile[] {
  return readdirSync(TREE)
    .filter((name) => /\.(ts|tsx)$/.test(name) && !name.includes('.test.'))
    .map((name) => ({ name, text: readFileSync(join(TREE, name), 'utf8') }))
}

const blank = (fragment: string) => fragment.replace(/[^\n]/g, ' ')

/**
 * Исходник с ЗАТЁРТЫМИ комментариями и — по желанию — содержимым строк.
 *
 * Нумерация строк сохраняется: отказ обязан назвать файл и строку. Шаблонная
 * строка затирается текстом, но НЕ выражениями `${…}`: порог, спрятанный в
 * подстановку, остаётся кодом и виден узлу.
 */
function scrub(text: string, strings: 'keep' | 'blank'): string {
  let out = ''
  const modes: Array<'code' | 'template'> = ['code']
  const depth: number[] = [0]
  let index = 0
  while (index < text.length) {
    const mode = modes[modes.length - 1]
    const char = text[index] ?? ''
    const next = text[index + 1] ?? ''
    if (mode === 'template') {
      if (char === '\\') {
        out += strings === 'blank' ? blank(text.slice(index, index + 2)) : text.slice(index, index + 2)
        index += 2
      } else if (char === '`') {
        out += char
        modes.pop()
        index += 1
      } else if (char === '$' && next === '{') {
        out += '${'
        modes.push('code')
        depth.push(0)
        index += 2
      } else {
        out += strings === 'blank' ? blank(char) : char
        index += 1
      }
      continue
    }
    if (char === '/' && next === '/') {
      const end = text.indexOf('\n', index)
      const stop = end === -1 ? text.length : end
      out += blank(text.slice(index, stop))
      index = stop
      continue
    }
    if (char === '/' && next === '*') {
      const end = text.indexOf('*/', index + 2)
      const stop = end === -1 ? text.length : end + 2
      out += blank(text.slice(index, stop))
      index = stop
      continue
    }
    if (char === "'" || char === '"') {
      let stop = index + 1
      while (stop < text.length && text[stop] !== char && text[stop] !== '\n') {
        stop += text[stop] === '\\' ? 2 : 1
      }
      const literal = text.slice(index, stop + 1)
      out += strings === 'blank' ? char + blank(literal.slice(1, -1)) + char : literal
      index = stop + 1
      continue
    }
    if (char === '`') {
      out += char
      modes.push('template')
      index += 1
      continue
    }
    if (char === '{') depth[depth.length - 1] = (depth[depth.length - 1] ?? 0) + 1
    if (char === '}') {
      if (modes.length > 1 && depth[depth.length - 1] === 0) {
        out += char
        modes.pop()
        depth.pop()
        index += 1
        continue
      }
      depth[depth.length - 1] = (depth[depth.length - 1] ?? 0) - 1
    }
    out += char
    index += 1
  }
  return out
}

/** «файл:строка: фрагмент» для каждой строки, где сработал образец. */
function hits(files: readonly TreeFile[], pattern: RegExp, strings: 'keep' | 'blank'): string[] {
  const found: string[] = []
  for (const file of files) {
    scrub(file.text, strings)
      .split(/\r?\n/)
      .forEach((line, index) => {
        if (pattern.test(line)) {
          const original = file.text.split(/\r?\n/)[index] ?? ''
          found.push(`${file.name}:${index + 1}: ${original.trim().slice(0, 120)}`)
        }
      })
  }
  return found
}

/**
 * ЧИСЛА, которым в дереве законно стоять, — и только они. Каждое объявлено
 * ОДНОЙ константой в `api.ts`, и ни одно не является ПОРОГОМ, сравниваемым со
 * значением ответа: классификацию делает сервер (P11-04), и второго дома у
 * правила «сколько молчания считается молчанием» здесь нет.
 *
 *   • `HEALTH_POLL_INTERVAL_MS` — интервал опроса (P11-12): ЧАСТОТА чтения,
 *     а не мера состояния; цена агрегатного запроса снята планом `11-10`;
 *   • `HEALTH_ERRORS_SHOWN` — окно раздела ошибок, 20 групп (§ Экран 41,
 *     состояние 9): решает, СКОЛЬКО строк нарисовать, а не КАКОЕ слово поставить;
 *   • `FORBIDDEN_STATUS` — код протокола HTTP, а не величина из ответа: 403
 *     означает «вкладки этому человеку не полагается» (`AgentMetrics.tsx:130`);
 *   • `PROGRAMMATIC_FOCUS_ONLY` — значение атрибута `tabIndex` строки, которую
 *     фокусирует программа после последней «Показать ещё» (WR-48), а не мера.
 *
 * Пятое число сюда добавляется ПРАВКОЙ ЭТОГО СПИСКА с доводом, а не молча:
 * отказ узла называет все исключения поимённо.
 */
const DECLARED_NUMBERS: ReadonlyMap<string, string> = new Map([
  ['HEALTH_POLL_INTERVAL_MS', 'интервал опроса, P11-12'],
  ['HEALTH_ERRORS_SHOWN', 'окно раздела ошибок, § Экран 41 состояние 9'],
  ['FORBIDDEN_STATUS', 'код протокола HTTP 403, AgentMetrics.tsx:130'],
  // WR-48: значение атрибута HTML, а не мера состояния — строка, которую фокусирует
  // программа после последней «Показать ещё», в порядок табуляции не встаёт.
  ['PROGRAMMATIC_FOCUS_ONLY', 'tabIndex −1 программного фокуса, WR-48'],
])

/** Числовой литерал кода: `30_000`, `20`, `0`, `1.5`. Цифра внутри имени (`h2`) литералом не является. */
const NUMBER_LITERAL = /(?<![\w$.])\d[\d_]*(?:\.\d+)?(?:[eE][+-]?\d+)?n?(?![\w$])/

/** Любое прикосновение к часам или к арифметике дат. */
const DATE_ARITHMETIC = /\bDate\b|\bgetTime\b|\bvalueOf\b|\bperformance\.now\b|\bTemporal\b/

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

/* ====================================================================== */
/* Задача 1 — клиент вкладки и две строки.                                */
/* ====================================================================== */

describe('Экран 41 — клиент вкладки: один запрос и интервал опроса именованной константой', () => {
  it('вкладка читает ОДИН адрес — GET /api/settings/health — и ключ у неё свой', async () => {
    const asked: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        asked.push(String(input))
        return { ok: true, status: 200, json: async () => view() }
      }),
    )

    const answer = await fetchContourHealth()

    expect(asked).toEqual(['/api/settings/health'])
    expect(answer.as_of).toBe(AS_OF)
    expect(CONTOUR_HEALTH_KEY).toEqual(['settings', 'health'])
  })

  it('интервал опроса — 30 с (P11-12), и это число живёт РОВНО в одном месте', () => {
    // Цена агрегатного запроса снята планом `11-10` ДО ввода (`11-10-SUMMARY.md` § 3,
    // `MEASURED_COST`): худший прогон — девятая часть четверти интервала. Число
    // интервала поэтому не правится; правка его здесь — решение контракта.
    expect(HEALTH_POLL_INTERVAL_MS).toBe(30_000)
  })

  it('ответ не той формы — отказ на границе json(), а не падение внутри разметки', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: true, status: 200, json: async () => null })),
    )
    await expect(fetchContourHealth()).rejects.toThrow()
  })

  it.each([
    ['массив', []],
    ['пустой объект', {}],
    ['тело отказа прокси', { detail: 'Bad gateway' }],
    ['без раздела ошибок', { ...view(), errors: undefined }],
    ['движок не объект', { ...view(), engine: null }],
  ])(
    'ответ 200 не той формы (%s) — отказ на границе json(), а не TypeError в разметке (WR-42)',
    async (_, body) => {
      // Проверка была только «объект и не null»: `[]`, `{}` и тело отказа прокси
      // проходили, и `toHealthView` падал на `view.queues.map` уже в рендере —
      // человек видел экран ошибки маршрутизатора вместо «Не удалось загрузить».
      vi.stubGlobal(
        'fetch',
        vi.fn(async () => ({ ok: true, status: 200, json: async () => body })),
      )
      await expect(fetchContourHealth()).rejects.toThrow(HealthRequestError)
    },
  )
})

describe('Экран 41 — строка состояния: ОДИН компонент на четыре раздела, печатает то, что дали', () => {
  const name = HEALTH_COMPONENTS.agent ?? ''
  const state = HEALTH_STATES.stuck ?? ''
  const counts = [HEALTH_PENDING(12), HEALTH_DONE_24H(0, HEALTH_UNITS.agent ?? ['', '', ''])]

  it('три строки: название, «слово · последний успех», числа', () => {
    render(
      <ul>
        <HealthRow name={name} state={state} tail={HEALTH_LAST_SUCCESS(WHEN)} counts={counts} />
      </ul>,
    )
    const row = screen.getByTestId('health-row')
    expect(row.querySelector('[data-slot="health-row-name"]')?.textContent).toBe('Ходы агента')
    expect(row.querySelector('[data-slot="health-row-state"]')?.textContent).toBe(
      `Стоит · последний успех ${WHEN}`,
    )
    expect(row.querySelector('[data-slot="health-row-counts"]')?.textContent).toBe(
      'ожидают 12 · 0 ходов за сутки',
    )
  })

  it('доступное имя строки читается ЦЕЛИКОМ одним узлом, сегменты разделены ТОЧКОЙ', () => {
    // Узел на ПОЛНОЙ строке, а не на вхождении подстроки: порознь сегменты
    // бессмысленны, и разделитель « · » диктор не читает (§ Accessibility).
    //
    // WR-47 ревью фазы 11: имя — текстом `sr-only`, а видимые сегменты скрыты от
    // диктора, форма имени контура в `AppShell`. `aria-label` на некликабельном
    // `li` NVDA и JAWS в режиме обзора не объявляют (читают детей, с непрочитанным
    // «·»), а VoiceOver читает его ВДОБАВОК к видимым детям — строка звучала дважды.
    render(
      <ul>
        <HealthRow name={name} state={state} tail={HEALTH_LAST_SUCCESS(WHEN)} counts={counts} />
      </ul>,
    )
    const row = screen.getByTestId('health-row')
    expect(row.getAttribute('aria-label'), 'имя строки повешено aria-label на li').toBeNull()
    const spoken = Array.from(row.querySelectorAll('.sr-only'))
    expect(spoken.map((node) => node.textContent)).toEqual([
      `Ходы агента. Стоит. Ожидают 12, 0 ходов за сутки. Последний успех ${WHEN}.`,
    ])
    const visible = Array.from(row.querySelectorAll('[data-slot^="health-row-"]'))
    expect(visible).toHaveLength(3)
    expect(
      visible.filter((node) => node.getAttribute('aria-hidden') !== 'true').map((node) => node.getAttribute('data-slot')),
      'видимый сегмент строки читается диктором второй раз',
    ).toEqual([])
  })

  it('сегмента, которого нет, НЕТ: без чисел строка не несёт третьей строки ВОВСЕ, а не пустую', () => {
    // Пол 72 (§ Новые динамические высоты): компонент в «Не подключено» чисел не
    // имеет, и «0 за сутки» у неподключённого было бы числом о том, чего нет.
    render(
      <ul>
        <HealthRow
          name="WhatsApp"
          state={HEALTH_STATES.off ?? ''}
          tail={CHANNEL_STUB.no_public_endpoint?.why ?? ''}
          counts={[]}
        />
      </ul>,
    )
    const row = screen.getByTestId('health-row')
    expect(
      row.querySelector('[data-slot="health-row-counts"]')?.outerHTML ?? null,
      'строка без чисел несёт третью строку — пусть и пустую: сегмент, которого нет, обязан не рисоваться',
    ).toBeNull()
    // Видимых строк ДВЕ; третий ребёнок — текст для диктора (`sr-only`, WR-47).
    expect(row.querySelectorAll(':scope > [aria-hidden="true"]')).toHaveLength(2)
    expect(row.textContent).not.toContain('за сутки')
    expect(row.textContent).not.toContain('ожидают')
  })

  it('хвоста нет — вторая строка несёт одно слово, без висячего разделителя', () => {
    render(
      <ul>
        <HealthRow name="Движок" state="Модель отвечает" tail={null} counts={[]} />
      </ul>,
    )
    const line = screen.getByTestId('health-row').querySelector('[data-slot="health-row-state"]')
    expect(line?.textContent).toBe('Модель отвечает')
    expect(screen.getByTestId('health-row').querySelector('.sr-only')?.textContent).toBe(
      'Движок. Модель отвечает.',
    )
  })
})

describe('Экран 41 — мэппер ответа: ОДНО место сборки сегментов', () => {
  it('строка СО СЛЕДОМ: `null` последнего успеха печатается СЛОВОМ, а не прочерком (P11-26)', () => {
    // Прочерк означает «неизвестно», а здесь известно: у записи реестра есть
    // адрес успеха (`success_traced`), и успеха по нему не было. Этим вкладка
    // отличается от `SystemVersionScreen`, где `null` — прочерк. Исключение
    // правила — строка без следа, узел ниже: P11-26 у строк со следом не ослаблен.
    const traced = component('relay', { state: 'waiting', last_success_at: null, success_traced: true })
    const relay = toHealthView(view({ passes: [traced] })).passes[0]
    expect(relay?.tail).toBe(HEALTH_NO_SUCCESS_YET)
    expect(relay?.tail).not.toBe(EMPTY_VALUE)
  })

  it('строка БЕЗ СЛЕДА (`success_traced: false`) даты не печатает: «не наблюдается» — не «успеха не было» (D-11-32)', async () => {
    // Сервер сказал признаком, что у записи реестра адреса успеха нет (`11-27`):
    // `null` даты у такой строки — «не наблюдается», и слово P11-26 утверждало бы
    // то, чего сервер не знает. Различие держит СЕРВЕР, а не список компонентов во
    // фронтенде (второй дом реестра) — прямая родня строки движка (D-11-31).
    const untraced = component('sweep', {
      state: 'waiting',
      pending: null,
      done_24h: null,
      last_success_at: null,
      success_traced: false,
    })
    const shaped = toHealthView(view({ passes: [untraced] })).passes[0]
    expect(shaped?.tail).toBeNull()
    expect(shaped?.name).toBe(HEALTH_COMPONENTS.sweep)
    expect(shaped?.state).toBe(HEALTH_STATES.waiting)

    serve(view({ passes: [untraced] }))
    mountTab()
    await screen.findAllByTestId('health-row')
    const row = rowNamed(HEALTH_COMPONENTS.sweep ?? 'sweep')
    expect(line(row, 'state')).toBe(HEALTH_STATES.waiting)
    // `textContent` строки несёт и текст для диктора (`sr-only`): слова нет ни там, ни там.
    expect(row.textContent).not.toContain(HEALTH_NO_SUCCESS_YET)
  })

  it('строка компонента в `off` сегмента даты не печатает: компонента в контуре нет — ни «успеха ещё не было», ни даты (WR-G02)', async () => {
    // Канал с полугодом приёма, которому затем выключили конфиг или поставили
    // `forbidden_by_law` (41-ФЗ): сервер отдаёт `off` и `null` даты, а след у записи
    // реестра ЕСТЬ (`success_traced: true`). Слово P11-26 сказало бы «успеха ещё не
    // было» о канале, который работал: `null` у `off` — «не наблюдается» (чтение опроса
    // берёт только ВКЛЮЧЁННЫЕ строки конфига). Правило то же, что у чисел `off` —
    // их нет вовсе. Решение — по СОСТОЯНИЮ с сервера, а не по ключу и не по `null`:
    // дата у `off`, если бы и приехала, тоже не печатается.
    const switchedOff = (last: string | null) =>
      component('tgingest', {
        channel: 'telegram',
        state: 'off',
        pending: null,
        done_24h: null,
        last_success_at: last,
        success_traced: true,
      })
    for (const last of [null, AT]) {
      const shaped = toHealthView(view({ passes: [switchedOff(last)] })).passes[0]
      expect(shaped?.tail, `\`off\` при дате ${String(last)}`).toBeNull()
      expect(shaped?.state).toBe(HEALTH_STATES.off)
    }

    serve(view({ passes: [switchedOff(null)] }))
    mountTab()
    await screen.findAllByTestId('health-row')
    const row = rowNamed('Приём сообщений · Telegram')
    expect(line(row, 'state')).toBe(HEALTH_STATES.off)
    // И видимая строка, и текст для диктора (`sr-only`): слова P11-26 нет ни там, ни там.
    expect(row.textContent).not.toContain(HEALTH_NO_SUCCESS_YET)
    expect(line(row, 'counts')).toBeNull()
  })

  it('`null` чисел — сегмента нет; ноль — печатается: «0 ходов за сутки» и «ожидают 0» суть меры', () => {
    const shaped = toHealthView(view())
    const sweep = shaped.passes.find((row) => row.id === 'sweep')
    expect(sweep?.counts).toEqual([])
    const agent = shaped.queues.find((row) => row.id === 'agent')
    expect(agent?.counts).toEqual(['ожидают 12', '0 ходов за сутки'])
    const indexer = shaped.queues.find((row) => row.id === 'indexer')
    expect(indexer?.counts).toEqual(['ожидают 0', '4 записи за сутки'])
  })

  it('канал в `off` называет причину ОДНИМ полем — `why`; `what` и `next` не печатаются', () => {
    // Строка берётся по состоянию с сервера, а не по имени канала: решать по
    // имени фронтенду запрещено и в узлах (`test_channel_stub.py`, D-11-34).
    const stubbed = view().channels.find((row) => row.state === 'off')
    const whatsapp = toHealthView(view()).channels.find((row) => row.id === stubbed?.channel)
    const stub = CHANNEL_STUB.no_public_endpoint
    expect(whatsapp?.tail).toBe(stub?.why)
    expect(whatsapp?.counts).toEqual([])
    expect(whatsapp?.name).toBe('WhatsApp')
  })

  it('неизвестная причина заглушки вырождается ВИДИМО — в существующую `CHANNEL_STUB_UNKNOWN`', () => {
    // Ключ вне словаря — не повод для пустого места на месте даты: тихих
    // заглушек нет. Вырождение у формы одно и живёт в `ChannelStub.tsx`.
    const unknown = toHealthView(
      view({
        channels: [
          channel('telegram', {
            state: 'off',
            stub_reason: 'probe_reason' as ChannelHealthRow['stub_reason'],
            last_success_at: null,
            done_24h: null,
          }),
        ],
      }),
    ).channels[0]
    expect(unknown?.tail).toBe(CHANNEL_STUB_UNKNOWN)
  })

  it('проход с каналом называется «{компонент} · {канал}» существующей подписью канала', () => {
    const tgingest = toHealthView(view()).passes.find((row) => row.id === 'tgingest')
    expect(tgingest?.name).toBe('Приём сообщений · Telegram')
    // Числа у прохода-опроса нет — строка не повторяет «Telegram · 38 записей» (261108-u11).
    expect(tgingest?.counts).toEqual([])
  })
})

describe('Экран 41 — группа ошибок: своя анатомия, деструктивом не красится', () => {
  const MONO = ['font', 'mono'].join('-')
  const DESTRUCTIVE = ['destructive'].join('')

  it('«когда · компонент», причина весом 400, «повторы · впервые · код» с кодом моноширинным', () => {
    const [shaped] = toHealthView(view()).errors
    expect(shaped).toBeDefined()
    if (shaped === undefined) return
    render(
      <ul>
        <HealthErrorRow {...shaped} />
      </ul>,
    )
    const row = screen.getByTestId('health-error-row')
    expect(row.querySelector('[data-slot="health-error-lead"]')?.textContent).toBe(
      `${WHEN} · Ходы агента`,
    )
    const reason = row.querySelector('[data-slot="health-error-reason"]')
    expect(reason?.textContent).toBe('В тенанте нет учётки с ролью агента.')
    expect(reason?.className).not.toContain('font-semibold')
    expect(row.querySelector('[data-slot="health-error-trail"]')?.textContent).toBe(
      `${HEALTH_REPEATS(12)} · ${HEALTH_FIRST_AT(FIRST_WHEN)} · agent.account_missing`,
    )
    const code = within(row).getByText('agent.account_missing')
    expect(code.className.split(/\s+/)).toContain(MONO)
    // Код читается как текст: имени сверх написанного у него нет (§ Accessibility).
    expect(code.getAttribute('aria-label')).toBeNull()
  })

  it('ни один узел строки ошибки не красится деструктивом (P11-24): это ДАННЫЕ о прошлом', () => {
    const [shaped] = toHealthView(view()).errors
    if (shaped === undefined) throw new Error('фикстура без группы ошибок')
    const { container } = render(
      <ul>
        <HealthErrorRow {...shaped} />
      </ul>,
    )
    const painted = Array.from(container.querySelectorAll('*')).filter((node) =>
      node.className.toString().includes(DESTRUCTIVE),
    )
    expect(painted).toEqual([])
  })

  it('«1 повтор» печатается, а не скрывается (P11-11)', () => {
    const [shaped] = toHealthView(view({ errors: [group({ repeats: 1 })] })).errors
    expect(shaped?.trail[0]).toBe('1 повтор')
  })
})

describe('Экран 41 — классификацию делает СЕРВЕР: в дереве нет ни порога, ни арифметики над датами', () => {
  it('в дереве фазы нет ни часов, ни арифметики дат', () => {
    const found = hits(treeSources(), DATE_ARITHMETIC, 'blank')
    expect(
      found,
      'состояние считает сервер (P11-04): фронтенд, сравнивающий дату с порогом, — второй дом ' +
        'правила «сколько молчания считается молчанием», и два дома расходятся на первой калибровке',
    ).toEqual([])
  })

  it('числовых литералов в дереве нет, кроме ОБЪЯВЛЕННЫХ констант — и исключения названы', () => {
    const files = treeSources()
    const found = hits(files, NUMBER_LITERAL, 'blank')
    const declaration = /^export const ([A-Z_]+) = /
    const undeclared = found.filter((hit) => {
      const [file, , ...rest] = hit.split(':')
      const name = declaration.exec(rest.join(':').trim())?.[1]
      return !(file === 'api.ts' && name !== undefined && DECLARED_NUMBERS.has(name))
    })
    expect(
      undeclared,
      `число во фронтенде вкладки — второй дом правила (P11-04, \`05-14\`). Законных чисел ${DECLARED_NUMBERS.size}, и ` +
        'каждое объявлено одной константой в api.ts: ' +
        Array.from(DECLARED_NUMBERS, ([constant, why]) => `${constant} (${why})`).join('; ') +
        '. Следующее вносится правкой DECLARED_NUMBERS с доводом, а не молча',
    ).toEqual([])
    // Канарейка: исключения ЖИВЫ — каждое найдено ровно одной строкой. Список,
    // переживший свои константы, прикрывал бы чужое число под их именем.
    const declared = found.filter((hit) => !undeclared.includes(hit))
    expect(declared).toHaveLength(DECLARED_NUMBERS.size)
  })

  it('ни одной таблицы: `components/ui/table` в дереве не импортируется (P11-27)', () => {
    const found = [
      ...hits(treeSources(), /@\/components\/ui\/table\b/, 'keep'),
      ...hits(treeSources(), /<(table|thead|tbody|tr|td|th)\b|role=["'](table|grid|row|cell|gridcell)["']/, 'keep'),
    ]
    expect(
      found,
      'сетка «компонент · состояние · ожидают · за сутки» с линиями и есть запрещённый ' +
        'enterprise data-grid (P11-27): строки — список, а не таблица',
    ).toEqual([])
  })

  it('машинка узлов видит то, что обязана: подсаженные срывы находятся своей строкой', () => {
    // Канарейка самих узлов: гейт, зелёный без своей проверки, гейтом не является.
    const planted: TreeFile[] = [
      {
        name: 'Probe.tsx',
        text: [
          "import { Table } from '@/components/ui/table'",
          '// Date.now() в комментарии — не код',
          "const label = 'h-[96px] и 3600 в строке — не числа'",
          'const silent = Date.now() - new Date(row.last_success_at).getTime() > 3_600_000',
          'const tail = `${row.pending > 0 ? HEALTH_STATES.stuck : label}`',
          'export const HEALTH_POLL_INTERVAL_MS = 30_000',
          '<h2 className="text-heading">{title}</h2>',
        ].join('\n'),
      },
    ]
    expect(hits(planted, DATE_ARITHMETIC, 'blank')).toEqual([
      'Probe.tsx:4: const silent = Date.now() - new Date(row.last_success_at).getTime() > 3_600_000',
    ])
    expect(hits(planted, NUMBER_LITERAL, 'blank')).toEqual([
      'Probe.tsx:4: const silent = Date.now() - new Date(row.last_success_at).getTime() > 3_600_000',
      'Probe.tsx:5: const tail = `${row.pending > 0 ? HEALTH_STATES.stuck : label}`',
      'Probe.tsx:6: export const HEALTH_POLL_INTERVAL_MS = 30_000',
    ])
    expect(hits(planted, /@\/components\/ui\/table\b/, 'keep')).toEqual([
      "Probe.tsx:1: import { Table } from '@/components/ui/table'",
    ])
  })
})

/* ====================================================================== */
/* Задача 2 — вкладка целиком.                                            */
/* ====================================================================== */

/** Адреса, по которым вкладка сходила сама, — в порядке запросов. */
let asked: string[] = []

/**
 * Сеть вкладки: каждый следующий запрос получает следующий ответ, последний
 * повторяется. Опрос меряется ЧИСЛОМ запросов, поэтому мок отвечает по
 * порядку, а не константой. Число вместо ответа — код отказа.
 */
function serve(...answers: ReadonlyArray<ContourHealthView | number>) {
  asked = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      asked.push(String(input))
      const answer = answers[Math.min(asked.length, answers.length) - 1]
      if (typeof answer === 'number') {
        return { ok: false, status: answer, json: async () => ({ detail: 'отказ' }) }
      }
      return { ok: true, status: 200, json: async () => answer }
    }),
  )
}

/** Ответ, который не приходит: первая загрузка, застывшая во времени. */
function serveNothing() {
  asked = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      asked.push(String(input))
      return new Promise<never>(() => undefined)
    }),
  )
}

/** Клиент запросов — ПРИЛОЖЕНИЯ, с его умолчаниями (`retry: false`, без опроса по фокусу). */
function mountTab() {
  const client = createQueryClient()
  const utils = render(
    <QueryClientProvider client={client}>
      <HealthSettings />
    </QueryClientProvider>,
  )
  return { client, ...utils }
}

const section = (slot: string) => {
  const found = document.querySelector<HTMLElement>(`[data-section="${slot}"]`)
  if (found === null) throw new Error(`секции ${slot} на вкладке нет`)
  return found
}

const rowsOf = (slot: string) => Array.from(section(slot).querySelectorAll<HTMLElement>('li'))

const rowNamed = (name: string) => {
  const row = screen
    .getAllByTestId('health-row')
    .find((item) => item.querySelector('[data-slot="health-row-name"]')?.textContent === name)
  if (row === undefined) throw new Error(`строки «${name}» на вкладке нет`)
  return row
}

const line = (row: HTMLElement, slot: 'name' | 'state' | 'counts') =>
  row.querySelector(`[data-slot="health-row-${slot}"]`)?.textContent ?? null

describe('Экран 41 — вкладка целиком: пять секций, возраст данных, срок ошибок', () => {
  it('пять секций в ОБЪЯВЛЕННОМ порядке, каждая — h2 и `ul role="list"`; заголовков на строках нет', async () => {
    serve(view())
    mountTab()
    await screen.findAllByTestId('health-row')

    const headings = Array.from(document.querySelectorAll('section h2')).map((node) => node.textContent)
    expect(headings).toEqual([
      HEALTH_SECTION_QUEUES,
      HEALTH_SECTION_CHANNELS,
      HEALTH_SECTION_ENGINE,
      HEALTH_SECTION_PASSES,
      HEALTH_SECTION_ERRORS,
    ])
    for (const slot of ['queues', 'channels', 'engine', 'passes', 'errors']) {
      expect(section(slot).querySelector('ul[role="list"]'), slot).not.toBeNull()
    }
    // Пять секций по десять строк дали бы пятьдесят заголовков (§ Accessibility).
    expect(document.querySelectorAll('li h1, li h2, li h3, li h4')).toHaveLength(0)
    expect(document.querySelectorAll('h2')).toHaveLength(5)
  })

  it('под подзаголовком — возраст данных «Данные на {…}»: экран, обновляющийся сам, говорит, на какой момент он верен', async () => {
    serve(view())
    mountTab()
    expect(await screen.findByText(HEALTH_AS_OF(formatDateTime(AS_OF) ?? AS_OF))).toBeDefined()
    expect(screen.getByText(HEALTH_SUBTITLE)).toBeDefined()
  })

  it('срок раздела ошибок справа от заголовка приезжает ИЗ ОТВЕТА, а не из литерала (`05-14`)', async () => {
    serve(view({ errors_window_days: 5 }))
    mountTab()
    expect(await screen.findByText(HEALTH_ERRORS_WINDOW(5))).toBeDefined()
    expect(screen.queryByText(HEALTH_ERRORS_WINDOW(7))).toBeNull()
  })

  it('строку движка, канала и прохода печатает ТОТ ЖЕ `HealthRow`: строк другого рода в четырёх секциях нет', async () => {
    serve(view())
    mountTab()
    await screen.findAllByTestId('health-row')
    for (const slot of ['queues', 'channels', 'engine', 'passes']) {
      const rows = rowsOf(slot)
      expect(rows.length, slot).toBeGreaterThan(0)
      expect(
        rows.filter((row) => row.dataset.testid !== 'health-row').map((row) => row.outerHTML),
        `секция ${slot}: строка нарисована не HealthRow`,
      ).toEqual([])
    }
    // И по исходнику: `<li` рисуют ровно два компонента дерева, а сборка строк —
    // одна, в мэппере. Вторая копия строки разошлась бы на первом новом сегменте.
    const listItems = hits(treeSources(), /<li\b/, 'blank')
    expect(
      listItems.map((hit) => hit.split(':')[0]).sort(),
      'строку состояния рисует ОДИН компонент на четыре раздела (§ Component Inventory): ' +
        listItems.join('; '),
    ).toEqual(['HealthErrorRow.tsx', 'HealthRow.tsx'])
  })

  it('строка движка — `HEALTH_SECTION_ENGINE` и слово НАБЛЮДЕНИЯ `SYSTEM_MODEL_UP`/`DOWN` (P11-07, 2026-11-08), без ключа реестра', async () => {
    serve(view())
    const first = mountTab()
    await screen.findAllByTestId('health-row')
    const [row] = rowsOf('engine')
    expect(rowsOf('engine')).toHaveLength(1)
    expect(row && line(row, 'name')).toBe(HEALTH_SECTION_ENGINE)
    expect(row && line(row, 'state')).toBe(SYSTEM_MODEL_UP)
    // Сервер отдаёт дату и число движка `null` ВСЕГДА (`11-10`, ответ ASK виден
    // только автору): «успеха ещё не было» рядом с «Модель отвечает» было бы
    // утверждением, которого сервер не делал.
    expect(row?.textContent).not.toContain(HEALTH_NO_SUCCESS_YET)
    // Поле `model` ответа вкладки — исход живой пробы (`11-25`), и строка
    // печатает его словом НАБЛЮДЕНИЯ. Слова НАСТРОЙКИ принадлежат экрану
    // «О системе» (решение владельца 14): напечатанные здесь, они сказали бы
    // «адрес задан» там, где сервер сообщил «модель ответила».
    expect(row?.textContent).not.toContain(SYSTEM_MODEL_CONFIGURED)
    expect(row?.textContent).not.toContain(SYSTEM_MODEL_NOT_CONFIGURED)
    first.unmount()

    serve(view({ engine: { model: 'unavailable', done_24h: null, last_success_at: null } }))
    mountTab()
    await screen.findAllByTestId('health-row')
    const [down] = rowsOf('engine')
    expect(down && line(down, 'state')).toBe(SYSTEM_MODEL_DOWN)
    expect(down?.textContent).not.toContain(SYSTEM_MODEL_CONFIGURED)
    expect(down?.textContent).not.toContain(SYSTEM_MODEL_NOT_CONFIGURED)
  })
})

describe('Экран 41 — состояние кодируется ТОЛЬКО словом', () => {
  const STATES = ['working', 'waiting', 'silent', 'stuck', 'off'] as const

  it('пять строк, различающихся одним состоянием, различаются в разметке ТОЛЬКО словом', async () => {
    // Ни цвета, ни глифа, ни веса, ни атрибута сверх слова (§ Color): строка
    // «Работает» ничем не отличается от строки «Стоит», кроме самого слова.
    // Строки без сегмента даты: у `off` его нет по P11-26 (WR-G02), и это держит
    // свой узел мэппера; хвост `HealthRow` получает готовым текстом того же узла
    // разметки, так что предмет этого узла — оформление слова — без него цел.
    serve(
      view({ queues: STATES.map((state) => component('agent', { state, success_traced: false })) }),
    )
    mountTab()
    await screen.findAllByTestId('health-row')
    const markup = rowsOf('queues').map((row, index) =>
      row.outerHTML.split(HEALTH_STATES[STATES[index] ?? 'working'] ?? '').join('{слово}'),
    )
    expect(new Set(markup).size, markup.join('\n')).toBe(1)
    expect(section('queues').querySelector('svg')).toBeNull()
  })

  it('цветов вне нейтрали на вкладке нет: ни акцента, ни деструктива, ни светофора', async () => {
    serve(view())
    const { container } = mountTab()
    await screen.findAllByTestId('health-row')
    const PAINT = new RegExp(
      ['accent', 'destructive', 'red', 'green', 'yellow', 'amber', 'orange', 'emerald', 'lime', 'blue', 'sky']
        .map((hue) => `-${hue}\\b`)
        .join('|'),
    )
    const painted = Array.from(container.querySelectorAll('*'))
      .map((node) => node.className.toString())
      .filter((names) => PAINT.test(names))
    expect(painted).toEqual([])
  })

  it('живого региона на вкладке НЕТ: опрос раз в 30 с превратил бы его в метроном (§ 0.1)', async () => {
    serve(view())
    const { container } = mountTab()
    await screen.findAllByTestId('health-row')
    expect(container.querySelector('[aria-live], [role="status"], [role="log"], [role="alert"]')).toBeNull()
    expect(
      hits(treeSources(), /aria-live|role=["'](status|log|alert|marquee|timer)["']/, 'keep'),
      'живой регион на опрашиваемой вкладке читал бы диктору одно и то же каждые тридцать секунд',
    ).toEqual([])
  })
})

describe('Экран 41 — состояния по перечню контракта (1–11 и 13; 12 — задача 3)', () => {
  it('1 — обычная вкладка: каждая строка несёт название, слово и дату, плюс числа, когда они есть', async () => {
    serve(view())
    mountTab()
    await screen.findAllByTestId('health-row')
    const telegram = rowNamed('Telegram')
    expect(line(telegram, 'state')).toBe(`Работает · последний успех ${WHEN}`)
    expect(line(telegram, 'counts')).toBe('38 записей за сутки')
    const tgingest = rowNamed('Приём сообщений · Telegram')
    // Строка прохода не повторяет строку канала: числа у прохода-опроса нет (261108-u11).
    expect(line(tgingest, 'counts')).toBeNull()
    expect(line(tgingest, 'state')).toBe(`Работает · последний успех ${WHEN}`)
    expect(screen.getAllByTestId('health-error-row')).toHaveLength(1)
  })

  it('2 — первая загрузка: скелетоны по секциям, заголовки на месте, строк нет', async () => {
    serveNothing()
    mountTab()
    expect(await screen.findAllByTestId('health-skeleton')).toHaveLength(5)
    expect(document.querySelectorAll('section h2')).toHaveLength(5)
    expect(screen.queryAllByTestId('health-row')).toHaveLength(0)
    expect(screen.queryByText(ERROR_LOAD.title)).toBeNull()
  })

  it('3 — свежий контур: «Ждёт работы» и «успеха ещё не было», у строки без следа даты нет; раздел ошибок — пустое состояние', async () => {
    const fresh = { state: 'waiting' as const, pending: 0, done_24h: 0, last_success_at: null }
    const queues = [component('agent', fresh), component('indexer', fresh)]
    const passes = [
      component('relay', fresh),
      component('sweep', { ...fresh, pending: null, done_24h: null, success_traced: false }),
    ]
    serve(view({ queues, passes, errors: [] }))
    mountTab()
    await screen.findAllByTestId('health-row')
    // Ожидание — по признаку строки с сервера, а не по её ключу (`11-27`, D-11-32).
    const served = [...queues, ...passes]
    const shown = [...rowsOf('queues'), ...rowsOf('passes')]
    expect(shown).toHaveLength(served.length)
    shown.forEach((row, index) => {
      const expected = served[index]?.success_traced
        ? `${HEALTH_STATES.waiting ?? ''} · ${HEALTH_NO_SUCCESS_YET}`
        : (HEALTH_STATES.waiting ?? '')
      expect(line(row, 'state'), served[index]?.key).toBe(expected)
    })
    expect(screen.getByText(EMPTY_HEALTH_ERRORS_TITLE)).toBeDefined()
    expect(screen.getByText(EMPTY_HEALTH_ERRORS_BODY)).toBeDefined()
  })

  it('4 — мёртвый потребитель: «Стоит», ожидающих больше нуля, за сутки ноль, и группа с повторами', async () => {
    serve(view())
    mountTab()
    await screen.findAllByTestId('health-row')
    const agent = rowNamed('Ходы агента')
    // Отказ печатает строку ЦЕЛИКОМ: по нему видно, что она осталась
    // осмысленной («{Ходы агента} · {Стоит}»), а не рассыпалась (§ Проба срывом).
    expect(line(agent, 'state'), `строка: «${agent.textContent ?? ''}»`).toBe(
      `Стоит · последний успех ${WHEN}`,
    )
    expect(line(agent, 'counts')).toBe('ожидают 12 · 0 ходов за сутки')
    expect(agent.querySelector('.sr-only')?.textContent).toBe(
      `Ходы агента. Стоит. Ожидают 12, 0 ходов за сутки. Последний успех ${WHEN}.`,
    )
    const errors = screen.getAllByTestId('health-error-row')
    expect(errors[0]?.textContent).toContain(HEALTH_REPEATS(12))
  })

  it('5 — канал молчит: «Молчит» плюс дата последнего успеха, за сутки ноль', async () => {
    serve(view())
    mountTab()
    await screen.findAllByTestId('health-row')
    const mail = rowNamed('Почта')
    expect(line(mail, 'state')).toBe(`Молчит · последний успех ${WHEN}`)
    expect(line(mail, 'counts')).toBe('0 записей за сутки')
  })

  it('6 — канал не подключён: «Не подключено» и причина ОДНИМ полем; чисел нет ВОВСЕ', async () => {
    serve(view())
    mountTab()
    await screen.findAllByTestId('health-row')
    const whatsapp = rowNamed('WhatsApp')
    const stub = CHANNEL_STUB.no_public_endpoint
    expect(line(whatsapp, 'state')).toBe(`Не подключено · ${stub?.why ?? ''}`)
    expect(line(whatsapp, 'counts')).toBeNull()
    expect(whatsapp.textContent).not.toContain(stub?.next ?? '—')
    expect(whatsapp.textContent).not.toContain(stub?.what('WhatsApp') ?? '—')
  })

  it('7 — движок не отвечает: существующее «Модель не отвечает», остальные разделы не меняются', async () => {
    serve(view())
    const first = mountTab()
    await screen.findAllByTestId('health-row')
    const others = ['queues', 'channels', 'passes', 'errors'].map((slot) => section(slot).textContent)
    first.unmount()

    serve(view({ engine: { model: 'unavailable', done_24h: null, last_success_at: null } }))
    mountTab()
    await screen.findAllByTestId('health-row')
    const [row] = rowsOf('engine')
    expect(row && line(row, 'state')).toBe(SYSTEM_MODEL_DOWN)
    expect(['queues', 'channels', 'passes', 'errors'].map((slot) => section(slot).textContent)).toEqual(
      others,
    )
  })

  it('8 — ошибок не было: пустое состояние раздела, остальные четыре раздела на месте', async () => {
    serve(view({ errors: [] }))
    mountTab()
    await screen.findAllByTestId('health-row')
    expect(within(section('errors')).getByText(EMPTY_HEALTH_ERRORS_TITLE)).toBeDefined()
    expect(within(section('errors')).getByText(EMPTY_HEALTH_ERRORS_BODY)).toBeDefined()
    for (const slot of ['queues', 'channels', 'engine', 'passes']) {
      expect(rowsOf(slot).length, slot).toBeGreaterThan(0)
    }
  })

  it('9 — ошибок больше окна: двадцать групп, «Показать ещё» последней строкой и НИ ОДНОГО числа остатка', async () => {
    const many = Array.from({ length: 25 }, (_, index) =>
      group({ code: `agent.probe_${String(index)}`, reason: `Отказ номер ${String(index + 1)}.` }),
    )
    serve(view({ errors: many }))
    mountTab()
    await screen.findAllByTestId('health-row')
    expect(screen.getAllByTestId('health-error-row')).toHaveLength(HEALTH_ERRORS_SHOWN)
    const more = within(section('errors')).getByRole('button', { name: CTA_SHOW_MORE })
    // «Показано 20 из 25» запрещено правилом Экрана 2 фазы 1: остаток не считается вслух.
    expect(section('errors').textContent).not.toMatch(/из\s*25|25\s*групп|ещё\s*\d/)
    expect(more.textContent).toBe(CTA_SHOW_MORE)

    fireEvent.click(more)
    expect(screen.getAllByTestId('health-error-row')).toHaveLength(25)
    expect(within(section('errors')).queryByRole('button', { name: CTA_SHOW_MORE })).toBeNull()
  })

  it('9′ — последняя «Показать ещё» отдаёт фокус первой впервые показанной группе, а не <body> (WR-48)', async () => {
    // «Показать ещё» — единственная остановка табуляции вкладки (§ Accessibility).
    // Нажатие, раскрывшее остаток целиком, размонтирует кнопку, и фокус клавиатуры
    // падал в `document.body`: следующий Tab начинал с верхней панели, а диктор
    // молчал о новых группах (живого региона нет намеренно).
    const many = Array.from({ length: 25 }, (_, index) =>
      group({ code: `agent.probe_${String(index)}`, reason: `Отказ номер ${String(index + 1)}.` }),
    )
    serve(view({ errors: many }))
    mountTab()
    await screen.findAllByTestId('health-row')
    const more = within(section('errors')).getByRole('button', { name: CTA_SHOW_MORE })
    more.focus()
    fireEvent.click(more)

    const rows = screen.getAllByTestId('health-error-row')
    expect(
      document.activeElement,
      `фокус после последней «Показать ещё» на ${document.activeElement?.tagName ?? 'null'}`,
    ).toBe(rows[HEALTH_ERRORS_SHOWN])
  })

  it('9″ — «Показать ещё», после которой кнопка остаётся, фокус с неё не уводит (WR-48)', async () => {
    const many = Array.from({ length: 45 }, (_, index) =>
      group({ code: `agent.probe_${String(index)}`, reason: `Отказ номер ${String(index + 1)}.` }),
    )
    serve(view({ errors: many }))
    mountTab()
    await screen.findAllByTestId('health-row')
    const more = within(section('errors')).getByRole('button', { name: CTA_SHOW_MORE })
    more.focus()
    fireEvent.click(more)

    expect(screen.getAllByTestId('health-error-row')).toHaveLength(HEALTH_ERRORS_SHOWN * 2)
    expect(document.activeElement).toBe(
      within(section('errors')).getByRole('button', { name: CTA_SHOW_MORE }),
    )
  })

  it('10 — одна ошибка, повторённая двенадцать раз, — ОДНА группа «12 повторов · впервые …»', async () => {
    serve(view({ errors: [group({ repeats: 12 })] }))
    mountTab()
    await screen.findAllByTestId('health-row')
    const groups = screen.getAllByTestId('health-error-row')
    expect(groups).toHaveLength(1)
    expect(groups[0]?.querySelector('[data-slot="health-error-trail"]')?.textContent).toBe(
      `12 повторов · впервые ${FIRST_WHEN} · agent.account_missing`,
    )
  })

  it('11 — отказ загрузки: `ERROR_LOAD` и «Повторить»; деструктивом — только текст отказа', async () => {
    serve(500, view())
    const { container } = mountTab()
    const title = await screen.findByText(ERROR_LOAD.title)
    const DESTRUCTIVE = ['text', 'destructive'].join('-')
    const painted = Array.from(container.querySelectorAll('*')).filter((node) =>
      node.className.toString().split(/\s+/).includes(DESTRUCTIVE),
    )
    expect(painted).toEqual([title])

    fireEvent.click(screen.getByRole('button', { name: CTA_RETRY }))
    expect(await screen.findAllByTestId('health-row')).not.toHaveLength(0)
    expect(asked).toHaveLength(2)
  })

  it('отказ ОЧЕРЕДНОГО опроса при уже показанных данных — не отказ вкладки: строки и их момент остаются', async () => {
    // Возраст данных и есть ответ на вопрос «на какой момент экран верен»: при
    // упавшем опросе он перестаёт двигаться, а строки не исчезают за «Не удалось».
    serve(view(), 500)
    const { client } = mountTab()
    await screen.findAllByTestId('health-row')
    await act(async () => {
      await client.refetchQueries({ queryKey: CONTOUR_HEALTH_KEY })
    })
    expect(asked).toHaveLength(2)
    expect(screen.queryByText(ERROR_LOAD.title)).toBeNull()
    expect(screen.getByText(HEALTH_AS_OF(formatDateTime(AS_OF) ?? AS_OF))).toBeDefined()
    expect(screen.getAllByTestId('health-row').length).toBeGreaterThan(0)
  })
})

describe('Экран 41 — состояние 13: опрос раз в 30 с, пока документ ВИДИМ', () => {
  let visibility: DocumentVisibilityState = 'visible'

  /** Видимость документа — то, что слушает менеджер фокуса `@tanstack/react-query`. */
  function setVisibility(next: DocumentVisibilityState) {
    visibility = next
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => visibility })
    window.dispatchEvent(new Event('visibilitychange'))
  }

  /**
   * Прогнать микрозадачи и нулевые таймеры. `waitFor` здесь не годится: блок
   * живёт на поддельных таймерах (иначе опрос пришлось бы ждать по-настоящему),
   * а оповещения клиента запросов ходят через `setTimeout(0)`.
   */
  async function flush() {
    for (let tick = 0; tick < 8; tick += 1) {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0)
      })
    }
  }

  afterEach(() => {
    vi.useRealTimers()
    Reflect.deleteProperty(document, 'visibilityState')
    visibility = 'visible'
  })

  it('видимый документ опрашивается; скрытый — нет; возврат даёт РОВНО один запрос и новый момент', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    const MOMENTS = ['2026-09-07T11:02:00Z', '2026-09-07T11:02:30Z', '2026-09-07T11:40:00Z']
    serve(...MOMENTS.map((moment) => view({ as_of: moment })))
    mountTab()
    await flush()
    expect(asked).toHaveLength(1)
    expect(screen.getByTestId('health-as-of').textContent).toBe(
      HEALTH_AS_OF(formatDateTime(MOMENTS[0]) ?? ''),
    )

    // Половина первая: видимый документ перечитывается по интервалу.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HEALTH_POLL_INTERVAL_MS)
    })
    await flush()
    expect(asked).toHaveLength(2)

    // Половина вторая: при скрытом документе число запросов НЕ растёт.
    setVisibility('hidden')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(HEALTH_POLL_INTERVAL_MS * 2.5)
    })
    await flush()
    expect(asked, 'скрытая вкладка опрашивает сервер — 120 запросов в час впустую (P11-12)').toHaveLength(2)

    // Возврат — РОВНО один запрос, и момент на экране новый.
    setVisibility('visible')
    await flush()
    expect(asked, 'возврат к вкладке дал не один запрос').toHaveLength(3)
    expect(screen.getByTestId('health-as-of').textContent).toBe(
      HEALTH_AS_OF(formatDateTime(MOMENTS[2]) ?? ''),
    )
  })

  it('403 — опрос останавливается, фокус его не будит, об отказе вкладка сообщает ОДИН раз (WR-41)', async () => {
    // До правки компонент возвращал `null`, а `useQuery` оставался смонтирован:
    // интервал 30 с и `refetchOnWindowFocus: 'always'` слали запросы с ответом
    // 403 вечно, пока человек на вкладке, — а ряд по-прежнему подсвечивал её.
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] })
    serve(403)
    const forbidden = vi.fn()
    render(
      <QueryClientProvider client={createQueryClient()}>
        <HealthSettings onForbidden={forbidden} />
      </QueryClientProvider>,
    )
    await flush()
    expect(asked).toHaveLength(1)

    await act(async () => {
      await vi.advanceTimersByTimeAsync(HEALTH_POLL_INTERVAL_MS * 3)
    })
    await flush()
    setVisibility('hidden')
    setVisibility('visible')
    await flush()

    expect(asked, 'после 403 вкладка продолжает опрашивать сервер').toHaveLength(1)
    expect(forbidden, 'об отказе в праве вкладка не сообщила ровно один раз').toHaveBeenCalledTimes(1)
    expect(document.querySelector('[data-slot="health-settings"]')).toBeNull()
  })
})

/* ====================================================================== */
/* Задача 3 — восьмая вкладка, маршрут и право.                           */
/* ====================================================================== */

/** Администратор контура: право `contour:read` у него есть (`DEFAULT_ROLES`, `11-09`). */
const ADMIN = meFixture({
  email: 'admin@example.test',
  role: 'admin',
  capabilities: ['client:read', 'user:read', HEALTH_CAPABILITY],
})

/** Менеджер: права нет, и ряд обязан молчать о вкладке целиком (P11-02, `D-18`). */
const MANAGER = meFixture({
  user_id: '55555555-5555-5555-5555-555555555555',
  display_name: 'Пётр Ильин',
  capabilities: ['client:read', 'user:read'],
})

/**
 * Ряд вкладок, видимый всем вошедшим, — восемь: семь до фазы 11 в порядке
 * появления и «Этапы задач» сразу после «Воронки» (фаза 12.2, B1, P12.2-21 —
 * первая вкладка, вставшая не последней). «Здоровье» по праву стоит за ними.
 */
const EIGHT_TABS = [
  SETTINGS_TAB_FIELDS,
  SETTINGS_TAB_TEAM,
  SETTINGS_TAB_MAIL,
  SETTINGS_TAB_AGENT,
  SETTINGS_TAB_MESSENGERS,
  SETTINGS_TAB_TELEPHONY,
  SETTINGS_TAB_PIPELINE,
  SETTINGS_TAB_TASK_STAGES,
]

/** Сеть контура для маршрутов: сессия, вкладка и экран «Команда»; прочее — 404 молча. */
function serveContour(me: typeof ADMIN, health: ContourHealthView | number = view()) {
  resetSession()
  asked = []
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input)
      asked.push(url)
      if (url.startsWith('/api/me')) return { ok: true, status: 200, json: async () => me }
      if (url.startsWith('/api/settings/health')) {
        return typeof health === 'number'
          ? { ok: false, status: health, json: async () => ({ detail: 'Недостаточно прав' }) }
          : { ok: true, status: 200, json: async () => health }
      }
      if (url.startsWith('/api/settings/team')) {
        return { ok: true, status: 200, json: async () => ({ members: [] }) }
      }
      if (url.startsWith('/api/access/grants')) return { ok: true, status: 200, json: async () => [] }
      return { ok: false, status: 404, json: async () => ({}) }
    }),
  )
}

async function open(path: string) {
  const router = createAppRouter(createMemoryHistory({ initialEntries: [path] }))
  render(<AppRouter router={router} />)
  await waitFor(() => expect(router.state.status).toBe('idle'))
  return router
}

async function tabRow(): Promise<string[]> {
  const row = await screen.findByRole('navigation', { name: SETTINGS_TABS_LABEL })
  return Array.from(row.querySelectorAll('a')).map((link) => link.textContent ?? '')
}

describe('Экран 41 — восьмая вкладка рисуется ПО ПРАВУ: ряд впервые знает, кому что полагается', () => {
  afterEach(() => {
    resetSession()
  })

  it('администратор видит ДЕВЯТЬ вкладок, и «Здоровье» стоит ПОСЛЕДНЕЙ', async () => {
    // Порядок ряда — историческая последовательность появления (докстрока
    // `SettingsLayout`) с одним объявленным исключением: «Этапы задач» встали
    // рядом с «Воронкой» (фаза 12.2, P12.2-21), и сдвинулось ровно «Здоровье»
    // — с восьмого места на девятое, по-прежнему последним.
    serveContour(ADMIN)
    await open('/settings/team')
    expect(await tabRow()).toEqual([...EIGHT_TABS, SETTINGS_TAB_HEALTH])
    const tab = screen.getByRole('link', { name: SETTINGS_TAB_HEALTH })
    expect(tab.getAttribute('href')).toBe('/settings/health')
  })

  it('у менеджера вкладок ВОСЕМЬ, и «Здоровья» среди них нет — числом И именем', async () => {
    // Число зелено и при подмене одной вкладки другой, имя — при удвоении
    // соседней. Поэтому оба: ни отключённой вкладки, ни подсказки (P11-02).
    serveContour(MANAGER)
    await open('/settings/team')
    const titles = await tabRow()
    expect(titles, 'у человека без права contour:read в ряду есть лишняя вкладка').toHaveLength(8)
    expect(titles).not.toContain(SETTINGS_TAB_HEALTH)
    expect(titles).toEqual(EIGHT_TABS)
    expect(screen.queryByRole('link', { name: SETTINGS_TAB_HEALTH })).toBeNull()
  })

  it('прямой заход менеджера на /settings/health — редирект на /settings/team, а не экран «сюда нельзя»', async () => {
    // Экран отказа сообщил бы о существовании поверхности, которую `D-18`
    // прячет; редирект — тот же механизм, что у голого /settings.
    serveContour(MANAGER)
    const router = await open('/settings/health')
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/team'))
    expect(screen.queryByText(NOT_FOUND_TITLE)).toBeNull()
    expect(screen.queryByText(HEALTH_SUBTITLE)).toBeNull()
    expect(
      asked.filter((url) => url.startsWith('/api/settings/health')),
      'человек без права платит запросом к вкладке, которой ему не полагается',
    ).toEqual([])
  })

  it('прямой заход администратора открывает вкладку, и она помечена текущей', async () => {
    serveContour(ADMIN)
    const router = await open('/settings/health')
    expect(router.state.location.pathname).toBe('/settings/health')
    expect(await screen.findByText(HEALTH_SUBTITLE)).toBeDefined()
    expect(await screen.findAllByTestId('health-row')).not.toHaveLength(0)
    const tab = screen.getByRole('link', { name: SETTINGS_TAB_HEALTH })
    expect(tab.getAttribute('aria-current')).toBe('page')
  })

  it('12 — сервер ответил 403 (права сессии устарели): вкладка молчит целиком, «Не удалось» нет', async () => {
    // Дословно `AgentMetrics.tsx:130`: 403 — не отказ, а состояние.
    serveContour(ADMIN, 403)
    await open('/settings/health')
    await waitFor(() =>
      expect(asked.filter((url) => url.startsWith('/api/settings/health'))).toHaveLength(1),
    )
    await waitFor(() => expect(document.querySelector('[data-slot="health-settings"]')).toBeNull())
    expect(screen.queryByText(ERROR_LOAD.title)).toBeNull()
    expect(screen.queryByText(HEALTH_SUBTITLE)).toBeNull()
  })

  it('12′ — 403 на открытой вкладке: права перечитаны, вкладка уводит на /settings/team (WR-41)', async () => {
    // Тот же исход, что у прямого захода без права: подсвеченной вкладки без
    // содержимого и без объяснения больше нет. Сервер теперь отдаёт сессию без
    // `contour:read` — так выглядит снятое право, — и ряд её больше не рисует.
    serveContour(ADMIN, 403)
    const router = await open('/settings/health')
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/team'))
    await waitFor(() =>
      expect(asked.filter((url) => url.startsWith('/api/me')).length).toBeGreaterThan(1),
    )
    expect(asked.filter((url) => url.startsWith('/api/settings/health'))).toHaveLength(1)
  })
})

/* ====================================================================== */
/* CR-40 (ревью фазы 11): кэш вкладки умирает вместе с сессией.           */
/* ====================================================================== */

describe('Экран 41 — данные контура не переживают выход: вход в ДРУГОЙ контур их не показывает', () => {
  afterEach(() => {
    resetSession()
  })

  it('выход из X и вход в Y в ту же минуту — ни одного кадра с причиной ошибки контура X', async () => {
    // Сценарий ревью CR-40: ответ X получен, «Выйти», вход человеком контура Y
    // (тот же браузер, тот же клиент запросов), «Настройки → Здоровье». Ответ Y
    // нарочно НЕ приходит: кадр после монтирования показывает ровно то, что
    // лежало в кэше. Возраст данных X — секунды, меньше `staleTime` 30 с, и
    // до правки вкладка рисовала их под сессией Y, не спрашивая сервер.
    const REASON_OF_X = 'Причина ошибки, известная только контуру X.'
    const ADMIN_OF_Y = { ...ADMIN, user_id: '77777777-7777-7777-7777-777777777777' }
    let me: typeof ADMIN | null = ADMIN
    let contour: 'X' | 'Y' = 'X'
    resetSession()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/auth/logout')) {
          me = null
          return { ok: true, status: 204, json: async () => ({}) }
        }
        if (url.startsWith('/api/auth/login')) {
          me = ADMIN_OF_Y
          contour = 'Y'
          return { ok: true, status: 204, json: async () => ({}) }
        }
        if (url.startsWith('/api/me')) {
          return me === null
            ? { ok: false, status: 401, json: async () => ({ detail: 'Нужно войти' }) }
            : { ok: true, status: 200, json: async () => me }
        }
        if (url.startsWith('/api/settings/health')) {
          if (contour === 'Y') return new Promise<never>(() => {})
          return {
            ok: true,
            status: 200,
            json: async () => view({ errors: [group({ reason: REASON_OF_X })] }),
          }
        }
        if (url.startsWith('/api/settings/team')) {
          return { ok: true, status: 200, json: async () => ({ members: [] }) }
        }
        if (url.startsWith('/api/access/grants')) return { ok: true, status: 200, json: async () => [] }
        return { ok: false, status: 404, json: async () => ({}) }
      }),
    )

    const router = await open('/settings/health')
    expect(await screen.findByText(REASON_OF_X)).toBeDefined()

    fireEvent.click(screen.getByRole('button', { name: CTA_SIGN_OUT }))
    await waitFor(() => expect(router.state.location.pathname).toBe('/login'))
    await act(async () => {
      await signIn('admin-y@example.test', 'пароль-человека-контура-Y')
    })
    await act(async () => {
      await router.navigate({ to: '/settings/health' })
    })
    await waitFor(() => expect(router.state.location.pathname).toBe('/settings/health'))

    expect(
      screen.queryByText(REASON_OF_X),
      'под сессией контура Y вкладка показала данные контура X из кэша',
    ).toBeNull()
    expect(screen.getByTestId('health-as-of-skeleton')).toBeDefined()
  })
})

/* ====================================================================== */
/* WR-40 (ревью фазы 11): вход в другой контур во ВТОРОЙ вкладке браузера.  */
/* ====================================================================== */

describe('Экран 41 — вход в другой контур в соседней вкладке переводит и эту: ни чужих чисел, ни чужого имени', () => {
  afterEach(() => {
    resetSession()
  })

  it('соседняя вкладка сообщила о смене сессии — эта перечитывает «кто я» и не держит данных прежнего контура', async () => {
    // Происхождение одно, cookie сессии одна на браузер: вход во второй
    // вкладке перезаписывает её, а стора первой вкладки `me` не перечитывала
    // никогда. До правки опрос первой вкладки приносил числа Y под подписью X,
    // а каждая команда из неё исполнялась в Y. «Вторая вкладка» здесь — свой
    // `BroadcastChannel` с именем канала сессии: тот же протокол, другой участник.
    const REASON_OF_X = 'Причина ошибки контура X из первой вкладки.'
    const REASON_OF_Y = 'Причина ошибки контура Y из второй вкладки.'
    const ADMIN_OF_Y = { ...ADMIN, user_id: '88888888-8888-8888-8888-888888888888' }
    let me: typeof ADMIN = ADMIN
    let reason = REASON_OF_X
    resetSession()
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input)
        if (url.startsWith('/api/me')) return { ok: true, status: 200, json: async () => me }
        if (url.startsWith('/api/settings/health')) {
          const current = reason
          return { ok: true, status: 200, json: async () => view({ errors: [group({ reason: current })] }) }
        }
        if (url.startsWith('/api/access/grants')) return { ok: true, status: 200, json: async () => [] }
        return { ok: false, status: 404, json: async () => ({}) }
      }),
    )

    await open('/settings/health')
    expect(await screen.findByText(REASON_OF_X)).toBeDefined()

    me = ADMIN_OF_Y
    reason = REASON_OF_Y
    const otherTab = new BroadcastChannel('corecrm-session')
    try {
      otherTab.postMessage('changed')
      await waitFor(() =>
        expect(useSession.getState().me?.user_id, 'вкладка не перечитала сессию').toBe(
          ADMIN_OF_Y.user_id,
        ),
      )
      await waitFor(() =>
        expect(
          screen.queryByText(REASON_OF_X),
          'после смены сессии в соседней вкладке на экране остались данные контура X',
        ).toBeNull(),
      )
      expect(await screen.findByText(REASON_OF_Y)).toBeDefined()
    } finally {
      otherTab.close()
    }
  })
})
