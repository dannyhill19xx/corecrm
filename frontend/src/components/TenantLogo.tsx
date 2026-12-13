/**
 * Логотип контура — слот с нейтральным умолчанием.
 *
 * Существует ради `PLAT-05` и как предусловие `PLAT-03` (фаза 12,
 * «продукт под брендом заказчика»). Название продукта в интерфейсе родовое, а
 * логотип обязан быть **компонентом-слотом**, а не картинкой в разметке: иначе
 * в фазе 12 замена бренда превращается в обход всех экранов.
 *
 * Умолчание — вордмарк текстом, монохромный, без картинки. Не SVG-эмблема:
 * эмблема — это уже айдентика, а у скелета её нет и быть не должно.
 *
 * **Фаза 12: логотип заказчика приходит ДАННЫМИ** (проп `logo` = `me.logo`,
 * P12-13). Проп `children`, зарезервированный под «подмену слоем заказчика»,
 * снят: тему слой привозит данными (A1), а подмена слотов кодом отложена —
 * проп без производителя был обещанием, которое не исполняется.
 *
 * Четыре состояния — атрибут `data-logo-state` (§ Достройка A):
 *
 * - `wordmark` — `logo` нет (`null` или проп не передан). Так и только так слот
 *   рисует экран входа (B2): бренд до входа сделал бы контур узнаваемым.
 * - `pending` — картинка грузится. Ящик ПУСТОЙ: вордмарк до картинки был бы
 *   вспышкой чужого бренда.
 * - `image` — картинка встала.
 * - `failed` — `onError` (404, обрыв, ошибка декодирования). Ящик ПУСТОЙ той же
 *   ширины: картинка `invisible`, иконки битой картинки нет, вордмарка нет,
 *   повтора нет (P12-12). Отказ ручки виден в журнале сервера и в атрибуте.
 *
 * **Ширина ящика — ЧИСЛО из `me.logo`, а не вывод браузера** (P12-10): высота
 * 24 (`h-lg`, строка вордмарка), ширина `min(160, round(24 × w / h))`. Она
 * известна до загрузки, поэтому в `pending`, `image` и `failed` ящик один и тот
 * же, и имя контура справа не двигается. Картинка вписывается `object-contain`
 * и прижата влево: логотип шире предела становится ниже, а не обрезается.
 *
 * **Логотип декоративен — `alt=""`** (P12-11): рядом всегда стоит имя контура
 * с доступным именем «Контур {имя}» (P12-29), и непустой `alt` дал бы диктору
 * одно имя дважды подряд.
 *
 * **Таймера нет** (P12-30): `pending` и `failed` выглядят одинаково, и тайм-аут,
 * переводящий одно в другое, ничего видимого не меняет.
 *
 * **Слот никогда не читает сессию**: его рисует и экран входа. Логотип ему
 * передаёт оболочка.
 */

import { useState } from 'react'

import { TENANT_LOGO_PATH } from '@/lib/api'
import type { components } from '@/lib/api-types'
import { APP_NAME } from '@/lib/copy'
import { cn } from '@/lib/utils'

/** Адрес и стороны логотипа из `GET /api/me` (`width`/`height` — из заголовка файла). */
export type TenantLogoRef = components['schemas']['TenantLogoRef']

/** Высота ящика в пикселях — токен `lg` (`h-lg`), строка вордмарка Body 16/24. */
const LOGO_BOX_HEIGHT = 24

/** Предел ширины ящика (P12-10). Класс `max-w-[160px]` ниже — то же число. */
const LOGO_BOX_MAX_WIDTH = 160

/** Ширина ящика — до загрузки, из сторон, записанных сервером. */
function logoBoxWidth(logo: TenantLogoRef): number {
  return Math.min(LOGO_BOX_MAX_WIDTH, Math.round((LOGO_BOX_HEIGHT * logo.width) / logo.height))
}

export interface TenantLogoProps {
  /** Логотип контура (`me.logo`). Нет — вордмарк скелета. Экран входа его не передаёт. */
  readonly logo?: TenantLogoRef | null
  readonly className?: string
}

export function TenantLogo({ logo = null, className }: TenantLogoProps) {
  if (logo === null) {
    return (
      <span
        data-slot="tenant-logo"
        data-logo-state="wordmark"
        className={cn('inline-flex items-center text-body font-semibold text-foreground', className)}
      >
        {APP_NAME}
      </span>
    )
  }
  // Ключ — адрес байтов: новый логотип начинает с `pending`, а не наследует
  // исход прежнего.
  return <LogoBox key={logo.sha256} logo={logo} className={className} />
}

type Loading = 'pending' | 'image' | 'failed'

function LogoBox({ logo, className }: { readonly logo: TenantLogoRef; readonly className?: string }) {
  const [state, setState] = useState<Loading>('pending')
  return (
    <span
      data-slot="tenant-logo"
      data-logo-state={state}
      className={cn('inline-flex h-lg max-w-[160px] shrink-0 items-center', className)}
      style={{ width: logoBoxWidth(logo) }}
    >
      <img
        src={`${TENANT_LOGO_PATH}?v=${encodeURIComponent(logo.sha256)}`}
        alt=""
        onLoad={() => {
          setState('image')
        }}
        onError={() => {
          setState('failed')
        }}
        className={cn('h-full w-full object-contain object-left', state === 'failed' && 'invisible')}
      />
    </span>
  )
}
