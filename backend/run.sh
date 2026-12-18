#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
export BOT_TOKEN="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11"
export APP_URL="https://localhost/"
export TELEGRAM_USER_IDS="1,2"
export DATABASE_URL="postgresql://anastisia@localhost/vdvoem"
export PORT="8080"
export SECURE_COOKIES="0"
/Users/anastisia/PycharmProjects/puntik_support_bot/.venv/bin/python app.py