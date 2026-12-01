#!/bin/sh
set -eu
umask 077
trap 'rm -f /tmp/credentials.json /tmp/workflow.json' EXIT

node -e '
const fs = require("fs");
const e = process.env;
fs.writeFileSync("/tmp/credentials.json", JSON.stringify([
  { id: "reelsTelegram0001", name: "Telegram local", type: "telegramApi",
    data: { accessToken: e.TELEGRAM_BOT_TOKEN, baseUrl: "http://telegram-bot-api:8081" } },
  { id: "reelsPostgres0001", name: "Reels Postgres", type: "postgres",
    data: { host: "postgres", port: 5432, database: "n8n", user: "n8n", password: e.POSTGRES_PASSWORD, ssl: "disable" } },
  { id: "reelsAnthropic001", name: "Anthropic", type: "anthropicApi",
    data: { apiKey: e.ANTHROPIC_API_KEY, url: "https://api.anthropic.com" } },
]));
fs.writeFileSync("/tmp/workflow.json", fs.readFileSync("/init/workflow.json", "utf8")
  .replaceAll("__ALLOWED_TG_USER_IDS__", e.ALLOWED_TG_USER_IDS)
  .replaceAll("__ANTHROPIC_MODEL__", e.ANTHROPIC_MODEL));
'

n8n import:credentials --input=/tmp/credentials.json
n8n import:workflow --input=/tmp/workflow.json
n8n publish:workflow --id=reelsTelegram0001
