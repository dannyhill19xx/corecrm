/**
 * Корень приложения.
 *
 * Файл заведён планом 01-01 и проверял страницу с версией схемы. С волны 3
 * `App` монтирует роутер, а версия схемы живёт на маршруте `/system` — её
 * проверяет `routes.test.tsx`. Тест переписан вслед за компонентом, а не удалён:
 * утверждение «корень приложения действительно поднимается» никуда не делось,
 * изменилось только то, что именно он поднимает.
 */

import { render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { App } from '@/app/App'
import { resetSession } from '@/features/auth/session'
import { LOGIN_TITLE } from '@/lib/copy'

beforeEach(() => {
  resetSession()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('App', () => {
  it('монтирует роутер и приводит гостя на экран входа', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue({
        ok: false,
        status: 401,
        json: async () => ({ detail: 'Нужно войти' }),
      }),
    )

    render(<App />)

    await waitFor(() => expect(screen.getByText(LOGIN_TITLE)).toBeDefined())
  })
})
