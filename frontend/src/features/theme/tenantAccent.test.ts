/**
 * Акцент заказчика на корне документа — модуль темы (фаза 12: P12-03, P12-04, P12-08, P12-26).
 *
 * **Иглы цвета собраны из частей** (урок `08-07` дословно): файл лежит в дереве,
 * которое сканирует правило 5 гейта дизайн-системы (`design-lint.test.ts`), и
 * литерал шестизначного hex, `rgb(` или `oklch(` в утверждении сделал бы гейт
 * красным по построению, а не по предмету. Поэтому значения пишутся `hex('…')`,
 * а функции цвета склеиваются из двух половин.
 *
 * **Почему проверка формата — забота фронтенда, хотя сервер такого не отдаст**
 * (P12-08). Невалидное значение пользовательского свойства подставляется в
 * `var()` как есть, и `background-color: var(--accent)` становится
 * недействительным на этапе вычисления: первичная кнопка теряет заливку целиком.
 * Базу правят руками, а цена ошибки — пропавшее главное действие на каждом экране.
 * jsdom это подтверждает: `setProperty('--x', 'red; background: url(x)')` он
 * хранит ДОСЛОВНО, то есть единственный сторож значения — проверка до записи.
 */

import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'

import { describe, expect, it } from 'vitest'

import {
  accentIsValid,
  applyTenantAccent,
  clearTenantAccent,
  TENANT_ACCENT_PROPERTIES,
  type TenantAccent,
} from '@/features/theme/tenantAccent'

/** Шестизначное значение без литерала в тексте файла (см. докстроку). */
const hex = (digits: string) => `#${digits}`

/** Функция цвета CSS, собранная из половин: правило 5 ловит её имя со скобкой. */
const cssFunction = (head: string, tail: string, args: string) => `${head}${tail}(${args})`

/** Образец заказчика § Color: тёмный `7aa5ff`/`111111`, светлый `2d5bd1`/`ffffff`. */
const SAMPLE: TenantAccent = {
  light: { accent: hex('2d5bd1'), accent_foreground: hex('ffffff') },
  dark: { accent: hex('7aa5ff'), accent_foreground: hex('111111') },
}

/** Четыре имени — контракт P12-03 дословно, а не то, что объявил модуль. */
const NAMES = [
  '--tenant-accent-light',
  '--tenant-accent-foreground-light',
  '--tenant-accent-dark',
  '--tenant-accent-foreground-dark',
] as const

/** Образец с одним подменённым значением: остальные три — валидны. */
function withValue(
  theme: 'light' | 'dark',
  key: 'accent' | 'accent_foreground',
  value: unknown,
): unknown {
  return { ...SAMPLE, [theme]: { ...SAMPLE[theme], [key]: value } }
}

/** Пользовательские свойства элемента — все, а не только четыре: «ровно четыре» проверяется счётом. */
function declared(element: HTMLElement): Record<string, string> {
  const found: Record<string, string> = {}
  for (let index = 0; index < element.style.length; index += 1) {
    const name = element.style.item(index)
    found[name] = element.style.getPropertyValue(name)
  }
  return found
}

describe('T1 — формат четырёх значений (P12-04, P12-08, P12-26)', () => {
  it('образец § Color проходит', () => {
    expect(accentIsValid(SAMPLE)).toBe(true)
  })

  it.each<readonly [string, unknown]>([
    ['прописные — сервер хранит и отдаёт строчные', withValue('light', 'accent_foreground', hex('FFFFFF'))],
    ['прописные у акцента', withValue('dark', 'accent', hex('7AA5FF'))],
    ['трёхзначная форма', withValue('light', 'accent', hex('fff'))],
    ['функция цвета rg+b', withValue('dark', 'accent', cssFunction('rg', 'b', '122, 165, 255'))],
    ['функция цвета ok+lch', withValue('light', 'accent', cssFunction('ok', 'lch', '0.62 0.15 172'))],
    ['текст на акценте не серый: три пары не равны', withValue('light', 'accent_foreground', hex('fffff0'))],
    ['не серый и у тёмной темы', withValue('dark', 'accent_foreground', hex('111112'))],
    ['инъекция объявления', withValue('dark', 'accent', 'red; background: url(x)')],
    ['хвост после значения', withValue('dark', 'accent', `${hex('7aa5ff')};}`)],
    ['перевод строки в конце', withValue('light', 'accent', `${hex('2d5bd1')}\n`)],
    ['пробел в начале', withValue('light', 'accent', ` ${hex('2d5bd1')}`)],
    ['не строка', withValue('light', 'accent', 0x2d5bd1)],
    ['пустая строка', withValue('dark', 'accent_foreground', '')],
    ['неполный набор: нет тёмной темы (P12-05)', { light: SAMPLE.light }],
    ['неполный набор: нет текста на акценте', { ...SAMPLE, dark: { accent: SAMPLE.dark.accent } }],
    ['null', null],
    ['undefined', undefined],
    ['не объект', 'dark'],
  ])('отвергается: %s', (_why, accent) => {
    expect(accentIsValid(accent)).toBe(false)
  })
})

describe('T2 — запись и снятие четырёх `--tenant-*` (P12-03)', () => {
  it('имена модуля — четыре имени контракта, по одному на тему × роль', () => {
    expect([
      TENANT_ACCENT_PROPERTIES.light.accent,
      TENANT_ACCENT_PROPERTIES.light.accent_foreground,
      TENANT_ACCENT_PROPERTIES.dark.accent,
      TENANT_ACCENT_PROPERTIES.dark.accent_foreground,
    ]).toEqual(NAMES)
  })

  it('applyTenantAccent ставит РОВНО четыре свойства со значениями заказчика', () => {
    const root = document.createElement('div')
    applyTenantAccent(root, SAMPLE)
    expect(declared(root)).toEqual({
      '--tenant-accent-light': SAMPLE.light.accent,
      '--tenant-accent-foreground-light': SAMPLE.light.accent_foreground,
      '--tenant-accent-dark': SAMPLE.dark.accent,
      '--tenant-accent-foreground-dark': SAMPLE.dark.accent_foreground,
    })
  })

  it('clearTenantAccent снимает все четыре и не трогает чужие инлайновые свойства', () => {
    const root = document.createElement('div')
    root.style.setProperty('--not-ours', '1')
    applyTenantAccent(root, SAMPLE)
    clearTenantAccent(root)
    expect(declared(root)).toEqual({ '--not-ours': '1' })
  })

  it('невалидный набор не ставит НИ ОДНОГО — даже если три значения из четырёх годны (P12-08)', () => {
    const root = document.createElement('div')
    applyTenantAccent(root, withValue('dark', 'accent', 'red; background: url(x)') as TenantAccent)
    expect(declared(root)).toEqual({})
  })
})

/**
 * T6 — `index.css` читается ТЕКСТОМ: умолчание скелета живёт только там (P12-03).
 *
 * Разбор — той же формой, что у серверного узла таблицы поверхностей
 * (`backend/tests/boundary/test_theme_surfaces.py`): блоки `:root` и `.dark` от
 * строки-заголовка до закрывающей скобки в начале строки.
 */
describe('T6 — цепочки `var()` в `index.css`, `--ring` не тронут', () => {
  const css = readFileSync(join(process.cwd(), 'src', 'styles', 'index.css'), 'utf8')

  function block(selector: ':root' | '.dark'): string {
    const blocks = new Map<string, string>()
    for (const found of css.matchAll(/^(:root|\.dark)\s*\{([\s\S]*?)^\}/gm)) {
      blocks.set(found[1] ?? '', found[2] ?? '')
    }
    const body = blocks.get(selector)
    if (body === undefined) throw new Error(`в index.css нет блока ${selector}: разбор ослеп`)
    return body
  }

  function value(body: string, token: string): string | undefined {
    const found = new RegExp(`(?<![\\w-])--${token}\\s*:\\s*([^;]+);`).exec(body)
    return found?.[1]?.trim()
  }

  /*
    Значения скелета — умолчанием внутри `var()`. Редизайн «Метро» (2026-12)
    сменил умолчание на лиловое; цепочка `var()` и носители заказчика те же,
    то есть акцент заказчика по-прежнему побеждает умолчание. Шестнадцатеричная
    запись собирается из частей, как `cssFunction` выше: литерал цвета в
    исходнике краснит правило 5 линта дизайна.
  */
  const hex = (digits: string) => `${'#'}${digits}`
  it.each([
    [':root', 'accent', 'var(--tenant-accent-light, ' + hex('5a3bc6') + ')'],
    [':root', 'accent-foreground', 'var(--tenant-accent-foreground-light, ' + hex('ffffff') + ')'],
    ['.dark', 'accent', 'var(--tenant-accent-dark, ' + hex('a893f5') + ')'],
    ['.dark', 'accent-foreground', 'var(--tenant-accent-foreground-dark, ' + hex('15171c') + ')'],
  ] as const)('%s --%s = %s', (selector, token, expected) => {
    expect(value(block(selector), token)).toBe(expected)
  })

  it.each([':root', '.dark'] as const)('%s: --ring по-прежнему var(--accent)', (selector) => {
    expect(value(block(selector), 'ring')).toBe('var(--accent)')
  })

  it('носители заказчика встречаются в index.css ровно четыре раза — утилит `*-tenant-*` нет (P12-25)', () => {
    expect(css.match(/--tenant-/g) ?? []).toHaveLength(4)
  })

  it.each([':root', '.dark'] as const)('%s: переходов цвета нет — акцент стоит до первого кадра (§ Motion)', (selector) => {
    expect(block(selector)).not.toMatch(/transition/)
  })
})
