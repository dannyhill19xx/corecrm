/**
 * Слот логотипа контура — четыре состояния, один ящик (фаза 12: P12-10…P12-13, P12-30).
 *
 * **Ящик не прыгает.** Ширина задаётся ЧИСЛОМ из `me.logo`, а не выводится
 * браузером из картинки, поэтому в `pending`, `image` и `failed` она одна и та
 * же — и имя контура справа от слота не сдвигается ни при загрузке, ни при
 * отказе. jsdom раскладки не делает, поэтому узлы читают ширину из инлайнового
 * стиля и высоту из класса токена, а не из геометрии; живой замер четырёх
 * состояний — приёмка в браузере (§ Density Acceptance, пункт 2, план `12-20`).
 *
 * **Картинок jsdom не грузит**: событий `load`/`error` сам не шлёт. Узлы шлют их
 * руками — это и есть два исхода, на которые слот обязан ответить.
 *
 * **Экран входа — экран скелета** (B2): ни логотипа, ни акцента, ни имени. Слот
 * никогда не читает сессию, поэтому даже сессия С логотипом (вход в другой
 * вкладке) не делает экран входа брендом контура.
 */

import { fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { TenantLogo } from '@/components/TenantLogo'
import { LoginScreen } from '@/features/auth/LoginScreen'
import { resetSession, useSession } from '@/features/auth/session'
import { TENANT_LOGO_PATH } from '@/lib/api'
import { APP_NAME } from '@/lib/copy'
import { meFixture } from '@/test/meFixture'

/** Адрес байтов — 64 шестнадцатеричных знака, как у настоящего sha256. */
const SHA = '0123456789abcdef'.repeat(4)
const OTHER_SHA = 'fedcba9876543210'.repeat(4)

/** Логотип образца Stitch: 112 × 24, пропорция 4,67:1. */
const LOGO = { sha256: SHA, width: 112, height: 24 }

function slot(): HTMLElement {
  const found = document.querySelector<HTMLElement>('[data-slot="tenant-logo"]')
  if (found === null) throw new Error('слота бренда нет')
  return found
}

function image(): HTMLImageElement {
  const found = slot().querySelector('img')
  if (found === null) throw new Error('картинки в слоте нет')
  return found
}

/** Исходник БЕЗ комментариев: доводы законно называют то, что запрещено. */
function code(...path: string[]): string {
  return readFileSync(join(process.cwd(), 'src', ...path), 'utf8')
    .replace(/\/\*[\s\S]*?\*\//g, ' ')
    .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
}

beforeEach(() => {
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('адрес ручки — одна константа в `lib/api.ts` (P12-15)', () => {
  it('TENANT_LOGO_PATH — путь контракта `GET /api/tenant/logo`', () => {
    expect(TENANT_LOGO_PATH).toBe('/api/tenant/logo')
  })
})

describe('L1 — логотипа нет: вордмарк скелета', () => {
  it.each([
    ['logo={null}', <TenantLogo key="null" logo={null} />],
    ['без пропа (так зовёт экран входа)', <TenantLogo key="absent" />],
  ])('%s → `wordmark`, текст APP_NAME, картинки нет', (_how, element) => {
    render(element)
    expect(slot().getAttribute('data-logo-state')).toBe('wordmark')
    expect(slot().textContent).toBe(APP_NAME)
    expect(slot().querySelector('img')).toBeNull()
  })
})

describe('L2…L4 — логотип есть: ящик шириной числом, картинка `alt=""`', () => {
  it('L2 — до загрузки `pending`: пустой ящик 24 × 112, картинка своего адреса, вордмарка нет', () => {
    render(<TenantLogo logo={LOGO} />)

    expect(slot().getAttribute('data-logo-state')).toBe('pending')
    expect(slot().style.width).toBe('112px')
    expect(slot().classList.contains('h-lg'), 'высота — токен lg, строка вордмарка').toBe(true)
    expect(slot().classList.contains('max-w-[160px]'), 'предел ширины P12-10').toBe(true)
    // Токен lg — 24px: высота ящика равна строке вордмарка, вертикаль ряда не меняется.
    const css = readFileSync(join(process.cwd(), 'src', 'styles', 'index.css'), 'utf8')
    expect(css).toMatch(/--spacing-lg:\s*24px/)

    const img = image()
    expect(img.getAttribute('alt'), 'логотип декоративен: имя контура стоит рядом (P12-11)').toBe('')
    expect(img.getAttribute('src')).toBe(`${TENANT_LOGO_PATH}?v=${SHA}`)
    expect(img.classList.contains('object-contain')).toBe(true)
    expect(img.classList.contains('object-left')).toBe(true)
    expect(img.classList.contains('invisible')).toBe(false)

    expect(slot().textContent, 'вордмарк до картинки — вспышка чужого бренда').toBe('')
  })

  it('L3 — `load` → `image`: ширина та же, картинка видна', () => {
    render(<TenantLogo logo={LOGO} />)
    fireEvent.load(image())

    expect(slot().getAttribute('data-logo-state')).toBe('image')
    expect(slot().style.width).toBe('112px')
    expect(image().classList.contains('invisible')).toBe(false)
  })

  it('L3 — `error` → `failed`: ПУСТОЙ ящик той же ширины — картинка `invisible`, вордмарка нет, повтора нет', () => {
    render(<TenantLogo logo={LOGO} />)
    fireEvent.error(image())

    expect(slot().getAttribute('data-logo-state')).toBe('failed')
    expect(slot().style.width).toBe('112px')
    expect(image().classList.contains('invisible'), 'иконки битой картинки нет').toBe(true)
    expect(slot().textContent, 'вордмарк при отказе не возвращается (P12-12)').toBe('')
    expect(slot().querySelectorAll('img'), 'второй попытки нет').toHaveLength(1)
    expect(image().getAttribute('src')).toBe(`${TENANT_LOGO_PATH}?v=${SHA}`)
  })

  it.each([
    [240, 24, 160, 'пропорция 10:1 — упор в предел, картинка вписывается ниже'],
    [160, 24, 160, 'ровно 6,67:1 — полная высота'],
    [24, 24, 24, 'квадрат'],
    [112, 24, 112, 'образец Stitch'],
    [333, 100, 80, 'округление: 24 × 333 / 100 = 79,92'],
  ])('L4 — %i × %i → ящик %ipx (%s)', (width, height, box) => {
    render(<TenantLogo logo={{ sha256: SHA, width, height }} />)
    expect(slot().style.width).toBe(`${box}px`)
  })

  it('L4 — новый логотип (другой sha256) начинает с `pending` и своего адреса', () => {
    const { rerender } = render(<TenantLogo logo={LOGO} />)
    fireEvent.error(image())
    expect(slot().getAttribute('data-logo-state')).toBe('failed')

    rerender(<TenantLogo logo={{ ...LOGO, sha256: OTHER_SHA }} />)
    expect(slot().getAttribute('data-logo-state')).toBe('pending')
    expect(image().getAttribute('src')).toBe(`${TENANT_LOGO_PATH}?v=${OTHER_SHA}`)
    expect(image().classList.contains('invisible')).toBe(false)
  })
})

describe('L5 — экран входа: вордмарк скелета, логотипа нет ни в одном состоянии (B2)', () => {
  it('по исходнику: экран входа зовёт `<TenantLogo />` без `logo`, и только так', () => {
    const login = code('features', 'auth', 'LoginScreen.tsx')
    expect(login.match(/<TenantLogo\b[^>]*>/g)).toEqual(['<TenantLogo />'])
  })

  it('по исходнику: слот не читает сессию — его рисует и экран входа', () => {
    const logo = code('components', 'TenantLogo.tsx')
    expect(logo).not.toMatch(/features\/auth\/session|useSession/)
  })

  it('по исходнику: таймера в слоте нет — зависший `pending` принят письменно (P12-30)', () => {
    const logo = code('components', 'TenantLogo.tsx')
    expect(logo).not.toMatch(/setTimeout|setInterval|requestAnimationFrame/)
  })

  it('по рендеру: даже при сессии С логотипом экран входа — `wordmark`, запроса к ручке нет', () => {
    const fetchMock = vi.fn(async (_input: RequestInfo | URL) => ({
      ok: false,
      status: 401,
      json: async () => ({}),
    }))
    vi.stubGlobal('fetch', fetchMock)
    // Сессия с логотипом — вход в другой вкладке: слот её не читает, экран входа
    // остаётся экраном скелета.
    useSession.setState({ status: 'authenticated', me: meFixture({ logo: LOGO }) })

    render(<LoginScreen />)

    expect(screen.getByText(APP_NAME)).toBeDefined()
    expect(slot().getAttribute('data-logo-state')).toBe('wordmark')
    expect(document.querySelector('img')).toBeNull()
    const asked = fetchMock.mock.calls.map(([input]) => String(input))
    expect(asked.filter((url) => url.startsWith('/api/tenant/logo'))).toEqual([])
  })
})
