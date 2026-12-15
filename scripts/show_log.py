"""Mostra in forma leggibile il log delle richieste (logs/requests.jsonl).

Esempi:
    python3 scripts/show_log.py                      # ultime 20 richieste
    python3 scripts/show_log.py -n 50 --user michele # ultime 50 di un utente
    python3 scripts/show_log.py --errors             # solo risposte 4xx e 5xx
    python3 scripts/show_log.py --body               # mostra anche il corpo della richiesta
"""
import argparse
import json
import sys
from collections import deque
from datetime import datetime
from pathlib import Path

DEFAULT_FILE = Path(__file__).resolve().parent.parent / "logs" / "requests.jsonl"


def read_records(path: Path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                yield json.loads(line)
            except ValueError:
                continue  # riga danneggiata (per esempio una scrittura interrotta)


def local_time(ts: str | None) -> str:
    """Converte l'orario UTC del log in quello del tuo computer."""
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%d/%m %H:%M:%S")
    except (TypeError, ValueError):
        return ts or "?"


def main() -> int:
    parser = argparse.ArgumentParser(description="Legge il log delle richieste del sistema.")
    parser.add_argument("-n", "--last", type=int, default=20, help="quante richieste mostrare (default 20)")
    parser.add_argument("--user", help="solo le richieste di questo utente")
    parser.add_argument("--errors", action="store_true", help="solo risposte con stato 400 o superiore")
    parser.add_argument("--body", action="store_true", help="mostra anche il corpo della richiesta")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE, help="file di log (default logs/requests.jsonl)")
    args = parser.parse_args()

    if not args.file.exists():
        print(f"File non trovato: {args.file}")
        print("Il sistema è stato avviato con AUDIT_LOG_FILE e la cartella logs/ condivisa?")
        return 1

    def keep(record: dict) -> bool:
        if args.user and record.get("user") != args.user:
            return False
        if args.errors and record.get("status", 0) < 400:
            return False
        return True

    rows = deque((r for r in read_records(args.file) if keep(r)), maxlen=args.last)
    if not rows:
        print("Nessuna richiesta corrisponde ai filtri.")
        return 0

    for r in rows:
        line = (f"{local_time(r.get('ts'))}  {r.get('user') or '-':<10} {r.get('method', '?'):<6} "
                f"{r.get('path', '?'):<42} {r.get('status', '?')}  {r.get('ms', '?')} ms")
        if r.get("intent"):
            line += f"  [{r['intent']}]"
        print(line)
        if args.body and r.get("body"):
            print(f"      {r['body']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())