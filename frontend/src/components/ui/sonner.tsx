/**
 * Тосты.
 *
 * **Написан здесь, а не взят из реестра, по одной конкретной причине.** Блок
 * `sonner` официального реестра импортирует `useTheme` из `next-themes` — пакета
 * из экосистемы Next.js, которого в стеке проекта нет и который тянул бы за
 * собой SSR-ориентированную модель темы. Тема в проекте — класс на `<html>` и
 * набор CSS-переменных (`01-UI-SPEC.md § Design System`), спрашивать её у
 * стороннего провайдера незачем. Поэтому берётся сам `sonner` (он в списке
 * стека) и обёртка в четыре строки, а не блок реестра.
 *
 * Цвета не передаются пропсами: тост берёт токены темы через `--normal-*`,
 * поэтому переключение светлой и тёмной темы его касается автоматически.
 *
 * Успех цветом не показывается — зелёного «успешно» в фазе 1 нет (§ Color):
 * подтверждение это тост с обычным текстом.
 */

import type * as React from 'react'
import { Toaster as Sonner, type ToasterProps } from 'sonner'

function Toaster(props: ToasterProps) {
  return (
    <Sonner
      className="toaster group"
      position="bottom-right"
      style={
        {
          '--normal-bg': 'var(--raised)',
          '--normal-text': 'var(--foreground)',
          '--normal-border': 'var(--border)',
        } as React.CSSProperties
      }
      {...props}
    />
  )
}

export { Toaster }
