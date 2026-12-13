# Тестовая АТС для узлов `pbx` (план 12.1-11). ТОЛЬКО ТЕСТЫ: в поставку не едет.
#
# Asterisk распространяется под GPLv2. Образ собирают тесты локально
# (backend/tests/pbx_support.py) из пакета дистрибутива, и никуда он не
# публикуется. Ни один сервис compose на него не ссылается — это держит узел
# backend/tests/boundary/test_pbx_fixture_is_test_only.py.
#
# База взята по дайджесту, пакет — по номеру сборки. Образ, на котором замерено
# сопоставление сторон (D-09-01), не может смениться молча. Если пин уедет (Alpine
# заменяет -rN, не сохраняя прежних), сборка упадёт громко: «unable to select
# packages». Лечение одно — осознанно поднять пин и записать это.
#
# Контекст сборки собирает pbx_support.build_context: этот каталог плюс
# sounds/corecrm/*.wav (тоны 440/1000 Гц, тишина хвоста, речь золотого набора
# фазы 9). Напрямую из каталога фикстуры образ не собирается: звуков в
# репозитории нет.
FROM alpine:3.24.4@sha256:f59abe656b692d901e184be3445e084786602108599d2a51d229c0f5a48c71bf
RUN apk add --no-cache asterisk=22.9.0-r0
LABEL org.corecrm.test-only="true"
COPY etc/ /etc/asterisk/
COPY sounds/ /var/lib/asterisk/sounds/
CMD ["asterisk", "-f", "-vvv"]
