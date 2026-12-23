# Engram

A local Windows notebook for finding and organizing Turkish and English text. The repository starts with a feasibility trial using invented notes.

## Run the spike

Use Python 3.12 or later with SQLite and Tk. No accounts or model downloads are required.

```powershell
python -m unittest discover -v
python -m engram.benchmark --split tune
python -m engram.benchmark
```

The [field trial](docs/trial.md) describes how to measure capture, search and review with private data. Keep real notes, exports, application data and backups outside this repository.
