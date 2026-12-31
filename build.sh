#!/usr/bin/env bash
# Render build script for BloodConnect (Django + PostgreSQL)
set -o errexit

pip install --upgrade pip
pip install -r requirements.txt

python manage.py collectstatic --noinput
python manage.py migrate --noinput
