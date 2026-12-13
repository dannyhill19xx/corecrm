/**
 * Акцент заказчика на корне документа (фаза 12, `PLAT-03`: P12-02, P12-03, P12-08, P12-26).
 *
 * **Механизм — четыре носителя на `<html>`, а не запись в `--accent`** (P12-03).
 * `index.css` объявляет `--accent: var(--tenant-accent-light, <умолчание скелета>)`
 * в `:root` и `var(--tenant-accent-dark, …)` в `.dark`; этот модуль ставит и
 * снимает только носители. Прямая запись в `--accent` перебила бы инлайном и
 * `:root`, и `.dark`, и при смене класса темы на корне осталось бы значение не
 * той темы.
 *
 * **Умолчание скелета живёт ТОЛЬКО в `index.css`.** Здесь нет ни одного
 * литерального цвета — так велит правило 5 гейта дизайн-системы
 * (`design-lint.test.ts`, «предусловие PLAT-03»). `ACCENT_PATTERN` — формат,
 * а не цвет, и правилом не ловится.
 *
 * **Проверка ДО записи, и при любом отказе — ни одного носителя** (P12-08).
 * Невалидное значение пользовательского свойства подставляется в `var()` как
 * есть, `background-color: var(--accent)` становится недействительным на этапе
 * вычисления, и первичная кнопка теряет заливку целиком. Частичный набор хуже
 * пустого: одна тема была бы заказчика, другая — скелета (P12-05).
 *
 * Носители — не новые токены (P12-25): компонент берёт `bg-accent`, как и
 * раньше, и не знает, чей у него акцент. Кто и когда зовёт запись и снятие —
 * `AppShell.tsx` (эффект с очисткой, P12-02).
 */

import type { components } from '@/lib/api-types'

/** Акцент контура из `GET /api/me` — обе темы сразу (P12-05). */
export type TenantAccent = components['schemas']['TenantAccent']

/**
 * Формат значения (P12-04): решётка и шесть строчных шестнадцатеричных знаков.
 *
 * Сервер хранит и отдаёт строчные, поэтому прописные здесь — признак значения,
 * пришедшего мимо сервера (ручная правка базы), а не вариант записи. Якоря на
 * обоих концах: хвост вроде `;}` или перевод строки не проходит.
 */
export const ACCENT_PATTERN = /^#[0-9a-f]{6}$/

/** Имена четырёх носителей: тема × роль. Тот же набор читает `index.css`. */
export const TENANT_ACCENT_PROPERTIES = {
  light: {
    accent: '--tenant-accent-light',
    accent_foreground: '--tenant-accent-foreground-light',
  },
  dark: {
    accent: '--tenant-accent-dark',
    accent_foreground: '--tenant-accent-foreground-dark',
  },
} as const

const THEMES = ['light', 'dark'] as const
const ROLES = ['accent', 'accent_foreground'] as const

function isFormatted(value: unknown): value is string {
  return typeof value === 'string' && ACCENT_PATTERN.test(value)
}

/** Оттенок серого — три равные пары, без допуска (P12-26). Формат уже проверен. */
function isGrey(value: string): boolean {
  const red = value.slice(1, 3)
  return red === value.slice(3, 5) && red === value.slice(5, 7)
}

/**
 * Годен ли набор целиком: четыре значения формата P12-04, текст на акценте —
 * серый в обеих темах (P12-26).
 *
 * Принимает `unknown`: значение приходит из JSON, и проверка обязана выдержать
 * любую форму, а не только объявленную типом.
 */
export function accentIsValid(accent: unknown): accent is TenantAccent {
  if (typeof accent !== 'object' || accent === null) return false
  const themes = accent as Record<string, unknown>
  return THEMES.every((theme) => {
    const pair = themes[theme]
    if (typeof pair !== 'object' || pair === null) return false
    const values = pair as Record<string, unknown>
    return (
      isFormatted(values.accent) &&
      isFormatted(values.accent_foreground) &&
      isGrey(values.accent_foreground)
    )
  })
}

/**
 * Поставить четыре носителя на `root`. Невалидный набор не ставит ни одного.
 *
 * Проверка повторена здесь, хотя оболочка зовёт её сама: запись без проверки —
 * ровно та строка, которую следующий вызывающий забудет.
 */
export function applyTenantAccent(root: HTMLElement, accent: TenantAccent): void {
  if (!accentIsValid(accent)) return
  for (const theme of THEMES) {
    for (const role of ROLES) {
      root.style.setProperty(TENANT_ACCENT_PROPERTIES[theme][role], accent[theme][role])
    }
  }
}

/** Снять все четыре носителя с `root`. Чужие инлайновые свойства не трогаются. */
export function clearTenantAccent(root: HTMLElement): void {
  for (const theme of THEMES) {
    for (const role of ROLES) {
      root.style.removeProperty(TENANT_ACCENT_PROPERTIES[theme][role])
    }
  }
}
