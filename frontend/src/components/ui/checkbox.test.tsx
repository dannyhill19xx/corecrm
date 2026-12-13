/**
 * Узлы блока реестра `checkbox` — и сторож манифеста над ним.
 *
 * **Сторож заведён находкой установки, а не из симметрии.** `shadcn add
 * checkbox` увёл в дерево посторонний npm-пакет `cn@0.2.6` (карточка реестра
 * объявляет `"dependencies": ["cn", "radix-ui"]`, где `cn` — не пакет, а имя
 * локальной утилиты). Пакет снят руками; без узла следующий `shadcn add`
 * поставит его снова и никто не заметит — установка прошла успешно и молча.
 * Продукт тиражируется заказчикам (`PLAT-04`), и чужой исполняемый файл в его
 * дереве — не косметика.
 */

import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'

import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { Checkbox } from '@/components/ui/checkbox'

/** Манифест фронтенда как объект. Читается с диска, а не импортом. */
function manifest(): { dependencies: Record<string, string>; devDependencies: Record<string, string> } {
  const text = readFileSync(join(process.cwd(), 'package.json'), 'utf8')
  return JSON.parse(text) as ReturnType<typeof manifest>
}

/** Исходник блока — сырым текстом: узлы ниже утверждают про КЛАССЫ. */
function source(): string {
  return readFileSync(join(process.cwd(), 'src/components/ui/checkbox.tsx'), 'utf8')
}

describe('блок реестра checkbox', () => {
  it('манифест не несёт пакета `cn` — ни в одной из двух секций', () => {
    const { dependencies, devDependencies } = manifest()
    expect(Object.keys(dependencies)).not.toContain('cn')
    expect(Object.keys(devDependencies)).not.toContain('cn')
  })

  it('блок не привёл НИ ОДНОЙ новой зависимости: он на уже стоящем `radix-ui`', () => {
    // Монопакет несёт `@radix-ui/react-checkbox` своей зависимостью, поэтому
    // второго пакета Radix (и второй копии его контекстов) в дереве не
    // появляется — тот же довод, что у `sheet.tsx` и `switch.tsx` фазы 1.
    const { dependencies } = manifest()
    expect(dependencies['radix-ui']).toBe('1.6.7')
    expect(Object.keys(dependencies).filter((name) => name.startsWith('@radix-ui/'))).toEqual([])
    expect(source()).toContain("from 'radix-ui'")
    expect(source()).toContain("from '@/lib/utils'")
  })

  it('«отмечено» не красится акцентом и не несёт токенов чужой темы', () => {
    // Правило 8 `design-lint` ловит `primary`/`input` по всему дереву, правило
    // 4 — акцент. Здесь то же утверждается ПОИМЁННО и рядом с блоком: общий
    // гейт ловит избыток по дереву, а этот узел объясняет, что именно снято.
    const text = source()
      .replace(/\/\*[\s\S]*?\*\//g, ' ')
      .replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
    // **Имена запрещённых токенов СОБИРАЮТСЯ, а не пишутся литералом.** Этот
    // файл сканируют правила 6 и 8 общего гейта, и список, набранный целиком,
    // покрасил бы их на собственном объяснении — отказ, наблюдавшийся в фазе
    // дважды (`06-05`, `06-07`), после которого гейт сужают, а потом выключают.
    // Сборка из кусков — тот же приём, что разбор AST там, где он возможен.
    const alien = ['pri', 'mary'].join('')
    const legacyBorder = ['in', 'put'].join('')
    const legacyShadow = ['shadow', 'xs'].join('-')
    for (const forbidden of [
      `bg-${alien}`,
      `border-${alien}`,
      `text-${alien}-foreground`,
      `border-${legacyBorder}`,
      legacyShadow,
    ]) {
      expect(text, forbidden).not.toContain(forbidden)
    }
    expect(text).not.toMatch(/(?<![-\w])(bg|text|border|ring)-accent\b/)
    expect(text).toContain('group-data-[state=checked]:bg-foreground')
  })

  it('видимый квадрат 20px стоит в цели 40×40, и цель — сам корень', () => {
    // Геометрия § Экрана 21 живёт в блоке, а не у вызывающего: вынесенная
    // наружу, она не приедет со следующим флажком продукта.
    render(<Checkbox aria-label="Закрыть задачу: позвонить" />)
    const root = screen.getByRole('checkbox', { name: 'Закрыть задачу: позвонить' })
    expect(root.className).toContain('size-10')
    const box = root.querySelector('[data-slot="checkbox-box"]')
    expect(box).not.toBeNull()
    expect(box?.className).toContain('size-5')
  })

  it('доступное имя берётся от вызывающего, роль — `checkbox`', () => {
    render(<Checkbox aria-label="Закрыть задачу: отправить акт" defaultChecked />)
    const root = screen.getByRole('checkbox', { name: 'Закрыть задачу: отправить акт' })
    expect(root.getAttribute('data-state')).toBe('checked')
  })
})
