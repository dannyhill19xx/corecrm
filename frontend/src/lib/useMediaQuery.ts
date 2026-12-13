/**
 * Признак «медиазапрос сейчас выполняется» — из `matchMedia`, а не из ширины.
 *
 * **Зачем он понадобился.** `ClientCard` монтирует правую полку ДВАЖДЫ и
 * переключает копии CSS-ом (`xl:hidden` / `hidden xl:block`). CSS решает, какая
 * копия видна, а React про это решение ничего не знает: до плана `01-23`
 * регистрация редактора в наборе открытых была завязана только на `editing`,
 * поэтому пересечение порога в правке оставляло СКРЫТУЮ копию
 * зарегистрированной навсегда — шапка снимала с себя акцент, а «Сохранить»
 * скрытой копии его несла невидимо. На экране акцентных кнопок ноль
 * (`01-REVIEW § CR-02`). Родитель обязан уметь сказать копиям, какая из них
 * интерактивна, а для этого — знать порог не только в CSS.
 *
 * **`useSyncExternalStore`, а не `useState` + эффект.** Значение живёт снаружи
 * React и меняется без его участия; подписка через этот хук исключает кадр, в
 * котором дерево отрисовано по старому значению.
 *
 * **Отсутствие `matchMedia` — не ошибка, а среда.** В jsdom его нет вовсе, и
 * от этого хука зависят ВСЕ существующие узлы карточки. Поэтому там он отвечает
 * `false` и не подписывается ни на что: «широкой раскладки нет» — верное
 * умолчание для среды без раскладки вообще.
 */

import { useCallback, useSyncExternalStore } from 'react'

/**
 * Порог широкой раскладки. **Объявлен здесь и больше нигде.**
 *
 * То же число, что брейкпойнт `xl` Tailwind в соседних классах (`xl:hidden`,
 * `hidden xl:block`). Единственность обязательна: расхождение числа в CSS и
 * числа в JS — единственный способ, которым правка `01-REVIEW § CR-02` может
 * сломаться МОЛЧА (копия считает себя интерактивной, а CSS её прячет).
 *
 * **Переехал сюда из `ClientCard.tsx` планом `02-16`,** и причина прямая: с
 * появлением панели вопроса мест, которым порог небезразличен, стало больше
 * одного, а константа, живущая внутри одного экрана, приглашает второе место
 * вписать литерал. Здесь же живёт хук, который этот порог и читает, — то есть
 * число стоит рядом со своим единственным потребителем.
 */
export const WIDE_LAYOUT_BREAKPOINT = 1280

/** Медиазапрос широкой раскладки. Собирается из константы, а не пишется рядом. */
export const WIDE_LAYOUT_QUERY = `(min-width: ${WIDE_LAYOUT_BREAKPOINT}px)`

/** Есть ли `matchMedia` в этом окружении. jsdom его не реализует. */
function supported(): boolean {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
}

export function useMediaQuery(query: string): boolean {
  const subscribe = useCallback(
    (onChange: () => void) => {
      if (!supported()) return () => undefined
      const list = window.matchMedia(query)
      list.addEventListener('change', onChange)
      return () => list.removeEventListener('change', onChange)
    },
    [query],
  )

  const read = useCallback(() => (supported() ? window.matchMedia(query).matches : false), [query])

  // Третий аргумент — снимок для сервера. SSR в поставке нет (Vite SPA), но
  // `useSyncExternalStore` требует значение, и `false` здесь — то же умолчание,
  // что у среды без `matchMedia`.
  return useSyncExternalStore(subscribe, read, () => false)
}
