"""Знімний модуль демонстрації відмов: зупинка і запуск контейнерів стенда з фіксованого білого списку.

Підключається лише оверлеєм deploy/docker-compose.demo-ops.yml. Основні сервіси про нього не знають.
Видалення: rm -rf backend/ops_control frontend/src/DemoOpsPanel.tsx deploy/docker-compose.demo-ops.yml tests/test_ops_control.py
"""
