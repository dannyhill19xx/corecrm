/**
 * Одна функция поиска подписи команды на все места, где команда названа
 * словами (план `12-17`, UI-SPEC фазы 12 P12-19, § Достройка C; `D-12-17`).
 *
 * **TL1 — порядок поиска и вырождение.** Сначала закрытый словарь скелета
 * (`AGENT_ACTIONS`, `FEED_TOOLS`, `AGENT_FIRST_ACTION_LABELS`), затем каталог
 * сервера `me.tool_labels`. Имени, у которого подписи нет ни там, ни там,
 * функция отвечает `null` — что НЕ рисовать, решает вызывающий; машинного
 * имени она не возвращает никогда.
 *
 * **Перепись — второй предмет файла.** «Функция одна на все места» — свойство
 * дерева, а не модуля: шестое место, заведшее свой `AGENT_ACTIONS[имя]`, снова
 * потеряло бы инструмент слоя, и ни один узел модуля этого бы не увидел.
 * Поэтому исходники читаются текстом, и индексировать словари подписей команд
 * вправе только этот модуль (и `copy.ts`, их дом).
 */

import { readdirSync, readFileSync } from 'node:fs'
import { join, relative, sep } from 'node:path'
import process from 'node:process'
import { describe, expect, it } from 'vitest'

import { AGENT_ACTIONS, AGENT_FIRST_ACTION_LABELS, FEED_TOOLS } from '@/lib/copy'
import {
  isSkeletonTwin,
  toolActionLabel,
  toolFeedLabel,
  toolFirstActionLabel,
} from '@/lib/toolLabel'
import {
  LAYER_TOOL,
  LAYER_TOOL_ACTION,
  LAYER_TOOL_FEED,
  LAYER_TOOL_LABELS,
} from '@/test/layerToolFixture'

/** Три поиска — один порядок. Узлы ниже гоняют их ОДНИМ перебором. */
const LOOKUPS = [
  ['toolActionLabel', toolActionLabel],
  ['toolFeedLabel', toolFeedLabel],
  ['toolFirstActionLabel', toolFirstActionLabel],
] as const

describe('TL1 — сначала словарь скелета, затем подпись с сервера, машинного имени нет', () => {
  it('команда скелета без каталога — подпись словаря скелета, как и было', () => {
    expect(toolActionLabel('task.create', {})).toBe(AGENT_ACTIONS['task.create'])
    expect(toolFeedLabel('task.create', {})).toBe(FEED_TOOLS['task.create'])
    expect(toolFirstActionLabel('email.send', {})).toBe(AGENT_FIRST_ACTION_LABELS['email.send'])
    // Не вакуумно: подписи скелета существуют, иначе равенство `undefined`
    // с `undefined` прошло бы и у функции, не читающей словарь вовсе.
    expect(AGENT_ACTIONS['task.create']).toBeTruthy()
    expect(FEED_TOOLS['task.create']).toBeTruthy()
  })

  it('каждая подпись трёх словарей скелета отдаётся функцией дословно', () => {
    for (const [name, label] of Object.entries(AGENT_ACTIONS)) {
      expect(toolActionLabel(name, LAYER_TOOL_LABELS), name).toBe(label)
    }
    for (const [name, label] of Object.entries(FEED_TOOLS)) {
      expect(toolFeedLabel(name, LAYER_TOOL_LABELS), name).toBe(label)
    }
    for (const [name, label] of Object.entries(AGENT_FIRST_ACTION_LABELS)) {
      expect(toolFirstActionLabel(name, LAYER_TOOL_LABELS), name).toBe(label)
    }
  })

  it('команда слоя — подпись с сервера: действие глаголом, лента существительным', () => {
    expect(toolActionLabel(LAYER_TOOL, LAYER_TOOL_LABELS)).toBe(LAYER_TOOL_ACTION)
    expect(toolFeedLabel(LAYER_TOOL, LAYER_TOOL_LABELS)).toBe(LAYER_TOOL_FEED)
  })

  it('первая кнопка ряда у инструмента слоя — его подпись ДЕЙСТВИЯ (`D-12-17`, решение `12-14`)', () => {
    // Отдельной подписи первой кнопки у слоя нет и не заводится: глагол
    // действия называет, что произойдёт, и не обещает обратимости родовым
    // «Применить» там, где о ней ничего не известно.
    expect(toolFirstActionLabel(LAYER_TOOL, LAYER_TOOL_LABELS)).toBe(LAYER_TOOL_ACTION)
  })

  it('имя без подписи ни там, ни там — `null`, а не машинное имя', () => {
    for (const [fn, lookup] of LOOKUPS) {
      expect(lookup('canary.probe', LAYER_TOOL_LABELS), `${fn}: имени нет нигде`).toBeNull()
      expect(lookup(LAYER_TOOL, {}), `${fn}: каталог пуст`).toBeNull()
      expect(lookup(LAYER_TOOL, undefined), `${fn}: сессии нет`).toBeNull()
      expect(lookup(LAYER_TOOL, null), `${fn}: сессии нет`).toBeNull()
    }
  })

  it('команда скелета вне словаря первой кнопки остаётся без неё и при каталоге слоя', () => {
    // Fail-closed `ActivityActions` не ослаблен: каталог несёт ТОЛЬКО имена
    // слоя, и команда скелета, которой первая кнопка не положена, её не
    // получает от чужого каталога.
    expect(toolFirstActionLabel('client.delete', LAYER_TOOL_LABELS)).toBeNull()
  })

  it('словарь скелета побеждает каталог: сервер не переименует команду скелета', () => {
    const shadowing = { 'task.create': { action: 'Чужое слово', feed: 'чужое слово' } }
    expect(toolActionLabel('task.create', shadowing)).toBe(AGENT_ACTIONS['task.create'])
    expect(toolFeedLabel('task.create', shadowing)).toBe(FEED_TOOLS['task.create'])
    expect(toolFirstActionLabel('task.create', shadowing)).toBe(
      AGENT_FIRST_ACTION_LABELS['task.create'],
    )
  })

  it('ключи прототипа — не подписи: ни функция, ни объект на экран не попадут', () => {
    // `'toString' in FEED_TOOLS` истинно, и прямое обращение отдало бы функцию.
    for (const name of ['toString', 'constructor', '__proto__', 'hasOwnProperty', 'valueOf']) {
      for (const [fn, lookup] of LOOKUPS) {
        expect(lookup(name, {}), `${fn}(${name})`).toBeNull()
        expect(lookup(name, LAYER_TOOL_LABELS), `${fn}(${name}) при каталоге`).toBeNull()
      }
    }
  })

  it('пустая или пробельная подпись с сервера — не подпись', () => {
    const blank = { [LAYER_TOOL]: { action: '', feed: '   ' } }
    for (const [fn, lookup] of LOOKUPS) {
      expect(lookup(LAYER_TOOL, blank), fn).toBeNull()
    }
  })

  it('функция не возвращает машинное имя НИ ПРИ КАКОМ входе', () => {
    const names = [
      ...Object.keys(AGENT_ACTIONS),
      ...Object.keys(FEED_TOOLS),
      LAYER_TOOL,
      'canary.probe',
      'agent.propose',
    ]
    for (const catalog of [undefined, {}, LAYER_TOOL_LABELS]) {
      for (const name of names) {
        for (const [fn, lookup] of LOOKUPS) {
          expect(lookup(name, catalog), `${fn}(${name})`).not.toBe(name)
        }
      }
    }
  })
})

/* =========================================================================
   WR-F02 (ревью фазы 12): подпись инструмента слоя, совпавшая с подписью
   команды СКЕЛЕТА. Загрузчик такое совпадение не видит — подписи скелета живут
   только в `copy.ts`, — поэтому решает экран, этой функцией.
   ========================================================================= */

describe('WR-F02 — инструмент слоя с подписью команды скелета требует уточнения', () => {
  const twin = AGENT_ACTIONS['client.create'] as string
  const twinOf = (action: string) => ({ 'sample.make_client': { action, feed: 'заведение' } })

  it('подпись слоя дословно та же, что у команды скелета, — двойник', () => {
    expect(isSkeletonTwin('sample.make_client', twinOf(twin))).toBe(true)
  })

  it('совпадение без учёта регистра и пробелов — тоже двойник (мера загрузчика, b58fbb44)', () => {
    const shouted = `  ${twin.toUpperCase().split(' ').join(String.fromCharCode(9) + '  ')}  `
    expect(isSkeletonTwin('sample.make_client', twinOf(shouted))).toBe(true)
  })

  it('совпадение с ЛЮБОЙ командой словаря скелета, а не с одной', () => {
    for (const label of Object.values(AGENT_ACTIONS)) {
      expect(isSkeletonTwin('sample.make_client', twinOf(label)), label).toBe(true)
    }
  })

  it('своя подпись слоя — не двойник', () => {
    expect(isSkeletonTwin(LAYER_TOOL, LAYER_TOOL_LABELS)).toBe(false)
  })

  it('команда скелета не двойник никогда — с ней сравнивают', () => {
    for (const name of Object.keys(AGENT_ACTIONS)) {
      expect(isSkeletonTwin(name, {}), name).toBe(false)
      // Каталог сервера, «переименовавший» команду скелета, её не трогает.
      expect(isSkeletonTwin(name, { [name]: { action: twin, feed: 'x' } }), name).toBe(false)
    }
  })

  it('без подписи — не двойник: машинное имя спутать не с чем', () => {
    expect(isSkeletonTwin('canary.probe', {})).toBe(false)
    expect(isSkeletonTwin('sample.make_client', undefined)).toBe(false)
    expect(isSkeletonTwin('sample.make_client', { 'sample.make_client': { action: ' ', feed: 'x' } })).toBe(
      false,
    )
  })
})

/* =========================================================================
   Перепись: словари подписей команд индексирует ОДИН модуль.
   ========================================================================= */

const SRC = join(process.cwd(), 'src')

/** Дом поиска и дом словарей. Больше не индексирует никто. */
const ALLOWED: ReadonlySet<string> = new Set(['lib/toolLabel.ts', 'lib/copy.ts'])

/** Обращение к словарю ПО КЛЮЧУ — ровно та форма, что теряла инструмент слоя. */
const INDEXES = /\b(?:AGENT_ACTIONS|FEED_TOOLS|AGENT_FIRST_ACTION_LABELS)\s*\??\.?\[/

/** Исходник без комментариев: объяснение правила красить перепись не вправе (Pitfall 5). */
function code(text: string): string {
  return text.replace(/\/\*[\s\S]*?\*\//g, ' ').replace(/(^|[^:])\/\/[^\n]*/g, '$1 ')
}

function sources(dir: string): string[] {
  const found: string[] = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) {
      found.push(...sources(path))
    } else if (
      /\.(ts|tsx)$/.test(entry.name) &&
      !/\.test\.(ts|tsx)$/.test(entry.name) &&
      !entry.name.endsWith('.d.ts')
    ) {
      found.push(path)
    }
  }
  return found
}

function offenders(): string[] {
  return sources(SRC)
    .map((path) => relative(SRC, path).split(sep).join('/'))
    .filter((name) => !ALLOWED.has(name))
    .filter((name) => INDEXES.test(code(readFileSync(join(SRC, name), 'utf8'))))
}

describe('перепись: словари подписей команд индексирует только `lib/toolLabel.ts`', () => {
  it('канарейка прибора: обращение по ключу находится, объяснение и перечисление — нет', () => {
    expect(INDEXES.test(code('const x = AGENT_ACTIONS[name]'))).toBe(true)
    expect(INDEXES.test(code('return FEED_TOOLS [tool] ?? null'))).toBe(true)
    expect(INDEXES.test(code('AGENT_FIRST_ACTION_LABELS?.[command]'))).toBe(true)
    expect(INDEXES.test(code('// прежде здесь стояло AGENT_ACTIONS[name]'))).toBe(false)
    expect(INDEXES.test(code('/* FEED_TOOLS[tool] */ const y = 1'))).toBe(false)
    expect(INDEXES.test(code('Object.keys(AGENT_ACTIONS).filter((n) => n in AGENT_ACTIONS)'))).toBe(
      false,
    )
  })

  it('перепись видит дерево: исходников больше сотни, и места P12-19 среди них', () => {
    const all = sources(SRC).map((path) => relative(SRC, path).split(sep).join('/'))
    expect(all.length).toBeGreaterThan(100)
    for (const place of [
      'components/AgentExplanation.tsx',
      'components/FeedItem.tsx',
      'components/RevertScopeDialog.tsx',
      'features/agent/AgentSettings.tsx',
      'features/agent/AgentPolicyEditor.tsx',
      'features/activity/ActivityActions.tsx',
      'features/activity/ActivityFeed.tsx',
    ]) {
      expect(all, `перепись не дотянулась до ${place}`).toContain(place)
    }
  })

  it('ни одно место не зовёт словарь подписей мимо функции поиска', () => {
    // Шестое место со своим `AGENT_ACTIONS[имя]` снова потеряло бы
    // инструмент слоя: пустой абзац, пропавшая строка или машинное имя.
    expect(offenders()).toEqual([])
  })
})
