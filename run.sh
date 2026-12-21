#!/bin/bash
# Aja myClub-haku. Käyttää eristettyä .venv-ympäristöä.
cd "$(dirname "$0")"
exec ./.venv/bin/python fetch_myclub.py "$@"
