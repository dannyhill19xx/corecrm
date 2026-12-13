/**
 * Клиент системного API.
 *
 * Путь относительный (`/api/...`), а не абсолютный: абсолютный URL с именем
 * хоста — это внешний домен в собранном бандле, а гейт сборки такой бандл не
 * пропускает. В dev запросы уходят через прокси Vite, в поставке — через nginx.
 *
 * **Тип ответа больше не выписан руками.** Он приезжает из `@/lib/api-types`,
 * то есть из того же документа OpenAPI, который отдаёт приложение. Рукописный
 * интерфейс, живший здесь с фазы 1, был вторым источником правды о форме
 * ответа — и разошёлся с первым ровно так, как расходятся все копии: план
 * 02-17 добавил ответу семь полей, а копия про них не знала, и `tsc` молчал бы,
 * потому что проверял бы согласие фронтенда с самим собой. Это то самое звено,
 * ради которого `openapi-typescript` вообще заведён:
 *
 * 1. `test_openapi_contract.py` не даёт `openapi.json` отстать от приложения;
 * 2. `api-types.test.ts` не даёт `api-types.d.ts` отстать от схемы;
 * 3. `tsc --noEmit` не даёт коду разойтись с типами.
 *
 * Рукописный интерфейс разрывал цепочку на третьем звене.
 */

import type { components } from '@/lib/api-types'

/**
 * Идентичность процесса и состояние его индекса.
 *
 * Состав полей объявлен на сервере (`corecrm/api/system.py`) и описан там же:
 * `chunk_version` — АКТИВНАЯ версия нарезки (`D-61`), `engine`/`embedder` —
 * версии, которыми собран индекс, `model` — объявленное состояние модели двумя
 * значениями (`D-55`). Дублировать эти пояснения здесь означало бы завести
 * второй их источник — ровно то, от чего избавляет замена интерфейса алиасом.
 */
export type SystemVersion = components['schemas']['SystemVersion']

/** Состояние модели: ровно два значения, оба машинные (`D-55`). */
export type ModelState = components['schemas']['ModelState']

export class ApiError extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

/**
 * Путь ручки логотипа контура (`GET /api/tenant/logo?v={sha256}`, фаза 12, P12-15).
 *
 * Одна константа на продукт: адрес собирает слот бренда (`TenantLogo.tsx`) из
 * `me.logo.sha256`. Байты ручка выбирает по сессии, а не по `v`: отдаётся
 * логотип своего контура, и только с сессией, поэтому до входа логотип не
 * узнать. `v` решает одно — кэш (WR-B03, ревью фазы 12): совпал с sha256
 * отданных байтов — ответ `private, immutable`, и смена файла меняет адрес; не
 * совпал (`me` прочитан до смены логотипа или до смены контура в соседней
 * вкладке) — те же байты с `no-store`, и чужие байты под этим адресом на год не
 * лягут. Статус в обоих случаях 200, поэтому слот встаёт в `image`, а не в
 * `failed`.
 */
export const TENANT_LOGO_PATH = '/api/tenant/logo'

export async function fetchSystemVersion(signal?: AbortSignal): Promise<SystemVersion> {
  const response = await fetch('/api/system/version', {
    headers: { Accept: 'application/json' },
    signal,
  })
  if (!response.ok) {
    throw new ApiError(response.status, `Ответ ${response.status} от /api/system/version`)
  }
  return (await response.json()) as SystemVersion
}
