/**
 * Гейт: собранный фронтенд не ходит наружу.
 *
 * On-prem означает ноль исходящих запросов с рабочей станции оператора. Гейт не
 * гипотетический: прогон Stitch уже дал три внешних CDN (cdn.tailwindcss.com,
 * Google Fonts, Material Symbols) — ровно тот дефект, который здесь ловится.
 *
 * Проверок две, и они разного веса.
 *
 * 1. **Позиция загрузки** (жёсткая, без исключений). В HTML и CSS ищутся места,
 *    из которых браузер действительно тянет ресурс: `href=`, `src=`, `url(`,
 *    `@import`. Внешний адрес там — красная сборка независимо от списка ниже.
 *
 * 2. **Любое упоминание домена** (со списком исключений). Каждое исключение —
 *    строковый литерал, который заведомо не является запросом, с письменной
 *    причиной. Новый домен, которого нет в списке, роняет сборку.
 *
 * Почему список вообще есть: голый `grep https?://` по dist даёт три
 * ложных срабатывания на пустом проекте (пространства имён XML внутри react-dom,
 * текст декодера ошибок React, MIT-баннер Tailwind). Гейт, который красный на
 * пустом проекте, выключают в первый же неудобный день — и вместе с ним
 * выключают настоящую проверку.
 */

import { readdirSync, readFileSync, statSync } from 'node:fs'
import { extname, join, relative } from 'node:path'
import { fileURLToPath } from 'node:url'

const DIST = fileURLToPath(new URL('../dist', import.meta.url))

/** Домены, встречающиеся как текст, а не как адрес запроса. */
const ALLOWED = new Map([
  [
    'http://www.w3.org',
    'пространства имён XML/SVG внутри react-dom (createElementNS, xlink). ' +
      'Это идентификаторы по спецификации DOM, а не адреса: браузер по ним не ходит.',
  ],
  [
    'https://react.dev',
    'текст декодера минифицированных ошибок React ("visit https://react.dev/errors/N"). ' +
      'Строка в сообщении об ошибке, запроса нет.',
  ],
  [
    'https://tailwindcss.com',
    'MIT-баннер в начале сгенерированного CSS. Комментарий и указание лицензии.',
  ],
])

const LOCAL = /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?$/

const FETCH_POSITIONS = [
  /\bhref\s*=\s*["']([^"']+)["']/gi,
  /\bsrc\s*=\s*["']([^"']+)["']/gi,
  /\burl\(\s*["']?([^"')]+)["']?\s*\)/gi,
  /@import\s+["']([^"']+)["']/gi,
]

function walk(dir) {
  const out = []
  for (const entry of readdirSync(dir)) {
    const full = join(dir, entry)
    if (statSync(full).isDirectory()) out.push(...walk(full))
    else out.push(full)
  }
  return out
}

let files
try {
  files = walk(DIST)
} catch {
  console.error('FATAL: каталог dist не найден — сначала `npm run build`')
  process.exit(1)
}

const failures = []

/** Текстовые артефакты. Шрифты и картинки не сканируются — там нет ни ссылок, ни строк. */
const TEXTUAL = new Set(['.html', '.css', '.js', '.mjs', '.cjs', '.json', '.svg', '.txt', '.map'])

for (const file of files) {
  const ext = extname(file)
  if (!TEXTUAL.has(ext)) continue

  const shown = relative(DIST, file)
  const text = readFileSync(file, 'utf8')

  if (ext === '.html' || ext === '.css') {
    for (const pattern of FETCH_POSITIONS) {
      for (const match of text.matchAll(pattern)) {
        const value = match[1].trim()
        if (/^(https?:)?\/\//i.test(value) && !LOCAL.test(value.replace(/\/.*$/, ''))) {
          failures.push(`${shown}: внешний ресурс в позиции загрузки — ${value}`)
        }
      }
    }
  }

  for (const match of text.matchAll(/https?:\/\/[a-zA-Z0-9.-]+/g)) {
    const origin = match[0]
    if (LOCAL.test(origin) || ALLOWED.has(origin)) continue
    failures.push(`${shown}: внешний домен — ${origin}`)
  }
}

if (failures.length > 0) {
  console.error('FATAL: собранный бандл обращается наружу или содержит новый внешний домен:')
  for (const failure of [...new Set(failures)]) console.error(`  - ${failure}`)
  console.error(
    '\nЕсли домен заведомо не является запросом, он добавляется в ALLOWED ' +
      'этого скрипта — с письменной причиной, а не молча.',
  )
  process.exit(1)
}

console.log(`Гейт внешних доменов: чисто (${files.length} файлов в dist).`)
for (const [domain, reason] of ALLOWED) console.log(`  разрешено ${domain} — ${reason}`)
