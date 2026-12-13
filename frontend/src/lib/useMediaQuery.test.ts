/**
 * Три свойства `useMediaQuery`, и все три несущие.
 *
 * От этого хука зависит вся карточка клиента, поэтому проверяется не
 * «работает», а три ОТДЕЛЬНЫХ утверждения: он не падает без `matchMedia`, он
 * отдаёт то, что сказал `matchMedia`, и он реагирует на смену раскладки.
 * Третье — единственное, ради чего он вообще существует: пересечение
 * брейкпойнта `xl` в правке обязано снять регистрацию скрытой копии полки
 * (`01-REVIEW § CR-02`).
 *
 * **Измеренная поправка к плану:** jsdom этого проекта `window.matchMedia`
 * **реализует** (возвращает `matches: false`), поэтому «в jsdom его нет вовсе»
 * неверно, и удалением свойства с `window` его не убрать — оно живёт на
 * прототипе. Отсутствие среды поэтому воспроизводится явной подменой на
 * `undefined`, а непустота проверки — утверждением, что подмена случилась.
 */

import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useMediaQuery } from '@/lib/useMediaQuery'

const QUERY = '(min-width: 1280px)'

/** Подменить `window.matchMedia` управляемой заглушкой. Возвращает «переключатель». */
function install(matches: boolean) {
  const listeners = new Set<() => void>()
  let current = matches

  const media = {
    get matches() {
      return current
    },
    media: QUERY,
    addEventListener: (_: string, listener: () => void) => {
      listeners.add(listener)
    },
    removeEventListener: (_: string, listener: () => void) => {
      listeners.delete(listener)
    },
  }

  Object.defineProperty(window, 'matchMedia', {
    configurable: true,
    writable: true,
    value: vi.fn(() => media),
  })

  return (next: boolean) => {
    current = next
    for (const listener of listeners) listener()
  }
}

afterEach(() => {
  // Собственное свойство окна убирается целиком: оставленная заглушка сделала
  // бы соседний узел зелёным по чужой причине. Реализация jsdom живёт на
  // прототипе и восстанавливается сама.
  Reflect.deleteProperty(window, 'matchMedia')
})

describe('useMediaQuery', () => {
  it('без matchMedia отвечает false и не падает', () => {
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: undefined,
    })
    // Непустота: без этой строки узел был бы зелёным и на работающем
    // `matchMedia`, который jsdom как раз предоставляет (`matches: false`).
    expect(typeof window.matchMedia).not.toBe('function')

    const { result } = renderHook(() => useMediaQuery(QUERY))

    expect(result.current).toBe(false)
  })

  it('отдаёт то, что сказал matchMedia', () => {
    install(true)

    const { result } = renderHook(() => useMediaQuery(QUERY))

    expect(result.current).toBe(true)
  })

  it('событие change меняет значение — ради этого хук и существует', () => {
    const cross = install(true)
    const { result } = renderHook(() => useMediaQuery(QUERY))
    expect(result.current).toBe(true)

    act(() => cross(false))

    expect(result.current).toBe(false)
  })
})
