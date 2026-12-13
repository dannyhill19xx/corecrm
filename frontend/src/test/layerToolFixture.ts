import { resetSession, useSession } from '@/features/auth/session'
import type { Me } from '@/features/auth/session'
import { meFixture } from '@/test/meFixture'

/**
 * Образец инструмента слоя заказчика — тестовый прибор подписей (план `12-17`,
 * UI-SPEC фазы 12 P12-19, `D-12-17`).
 *
 * Имя и обе подписи — те, что объявляет образец слоя бэкенда
 * (`backend/tests/fixtures/sample_layer/tools.py`: `Meta.action_label`,
 * `Meta.feed_label`), то есть ровно то, что сервер отдаёт в `GET /api/me`
 * ключом `tool_labels` (план `12-14`). Это ВХОД узлов, а не их ожидание: узел
 * сверяет экран с тем, что прислал сервер, и потому литерал подписи живёт здесь
 * один раз, а не в каждом из семи файлов узлов.
 *
 * В `copy.ts` этих слов нет и быть не может: имя команды заказчика в скелете —
 * падающий тест (`CLAUDE.md`, Boundary), и подпись приезжает ДАННЫМИ.
 */
export const LAYER_TOOL = 'sample.check_limit'

/** Подпись действия: глагол, как в `AGENT_ACTIONS`. Ею же подписана первая кнопка ряда (`D-12-17`). */
export const LAYER_TOOL_ACTION = 'Проверить лимит клиента'

/** Подпись строки ленты: существительное со строчной, как в `FEED_TOOLS`. */
export const LAYER_TOOL_FEED = 'проверка лимита'

/** Каталог `me.tool_labels` установки с одним инструментом слоя. */
export const LAYER_TOOL_LABELS: Me['tool_labels'] = {
  [LAYER_TOOL]: { action: LAYER_TOOL_ACTION, feed: LAYER_TOOL_FEED },
}

/**
 * Сессия человека в установке со слоем. Узел, позвавший это, обязан вернуть
 * сессию в исходное (`resetSession`) — стора сессии одна на файл узлов.
 */
export function signInWithLayerTool(overrides: Partial<Me> = {}): void {
  useSession.setState({
    status: 'authenticated',
    me: meFixture({ tool_labels: LAYER_TOOL_LABELS, ...overrides }),
  })
}

export { resetSession }

/**
 * Всё, что человек может услышать или прочитать в поддереве: текст плюс
 * доступные имена и подсказки. В jsdom нет `innerText`, поэтому берётся
 * `textContent` (он шире: несёт и `sr-only`) и атрибуты, из которых
 * скринридер собирает имя.
 */
export function spokenText(root: ParentNode): string {
  const parts: string[] = [root.textContent ?? '']
  const named = [...root.querySelectorAll('[aria-label], [title], [aria-description]')]
  // `querySelectorAll` самого корня не возвращает, а у строки ленты имя стоит
  // именно на корне (`article[aria-label]`).
  if (root instanceof Element) named.unshift(root)
  for (const node of named) {
    for (const attribute of ['aria-label', 'title', 'aria-description']) {
      const value = node.getAttribute(attribute)
      if (value !== null) parts.push(value)
    }
  }
  return parts.join('\n')
}
