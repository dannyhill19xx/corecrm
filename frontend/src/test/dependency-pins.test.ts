/**
 * Стиль пиннинга зависимостей фронтенда — узлом, а не памятью исполнителя.
 *
 * **Замер `10-RESEARCH § 2.3` (2026-09-22):** все 14 боевых и все 15
 * dev-зависимостей `package.json` пиннятся ТОЧНОЙ версией, единственное
 * исключение — `@types/node: "^26.2.0"`. До этого файла правило держалось
 * прецедентом фазы 1 и ревью; ревью такое ловит ровно до первого занятого дня.
 *
 * **Почему у `0.x` довод сильнее общего правила.** Каретка `^0.5.0` в npm
 * означает `>=0.5.0 <0.6.0`, то есть разрешает МИНОР — а у `0.x` по SemVer
 * минор и есть ломающий. Линия `@dnd-kit/react` жива: после `0.5.0`
 * (2026-06-11) под тегом `beta` вышло пять `0.5.1-beta-*`. «Версия приехала
 * сама» в тиражируемом скелете должна быть невозможна физически: обновление —
 * правка манифеста, видимая на ревью.
 *
 * **Заявленная, но не импортируемая зависимость — это версия, которую никто
 * не сверяет** (`10-RESEARCH § 2.3`, уточнение 1, довод дословно из манифеста
 * воркера). Обратное тоже верно: незаявленная, которую ИМПОРТИРУЮТ, — это
 * зависимость от чужого решения. Оба направления — узлы ниже, и предмет у
 * них — только семейство `@dnd-kit/*`: оно единственное вводится ЛИНИЕЙ из
 * нескольких пакетов, где легко объявить лишний (`@dnd-kit/abstract`) или
 * забыть нужный.
 *
 * Исключение для `@types/node` объявлено ЗАКРЫТЫМ МНОЖЕСТВОМ и сверяется
 * равенством: второе исключение, добавленное молча, красит узел.
 */

import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import { describe, expect, it } from 'vitest'

/** Корень фронтенда — `process.cwd()`, как у `design-lint.test.ts`: vitest запускается из `frontend/`. */
const FRONTEND = process.cwd()

interface Manifest {
  dependencies: Record<string, string>
  devDependencies: Record<string, string>
}

const MANIFEST = JSON.parse(readFileSync(join(FRONTEND, 'package.json'), 'utf-8')) as Manifest

/** Точная версия: три числа, ни каретки, ни тильды, ни диапазона. */
const EXACT = /^\d+\.\d+\.\d+$/

/**
 * Единственное разрешённое исключение из точного пина, и оно названо
 * ПОИМЁННО с версией. Множество закрытое.
 */
const RANGE_EXCEPTIONS: ReadonlyMap<string, string> = new Map([['@types/node', '^26.2.0']])

/** Продуктовые исходники без тестов: только они считаются «импортирующими». */
function productSources(dir: string): string[] {
  return readdirSync(dir).flatMap((entry) => {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) return productSources(full)
    if (!/\.tsx?$/.test(entry) || /\.test\.tsx?$/.test(entry)) return []
    return [full]
  })
}

/** Имена пакетов `@dnd-kit/*`, которые продуктовый код импортирует ПРЯМО. */
function importedDndKitPackages(): Set<string> {
  const found = new Set<string>()
  for (const file of productSources(join(FRONTEND, 'src'))) {
    const text = readFileSync(file, 'utf-8')
    for (const match of text.matchAll(/from\s+['"](@dnd-kit\/[a-z]+)['"]/g)) found.add(match[1])
  }
  return found
}

const declaredDndKitPackages = () =>
  Object.keys(MANIFEST.dependencies).filter((name) => name.startsWith('@dnd-kit/'))

describe('пиннинг зависимостей фронтенда', () => {
  it('каждая зависимость пиннится точной версией, исключения — закрытое множество', () => {
    const all = { ...MANIFEST.dependencies, ...MANIFEST.devDependencies }
    const ranged = Object.entries(all).filter(([, version]) => !EXACT.test(version))
    expect(
      new Map(ranged),
      'диапазон разрешён только `@types/node`; новое исключение объявляется здесь, а не молча',
    ).toEqual(RANGE_EXCEPTIONS)
  })

  it('`@dnd-kit/react` и `@dnd-kit/dom` объявлены точным пином 0.5.0 без каретки', () => {
    // Линия `0.x`: каретка разрешила бы минор, а у `0.x` минор и есть
    // ломающий. Версия названа литералом намеренно — обновление линии обязано
    // быть видимой правкой ДВУХ файлов, а не одного.
    expect(MANIFEST.dependencies['@dnd-kit/react']).toBe('0.5.0')
    expect(MANIFEST.dependencies['@dnd-kit/dom']).toBe('0.5.0')
  })

  it('каждый `@dnd-kit/*`, который импортирует продуктовый код, объявлен в манифесте', () => {
    // Незаявленная зависимость, которую ИМПОРТИРУЮТ, — зависимость от чужого
    // решения: транзитивный диапазон `^0.5.0` сверяет автор `@dnd-kit/react`,
    // а не мы.
    const declared = new Set(declaredDndKitPackages())
    const undeclared = [...importedDndKitPackages()].filter((name) => !declared.has(name))
    expect(undeclared, 'импортируется, но не объявлено').toEqual([])
  })

  it('`@dnd-kit/abstract` объявлен ТОЛЬКО если его импортирует продуктовый код', () => {
    // Заявленная, но не импортируемая, — это версия, которую никто не сверяет.
    // Решение принимается ПО ФАКТУ импортов (`10-19`, задача 1), а не по
    // списку из контракта, где `abstract` назван третьим.
    const declared = declaredDndKitPackages().includes('@dnd-kit/abstract')
    const imported = importedDndKitPackages().has('@dnd-kit/abstract')
    expect({ declared }, 'объявлять ⇔ импортировать').toEqual({ declared: imported })
  })

  it('гейт видит манифест с обеими группами и непустое дерево исходников', () => {
    // Канарейка: пустой манифест или пустой обход зелены по построению.
    expect(Object.keys(MANIFEST.dependencies).length).toBeGreaterThan(10)
    expect(Object.keys(MANIFEST.devDependencies).length).toBeGreaterThan(10)
    const sources = productSources(join(FRONTEND, 'src'))
    expect(sources.length).toBeGreaterThan(20)
    expect(sources.every((file) => !relative(FRONTEND, file).includes('.test.'))).toBe(true)
  })
})
