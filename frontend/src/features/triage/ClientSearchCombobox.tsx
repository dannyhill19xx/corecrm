/**
 * Комбобокс «Найти клиента» под кандидатами: для случая, когда правильного
 * клиента в пяти подсказках нет.
 *
 * **Тот же виджет, что поле-ссылка фазы 1** — переиспользуется `Combobox`
 * (`features/team/Combobox.tsx`) и тот же источник записей, что у пикера
 * временного доступа: `GET /api/clients/lookup`, скоуплен видимостью
 * спрашивающего на сервере (правило против оракула № 2 экрана 12).
 *
 * **В строке результата — название И ИНН**: тёзок различает реквизит.
 * Пустая выдача — дословно «Ничего не найдено» (`EMPTY_SEARCH`, D-18: один
 * текст для пустоты и для прав — умолчание `Combobox`, здесь не трогается).
 */

import { useEffect, useState } from 'react'

import { lookupClients, type ClientListItem } from '@/features/team/api'
import { Combobox, type ComboboxOption } from '@/features/team/Combobox'
import { EMPTY_VALUE, TRIAGE_SEARCH_PLACEHOLDER } from '@/lib/copy'

const TAX_ID_PREFIX = 'ИНН'

/** Выбранный клиент. Имя нужно тосту «Привязано: {Клиент}». */
export interface SelectedClient {
  readonly id: string
  readonly name: string
}

export interface ClientSearchComboboxProps {
  /** Подсветка выбора, когда клиент выбран ИМЕННО поиском. */
  readonly value: string | null
  readonly onSelect: (client: SelectedClient) => void
  readonly className?: string
}

export function ClientSearchCombobox({ value, onSelect, className }: ClientSearchComboboxProps) {
  const [query, setQuery] = useState('')
  const [found, setFound] = useState<readonly ClientListItem[]>([])

  useEffect(() => {
    const needle = query.trim()
    if (!needle) {
      setFound([])
      return
    }
    let alive = true
    // Отказ съедается молча: поиск, который не ответил, — это пустая выдача,
    // а не сломанный экран; повтор — следующий ввод.
    void lookupClients(needle)
      .then((items) => {
        if (alive) setFound(items)
      })
      .catch(() => {
        if (alive) setFound([])
      })
    return () => {
      alive = false
    }
  }, [query])

  const options: readonly ComboboxOption[] = found.map((client) => ({
    value: client.id,
    label: client.legal_name,
    hint: `${TAX_ID_PREFIX} ${client.inn ?? EMPTY_VALUE}`,
  }))

  return (
    <Combobox
      className={className}
      label={TRIAGE_SEARCH_PLACEHOLDER}
      placeholder={TRIAGE_SEARCH_PLACEHOLDER}
      options={options}
      value={value}
      onChange={(clientId) => {
        const client = found.find((row) => row.id === clientId)
        if (client) onSelect({ id: client.id, name: client.legal_name })
      }}
      onQueryChange={setQuery}
    />
  )
}
