"""CLI interattiva del Smart Home Bar & Cocktail Advisor.

Client sottile: traduce i comandi in chiamate REST al Process-Centric Service (:8004).
"""
import cmd
import inspect
import json
import os
import shutil
from urllib.parse import quote

import requests

BASE_URL = os.getenv("API_URL", "http://localhost:8004")
AUTH = (os.getenv("API_USER", "admin"), os.getenv("API_PASSWORD", "changeme"))

# ordine in cui i comandi compaiono in 'help'
COMMAND_ORDER = ["inventory", "add", "remove", "ingredients", "prefs", "suggest", "party", "ask", "user", "status", "help", "exit"]

TIMEOUT = 60  # la prima richiesta può essere lenta: l'Adapter scarica il catalogo
ASK_TIMEOUT = 180  # 'ask' include anche il caricamento del modello LLM


# ---------- Utility di stampa ----------

def print_columns(items: list[str], indent: int = 2) -> None:
    """Stampa una lista di parole su più colonne, adattandosi alla larghezza del terminale."""
    if not items:
        return
    width = max(len(i) for i in items) + 2
    total = shutil.get_terminal_size((100, 20)).columns - indent
    per_row = max(1, total // width)
    for start in range(0, len(items), per_row):
        row = items[start:start + per_row]
        print(" " * indent + "".join(item.ljust(width) for item in row).rstrip())


def split_names(arg: str) -> list[str]:
    """Separa i nomi con la virgola: 'gin, lime juice' -> ['gin', 'lime juice'].
    Senza virgole l'intero testo è un solo nome ('lime juice' resta unito)."""
    return [p.strip().strip("\"'") for p in arg.split(",") if p.strip()]


def describe_error(response: requests.Response) -> str:
    """Trasforma una risposta di errore del server in un messaggio leggibile."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        return f"Errore {response.status_code}"

    if isinstance(detail, dict):
        if "invalid" in detail and "valid" in detail:
            return (f"Preferenze non valide: {', '.join(detail['invalid'])}. "
                    f"Valide: {', '.join(detail['valid'])}.")
        if "services" in detail:
            down = [s["service"] for s in detail["services"] if not s["up"]]
            return "Servizi non raggiungibili: " + ", ".join(down)
    if isinstance(detail, list):  # errore di validazione (422)
        return "Parametri non validi (controlla i valori inseriti)."
    return str(detail) if detail else f"Errore {response.status_code}"


def describe_request(understood: dict) -> str:
    """Riassume in una frase la richiesta che l'LLM ha estratto dal testo."""
    intent = understood["intent"]
    prefs = ", ".join(understood["preferences"])
    if intent == "party":
        text = f"festa per {understood['guests']} ospiti, al massimo {understood['max_bottles']} bottiglie da comprare"
        return text + (f", gusti: {prefs}" if prefs else "")
    if intent == "suggest":
        return "cosa preparare adesso e cosa comprare"
    if intent == "add":
        return "aggiungere all'inventario: " + ", ".join(understood["ingredients"])
    if intent == "set_preferences":
        return f"impostare i gusti: {prefs}"
    return intent


# ---------- Shell ----------

class Mixologist(cmd.Cmd):
    intro = "\nSmart Home Bar & Cocktail Advisor\nScrivi 'help' per l'elenco dei comandi.\n"

    def __init__(self) -> None:
        super().__init__()
        self.user_id = os.getenv("BAR_USER", "default")
        self._update_prompt()

    def _update_prompt(self) -> None:
        self.prompt = f"mixologist [{self.user_id}]> "

    def get_names(self):
        # nasconde dall'elenco di 'help' gli alias interni (restano comunque utilizzabili)
        return [n for n in super().get_names() if n not in ("do_EOF", "do_quit")]

    def do_help(self, arg):
        """help [comando] - mostra l'elenco dei comandi, o i dettagli di uno"""
        arg = arg.strip()
        if arg:
            func = getattr(self, "do_" + arg, None)
            if func is None:
                print(f"Comando sconosciuto: {arg}")
            else:
                print(inspect.cleandoc(func.__doc__ or "Nessuna descrizione."))
            return

        names = [n[3:] for n in self.get_names() if n.startswith("do_")]
        names.sort(key=lambda n: (COMMAND_ORDER.index(n) if n in COMMAND_ORDER else len(COMMAND_ORDER), n))

        rows = []
        for name in names:
            first_line = (getattr(self, "do_" + name).__doc__ or "").strip().splitlines()[0]
            usage, _, description = first_line.partition(" - ")
            rows.append((usage or name, description))

        width = max(len(usage) for usage, _ in rows) + 3
        print("\nComandi disponibili:\n")
        for usage, description in rows:
            print(f"  {usage.ljust(width)}{description}")
        print("\nScrivi 'help <comando>' per i dettagli.\n")

    def emptyline(self) -> bool:
        return False  # di default cmd ripete l'ultimo comando: qui non fa nulla

    def api(self, method: str, path: str, timeout: int = TIMEOUT, **kwargs):
        """Chiama il Process-Centric Service. Restituisce il JSON, oppure None se c'è stato un errore."""
        try:
            response = requests.request(method, f"{BASE_URL}{path}", auth=AUTH, timeout=timeout, **kwargs)
        except requests.ConnectionError:
            print(f"Errore: impossibile contattare il sistema su {BASE_URL}. È acceso?")
            return None
        except requests.Timeout:
            print("Errore: il sistema non ha risposto in tempo.")
            return None

        if response.status_code == 401:
            print("Errore: credenziali non valide (controlla API_USER e API_PASSWORD).")
            return None
        if not response.ok:
            print(f"Errore: {describe_error(response)}")
            return None
        return response.json()

    def _uid(self) -> str:
        return quote(self.user_id, safe="")

    # ----- Stampa dei risultati (condivisa tra i comandi e 'ask') -----

    def _print_add(self, data: dict) -> None:
        if data["added"]:
            print("Aggiunti:        " + ", ".join(data["added"]))
        if data["already_present"]:
            print("Già presenti:    " + ", ".join(data["already_present"]))
        if data["ignored"]:
            print("Non riconosciuti: " + ", ".join(data["ignored"])
                  + "   (usa 'ingredients <filtro>' per cercare il nome giusto)")

    def _print_prefs(self, data: dict) -> None:
        current = data["preferences"]
        print("Gusti: " + (", ".join(current) if current else "nessuno impostato"))

    def _print_suggest(self, data: dict) -> None:
        print(f"\nPronti da preparare ({len(data['ready'])}):")
        if data["ready"]:
            print_columns([r["name"] for r in data["ready"]])
        else:
            print("  nessuno")

        print(f"\nA un ingrediente di distanza ({len(data['one_missing'])}):")
        for r in data["one_missing"][:15]:
            print(f"  • {r['name']}  (manca: {r['missing']})")
        if len(data["one_missing"]) > 15:
            print(f"  ... e altri {len(data['one_missing']) - 15}")

        if data["shopping_tips"]:
            print("\nCosa comprare (ingredienti che sbloccano più cocktail):")
            for tip in data["shopping_tips"][:8]:
                print(f"  • {tip['ingredient']}: +{tip['unlocks']}")
        print()

    def _print_party(self, data: dict) -> None:
        print(f"\nFesta per {data['guests']} ospiti: circa {data['total_drinks']} drink")
        prefs = data["preferences_used"]
        print("Gusti considerati: " + (", ".join(prefs) if prefs else "nessuno"))

        if not data["menu"]:
            print("\nNessun cocktail realizzabile con questo budget. "
                  "Aggiungi ingredienti con 'add' o aumenta le bottiglie acquistabili.\n")
            return

        print("\nMenu consigliato:")
        for i, item in enumerate(data["menu"], 1):
            print(f"  {i}. {item['name']}  x {item['servings']}")
            extra = []
            if item["bottles_to_buy"]:
                extra.append("bottiglie: " + ", ".join(item["bottles_to_buy"]))
            if item["fresh_to_buy"]:
                extra.append("freschi: " + ", ".join(item["fresh_to_buy"]))
            if extra:
                print("     da comprare -> " + " | ".join(extra))

        print("\nLista della spesa")
        print("  Bottiglie: " + (", ".join(data["bottles_to_buy"]) or "nessuna, hai già tutto"))
        print("  Freschi:   " + (", ".join(data["fresh_to_buy"]) or "nessuno"))
        print()

    # ----- Stato -----

    def do_status(self, _):
        """status - verifica che tutti i servizi siano raggiungibili"""
        if self.api("GET", "/status") is not None:
            print("Tutti i servizi rispondono.")

    # ----- Inventario -----

    def do_inventory(self, _):
        """inventory - mostra gli ingredienti salvati nel tuo mobile bar"""
        data = self.api("GET", f"/users/{self._uid()}/inventory")
        if data is None:
            return
        items = data["ingredients"]
        if not items:
            print("L'inventario è vuoto. Usa 'add <ingrediente> ...' per aggiungere bottiglie.")
            return
        print(f"Inventario di '{self.user_id}' ({len(items)}):")
        print_columns(items)

    def do_add(self, arg):
        """add <ing1>, <ing2> ... - aggiunge ingredienti all'inventario

        Gli ingredienti si separano con la virgola e vengono validati sul catalogo.
        Esempi:  add gin   |   add gin, lime juice, campari
        """
        names = split_names(arg)
        if not names:
            print("Uso: add <ingrediente>[, <ingrediente> ...]")
            return
        data = self.api("POST", f"/users/{self._uid()}/inventory", json={"ingredients": names})
        if data is not None:
            self._print_add(data)

    def do_remove(self, arg):
        """remove <ingrediente> - rimuove un ingrediente terminato

        Esempio:  remove lime juice
        """
        name = arg.strip()
        if not name:
            print("Uso: remove <ingrediente>")
            return
        data = self.api("DELETE", f"/users/{self._uid()}/inventory/{quote(name, safe='')}")
        if data is not None:
            print(f"Rimosso: {data['removed']}")

    def do_ingredients(self, arg):
        """ingredients [filtro] - elenca (o cerca) gli ingredienti riconosciuti dal sistema"""
        q = arg.strip()
        data = self.api("GET", "/ingredients", params={"q": q} if q else None)
        if data is None:
            return
        if data["count"] == 0:
            print(f"Nessun ingrediente corrisponde a '{q}'.")
            return
        print(f"{data['count']} ingredienti" + (f" contenenti '{q}'" if q else "") + ":")
        print_columns(data["ingredients"])

    # ----- Preferenze -----

    def do_prefs(self, arg):
        """prefs [gusti...] - mostra o imposta i tuoi gusti

        Gusti validi: bitter, fresh, sweet, strong, low-sugar.
        Esempi:  prefs fresh low-sugar   |   prefs none (cancella tutto)
        """
        words = arg.lower().replace(",", " ").split()
        if not words:
            data = self.api("GET", f"/users/{self._uid()}/preferences")
        else:
            prefs = [] if words == ["none"] else words
            data = self.api("PUT", f"/users/{self._uid()}/preferences", json={"preferences": prefs})
        if data is not None:
            self._print_prefs(data)

    # ----- Raccomandazioni -----

    def do_suggest(self, _):
        """suggest - cocktail pronti, a un ingrediente di distanza e migliori acquisti"""
        data = self.api("GET", f"/users/{self._uid()}/suggest")
        if data is not None:
            self._print_suggest(data)

    def do_party(self, arg):
        """party <ospiti> [max_bottiglie] - menu ottimizzato per una festa

        max_bottiglie è il numero massimo di bottiglie da comprare (default 2).
        Esempio:  party 8 2
        """
        parts = arg.split()
        try:
            guests = int(parts[0])
            max_bottles = int(parts[1]) if len(parts) > 1 else 2
        except (IndexError, ValueError):
            print("Uso: party <ospiti> [max_bottiglie]   esempio: party 8 2")
            return

        data = self.api("POST", f"/users/{self._uid()}/party",
                        json={"guests": guests, "max_bottles": max_bottles})
        if data is not None:
            self._print_party(data)

    # ----- Linguaggio naturale -----

    def do_ask(self, arg):
        """ask <frase> - richiesta in linguaggio naturale (LLM locale)

        L'LLM traduce la frase in una richiesta strutturata, poi il sistema la esegue.
        Capisce: feste, cosa preparare/comprare, nuovi ingredienti, gusti.
        Esempio:  ask Ho 8 amici stasera, ci piacciono drink freschi e poco dolci
                  e posso prendere al massimo 2 bottiglie
        """
        text = arg.strip()
        if not text:
            print("Uso: ask <frase>   esempio: ask Ho 8 amici stasera e posso comprare 2 bottiglie")
            return

        print("Sto interpretando la richiesta (la prima volta può richiedere qualche secondo)...")
        data = self.api("POST", f"/users/{self._uid()}/ask", timeout=ASK_TIMEOUT, json={"text": text})
        if data is None:
            return

        print("\nHo interpretato: " + describe_request(data["understood"]))
        print("Payload: " + json.dumps(data["understood"], ensure_ascii=False))

        result = data["result"]
        intent = data["intent"]
        if intent == "party":
            self._print_party(result)
        elif intent == "suggest":
            self._print_suggest(result)
        elif intent == "add":
            self._print_add(result)
        elif intent == "set_preferences":
            self._print_prefs(result)

    # ----- Utente e uscita -----

    def do_user(self, arg):
        """user [id] - mostra o cambia l'utente corrente

        Ogni utente ha un inventario e dei gusti propri.
        """
        new_id = arg.strip()
        if new_id:
            self.user_id = new_id
            self._update_prompt()
        print(f"Utente corrente: {self.user_id}")

    def do_exit(self, _):
        """exit - esce dalla shell"""
        print("Alla prossima!")
        return True

    do_quit = do_exit
    do_EOF = do_exit


if __name__ == "__main__":
    try:
        Mixologist().cmdloop()
    except KeyboardInterrupt:
        print("\nAlla prossima!")