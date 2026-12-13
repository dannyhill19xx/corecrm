/**
 * Второе звено цепочки контракта: типы не расходятся со схемой.
 *
 * Сгенерированный `.d.ts` ловит расхождение бэкенда и фронтенда только в момент
 * перегенерации. Файл, лежащий в репозитории и никем не перепроверяемый, — это
 * артефакт, который ВЫГЛЯДИТ гарантией и ею не является: ровно тот класс, из-за
 * которого планы `01-01`, `01-06` и `01-07` генератор откладывали.
 *
 * Поэтому тест перегенерирует типы из закоммиченной схемы **в памяти** и
 * сравнивает с закоммиченным файлом. Красный тест означает одно из двух: либо
 * схему обновили без перегенерации, либо `.d.ts` правили руками.
 *
 * Первое звено — на бэкенде: `test_openapi_contract.py::
 * test_the_committed_openapi_document_matches_the_application` не даёт схеме
 * отстать от приложения. Третье — `tsc --noEmit`.
 *
 * Команда перегенерации одна и записана здесь же, чтобы её не искали:
 *
 *     npx openapi-typescript src/lib/openapi.json -o src/lib/api-types.d.ts
 */

import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import process from 'node:process'

import openapiTS, { astToString } from 'openapi-typescript'
import { describe, expect, it } from 'vitest'

const LIB = join(process.cwd(), 'src', 'lib')
const SCHEMA = join(LIB, 'openapi.json')
const TYPES = join(LIB, 'api-types.d.ts')

function normalise(text: string): string {
  // Из сравнения выбрасываются три вещи, ни одна из которых не является частью
  // контракта: стиль переносов строк (зависит от git-настроек машины), пустые
  // края и вводный баннер «this file was auto-generated» — его дописывает CLI и
  // не дописывает программный вызов того же генератора.
  return text
    .replace(/\r\n/g, '\n')
    .replace(/^\/\*\*[\s\S]*?\*\/\n/, '')
    .trim()
}

describe('контракт API: схема → типы', () => {
  it('закоммиченные типы порождены закоммиченной схемой', async () => {
    // Буфером, а не разобранным объектом: генератор принимает `Buffer` штатно, и
    // приведение типов, которое иначе понадобилось бы, скрыло бы настоящую
    // ошибку, если форма схемы однажды перестанет подходить.
    const regenerated = astToString(await openapiTS(readFileSync(SCHEMA)))

    expect(
      normalise(regenerated),
      'src/lib/api-types.d.ts отстал от src/lib/openapi.json. ' +
        'Перегенерируйте: npx openapi-typescript src/lib/openapi.json -o src/lib/api-types.d.ts',
    ).toBe(normalise(readFileSync(TYPES, 'utf8')))
  })

  it('схема описывает поверхности, ради которых генератор и заведён', () => {
    // Пустая или обрезанная схема сделала бы проверку выше вечно зелёной: два
    // одинаково пустых файла совпадают.
    const schema = JSON.parse(readFileSync(SCHEMA, 'utf8')) as {
      paths: Record<string, unknown>
      components: { schemas: Record<string, unknown> }
    }
    for (const path of [
      '/api/clients',
      '/api/clients/{client_id}',
      '/api/clients/facets/responsible',
      '/api/clients/lookup',
      '/api/search',
    ]) {
      expect(Object.keys(schema.paths), `в схеме нет ${path}`).toContain(path)
    }
    for (const model of ['ClientPage', 'ClientListItem', 'ClientCardView', 'ResponsibleOption']) {
      expect(Object.keys(schema.components.schemas), `в схеме нет модели ${model}`).toContain(model)
    }
  })
})
