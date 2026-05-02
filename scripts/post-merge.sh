#!/bin/bash
set -e

echo "🔧 Post-merge setup..."

# Создаём venv если нет
if [ ! -d "venv" ]; then
    echo "Creating venv..."
    LD_LIBRARY_PATH=/nix/store/bmi5znnqk4kg2grkrhk6py0irc8phf6l-gcc-14.2.1.20250322-lib/lib \
    python3 -m venv venv
fi

# Устанавливаем зависимости
echo "Installing dependencies..."
LD_LIBRARY_PATH=/nix/store/bmi5znnqk4kg2grkrhk6py0irc8phf6l-gcc-14.2.1.20250322-lib/lib \
venv/bin/pip install -q -r requirements.txt

echo "✅ Post-merge setup done!"
