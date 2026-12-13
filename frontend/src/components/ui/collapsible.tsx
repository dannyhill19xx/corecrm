/**
 * `Collapsible` официального реестра shadcn после нормализующего прохода.
 *
 * Стилей у компонента нет — это чистые примитивы Radix, — поэтому проход
 * свёлся к двум правкам:
 *
 * 1. Убрана директива `"use client"`. Это маркер серверных компонентов
 *    Next.js, а Next.js в стеке нет и не будет (§ What NOT to Use: Node-рантайм
 *    в поставке рядом с Python, SSR не нужен за логином). Строка, не значащая
 *    ничего, — это приглашение однажды поверить, что она что-то значит.
 * 2. Тип `React` импортирован явно. Реестр полагается на глобальный
 *    UMD-неймспейс; при `verbatimModuleSyntax` это работает, но зависит от
 *    настройки, которую компонент не контролирует.
 *
 * Применяется ровно в одном месте — карточка клиента ниже 1280px схлопывает
 * правую полку в секцию «Реквизиты» над лентой (§ Layout & Shell).
 */

import type * as React from 'react'
import { Collapsible as CollapsiblePrimitive } from 'radix-ui'

function Collapsible({ ...props }: React.ComponentProps<typeof CollapsiblePrimitive.Root>) {
  return <CollapsiblePrimitive.Root data-slot="collapsible" {...props} />
}

function CollapsibleTrigger({
  ...props
}: React.ComponentProps<typeof CollapsiblePrimitive.CollapsibleTrigger>) {
  return <CollapsiblePrimitive.CollapsibleTrigger data-slot="collapsible-trigger" {...props} />
}

function CollapsibleContent({
  ...props
}: React.ComponentProps<typeof CollapsiblePrimitive.CollapsibleContent>) {
  return <CollapsiblePrimitive.CollapsibleContent data-slot="collapsible-content" {...props} />
}

export { Collapsible, CollapsibleContent, CollapsibleTrigger }
