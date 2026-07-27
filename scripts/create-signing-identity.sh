#!/bin/bash
# Одноразовое создание СТАБИЛЬНОЙ локальной подписи для TranscriberApp.
#
# Зачем: macOS привязывает разрешения TCC (микрофон, «Запись экрана и
# системного звука», без которого Process Tap отдаёт тишину) к ПОДПИСИ
# приложения. Ad-hoc подпись меняется при каждой пересборке — поэтому
# разрешения слетали после каждого билда, и захват звука собеседника
# молча ломался (инцидент 2026-07-27). Стабильная самоподписанная
# идентичность даёт постоянный designated requirement (привязан к хешу
# сертификата), поэтому TCC помнит выданные разрешения между сборками.
#
# Идемпотентно: если сертификат уже есть — ничего не пересоздаёт.
# Тот же приём уже используется для GTDApp и VoiceKey на этой машине.
set -euo pipefail

CN="TranscriberApp Local Signing"
P12_PASS="transcriber"

if security find-certificate -c "$CN" >/dev/null 2>&1; then
  echo "Идентичность «$CN» уже существует. Ничего не делаю."
  echo "Проверка: codesign может ей подписывать —"
  T=$(mktemp); echo x >"$T"
  if codesign --force --sign "$CN" "$T" 2>/dev/null; then
    echo "  OK, подпись работает."
  else
    echo "  ВНИМАНИЕ: подпись не удалась — возможно, приватный ключ недоступен."
  fi
  rm -f "$T"
  exit 0
fi

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

cat >"$TMP/ext.cnf" <<'EOF'
[req]
distinguished_name = dn
[dn]
[v3]
keyUsage = critical,digitalSignature
extendedKeyUsage = critical,codeSigning
basicConstraints = critical,CA:false
EOF

openssl req -x509 -newkey rsa:2048 -sha256 -days 3650 -nodes \
  -keyout "$TMP/key.pem" -out "$TMP/cert.pem" \
  -subj "/CN=$CN" -config "$TMP/ext.cnf" -extensions v3

openssl pkcs12 -export -inkey "$TMP/key.pem" -in "$TMP/cert.pem" \
  -out "$TMP/ta.p12" -passout "pass:$P12_PASS" -name "$CN"

security import "$TMP/ta.p12" \
  -k "$HOME/Library/Keychains/login.keychain-db" \
  -P "$P12_PASS" -T /usr/bin/codesign

echo
echo "Идентичность «$CN» создана и импортирована в связку ключей."
echo "codesign уже может ей подписывать (build-*.sh это и делают)."
echo
echo "НЕОБЯЗАТЕЛЬНО, но рекомендуется — добавить доверие, чтобы Gatekeeper"
echo "принимал приложение без предупреждений (как у GTDApp/VoiceKey)."
echo "Потребует пароль администратора:"
echo
echo "  security find-certificate -c \"$CN\" -p > /tmp/ta-cert.pem"
echo "  sudo security add-trusted-cert -d -r trustRoot -p codeSign /tmp/ta-cert.pem"
echo "  rm /tmp/ta-cert.pem"
