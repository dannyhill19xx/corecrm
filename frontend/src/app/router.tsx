/**
 * Экземпляр роутера и провайдеры приложения.
 *
 * **Почему `retry: false` у запросов.** § Copywriting Contract требует, чтобы
 * состояние ошибки загрузки несло кнопку «Повторить». Молчаливый ретрай внутри
 * библиотеки и видимая кнопка — это две разные модели поведения, и вторая
 * выбрана осознанно: в on-prem-контуре с одним хостом сетевая ошибка означает,
 * что контур не отвечает, а не что пакет потерялся. Три невидимые попытки в
 * такой ситуации только откладывают сообщение об этом.
 *
 * **Кеш запросов умирает вместе с сессией (CR-40 ревью фазы 11).** Ключи
 * запросов к тенанту не несут (`['settings','health']` и прочие), а клиент
 * запросов один на вкладку браузера. Без сброса человек, вышедший из контура X
 * и вошедший в контур Y в ту же минуту, видел данные X под подписью «Контур Y»:
 * возраст их меньше `staleTime`, и `useQuery` не спрашивал сервер. Сброс
 * подписан на стору сессии в ОДНОМ месте — {@link AppRouter} — и поэтому
 * покрывает все пути смены учётки: «Выйти», вход, 401 из `apiFetch` и сессию,
 * перечитанную по сообщению соседней вкладки (WR-40, `SESSION_CHANNEL`).
 *
 * Сброс — `resetQueries`, а не `clear`: данные уходят у ВСЕХ запросов, а
 * смонтированные сразу перечитываются с новой cookie. `clear` снимал бы запросы
 * из-под смонтированных экранов, и экран, оставшийся на месте (соседняя вкладка
 * сменила контур), держал бы числа прежнего контура до следующего опроса. Сброс
 * отменяет и запросы в полёте: ответ, ушедший с прежней cookie, в кеш не ляжет.
 *
 * **Почему фабрика, а не один экземпляр.** Тесты маршрутов поднимают роутер с
 * `createMemoryHistory`, поэтому и роутер, и клиент запросов обязаны создаваться
 * по требованию: общий экземпляр протаскивал бы кеш и историю между тестами.
 */

import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createRouter, RouterProvider, type RouterHistory } from '@tanstack/react-router'
import { useEffect, useState } from 'react'

import { Toaster } from '@/components/ui/sonner'
import { TooltipProvider } from '@/components/ui/tooltip'
import { routeTree } from '@/app/routes'
import { onSessionChangedElsewhere, refreshSession, useSession } from '@/features/auth/session'

export function createAppRouter(history?: RouterHistory) {
  return createRouter({
    routeTree,
    history,
    defaultPreload: false,
  })
}

export function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        refetchOnWindowFocus: false,
        staleTime: 30_000,
      },
    },
  })
}

declare module '@tanstack/react-router' {
  interface Register {
    router: ReturnType<typeof createAppRouter>
  }
}

export interface AppRouterProps {
  readonly router?: ReturnType<typeof createAppRouter>
  readonly queryClient?: QueryClient
}

export function AppRouter({ router, queryClient }: AppRouterProps) {
  // Ленивая инициализация, а не выражение в теле: `createAppRouter()` прямо в
  // рендере создавал бы новый роутер на каждый повторный рендер, а вместе с ним
  // терялись бы история переходов и кеш запросов.
  const [fallbackRouter] = useState(createAppRouter)
  const [fallbackClient] = useState(createQueryClient)
  const instance = router ?? fallbackRouter
  const client = queryClient ?? fallbackClient

  // Довод — абзац о кеше в докстроке модуля.
  useEffect(
    () =>
      useSession.subscribe((next, previous) => {
        if (next.me?.user_id !== previous.me?.user_id) void client.resetQueries()
      }),
    [client],
  )

  // Соседняя вкладка вошла или вышла — cookie уже другая (WR-40).
  useEffect(
    () =>
      onSessionChangedElsewhere(() => {
        void refreshSession()
      }),
    [],
  )

  return (
    <QueryClientProvider client={client}>
      <TooltipProvider>
        <RouterProvider router={instance} />
        <Toaster />
      </TooltipProvider>
    </QueryClientProvider>
  )
}
