#!/bin/sh
# Сверка локальных колёс ПО СОДЕРЖИМОМУ (план 12.1-04, критерий 21 § Phase 12.1, D-12-09).
#
#   sh verify-wheels.sh <каталог> [<каталог>…]
#
# Каждое колесо НАШЕГО имени (скелет `corecrm`, слой и его зависимости, движок
# `ramcrusher-engine`) лежит рядом со своей суммой `<колесо>.sha256` — одна строка
# `sha256sum`: `<64 hex>  <имя колеса>` (или ` *<имя>`, как пишет Git Bash). Отказ — код 1
# и строка, называющая файл, если:
#   * у колеса нет суммы;
#   * сумма не совпала — колесо того же имени с другими байтами;
#   * сумма лежит, а колеса нет;
#   * сумма не в форме одной строки `sha256sum` для СВОЕГО колеса.
# Пустой каталог — код 0: слой без сторонних зависимостей законен, а отсутствие нужного
# колеса роняет установку следом. Нет каталога — отказ: опечатка в пути не равна «нечего
# сверять».
#
# Файл едет в двух копиях, равных байт в байт (узел backend/tests/boundary/test_local_wheels.py):
# deploy/verify-wheels.sh — в образ воркера (стадия `wheels` deploy/Dockerfile.worker),
# customer-layer-template/verify-wheels.sh — с шаблоном слоя к заказчику (его Dockerfile и
# README). Правится один — копируется во второй.
#
# Сверка проверяет ФАЙЛ. Что uv поставит из СВОЕГО кэша — другой вопрос: колесо того же
# имени uv берёт из кэша прежним содержимым (замер 12.1-04), поэтому после сверки установка
# шаблона идёт с `--refresh-package corecrm` (README шаблона).
#
# POSIX sh, без bash-расширений: исполняется `sh` образа `python:3.13-slim` (dash) и Git Bash.

set -eu

if [ "$#" -eq 0 ]; then
    echo "verify-wheels: укажите каталог колёс: sh verify-wheels.sh <каталог> [<каталог>…]" >&2
    exit 64
fi
if ! command -v sha256sum >/dev/null 2>&1; then
    echo "verify-wheels: нет sha256sum — сверять нечем, установка остановлена" >&2
    exit 69
fi

failed=0
refuse() {
    echo "verify-wheels: $*" >&2
    failed=1
}

for dir in "$@"; do
    if [ ! -d "$dir" ]; then
        refuse "каталога колёс нет: $dir"
        continue
    fi
    checked=0

    for wheel in "$dir"/*.whl; do
        [ -e "$wheel" ] || continue
        [ -f "$wheel.sha256" ] || refuse "у колеса нет суммы: $wheel (ожидался $wheel.sha256)"
    done

    for sum in "$dir"/*.whl.sha256; do
        [ -e "$sum" ] || continue
        wheel=${sum%.sha256}
        name=${wheel##*/}
        if [ ! -f "$wheel" ]; then
            refuse "сумма без колеса: $sum"
            continue
        fi
        line=$(tr -d '\r' <"$sum")
        hex=${line%% *}
        rest=${line#"$hex"}
        case "$hex" in
            *[!0-9a-f]*) hex= ;;
        esac
        if [ "${#hex}" -ne 64 ] || { [ "$rest" != "  $name" ] && [ "$rest" != " *$name" ]; }; then
            refuse "сумма не в форме «<64 hex>  $name» (одна строка sha256sum): $sum"
            continue
        fi
        if ! (cd "$dir" && printf '%s  %s\n' "$hex" "$name" | sha256sum -c - >/dev/null 2>&1); then
            refuse "sha256 не совпал: $wheel — колесо того же имени с другими байтами"
            continue
        fi
        checked=$((checked + 1))
    done

    echo "verify-wheels: $dir: колёс сверено $checked"
done

if [ "$failed" -ne 0 ]; then
    echo "verify-wheels: сверка не пройдена — установка остановлена" >&2
    exit 1
fi
echo "verify-wheels: OK"
