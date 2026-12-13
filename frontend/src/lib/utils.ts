import { type ClassValue, clsx } from 'clsx'
import { extendTailwindMerge } from 'tailwind-merge'

/**
 * Разрешение конфликтов классов, знающее шкалу размеров текста этого проекта.
 *
 * **Зачем расширение, а не голый `twMerge`.** Проект объявил собственную шкалу —
 * `text-display | text-heading | text-body | text-label` (§ Typography).
 * `tailwind-merge` этих имён не знает и относит их к группе «цвет текста»,
 * потому что именно туда попадает всё неопознанное после `text-`. В строке вида
 *
 *     'bg-accent text-accent-foreground' + 'text-body'
 *
 * он считает `text-body` и `text-accent-foreground` конфликтующими и оставляет
 * последнее — то есть **выбрасывает цвет текста**.
 *
 * Отказ тихий и дорогой: наблюдался в браузере на кнопке «Войти» — мятная
 * заливка осталась, а надпись унаследовала `--foreground`, дав светлый текст на
 * светлом акценте (контраст порядка 1.4:1 при требуемых 4.5:1). Ни typecheck,
 * ни сборка, ни скан классов такого не видят: обе утилиты по отдельности
 * корректны, ломается их сочетание.
 */
const merge = extendTailwindMerge({
  extend: {
    classGroups: {
      'font-size': [{ text: ['display', 'heading', 'body', 'label'] }],
    },
  },
})

/** Канонический хелпер shadcn/ui: компоненты фазы 1+ импортируют его из `@/lib/utils`. */
export function cn(...inputs: ClassValue[]) {
  return merge(clsx(inputs))
}
