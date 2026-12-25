# Кейс 1 (ELMA): Поиск нетипичного поведения заявок на закупку

- **Данные и условие:** [`data/`](data/)
- **Скрипт анализа:** [`scripts/detect_anomalies.py`](scripts/detect_anomalies.py)
- **Результаты и отчёт:** [`results/report.md`](results/report.md), [`results/anomalies.csv`](results/anomalies.csv)

## Воспроизведение

```bash
python scripts/detect_anomalies.py
```

Результат: 88 строк по 80 уникальным заявкам (9 критериев аномальности).
