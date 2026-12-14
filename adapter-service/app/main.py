import asyncio
import json
import os
import unicodedata

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI(title="Adapter Service", version="0.1.0")

COCKTAILDB_URL = os.getenv("COCKTAILDB_URL", "https://www.thecocktaildb.com/api/json/v1/1")
LETTERS = "abcdefghijklmnopqrstuvwxyz0123456789"


# Cache in memoria: la lista degli ingredienti cambia di rado, inutile richiederla a ogni chiamata
_ingredients_cache: list[str] | None = None
_cocktails_cache: list[dict] | None = None


def normalize(name: str) -> str:
    """'Añejo  Rum' -> 'anejo rum': chiave di confronto indipendente da accenti e maiuscole."""
    decomposed = unicodedata.normalize("NFKD", name)
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(no_accents.casefold().split())


async def get_json(client: httpx.AsyncClient, path: str, params: dict) -> dict:
    try:
        response = await client.get(f"{COCKTAILDB_URL}/{path}", params=params)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(status_code=502, detail="TheCocktailDB non raggiungibile o risposta non valida")


async def fetch_ingredients() -> list[str]:
    global _ingredients_cache
    if _ingredients_cache is not None:
        return _ingredients_cache

    async with httpx.AsyncClient(timeout=10.0) as client:
        data = await get_json(client, "list.php", {"i": "list"})

    # chiave normalizzata -> nome da mostrare (il dizionario elimina i duplicati)
    names = {
        normalize(d["strIngredient1"]): d["strIngredient1"]
        for d in data.get("drinks") or []
        if d.get("strIngredient1")
    }

    # aggiungiamo gli ingredienti che compaiono nelle ricette
    for cocktail in await fetch_cocktails():
        for ing in cocktail["ingredients"]:
            names.setdefault(ing["key"], ing["name"])

    _ingredients_cache = sorted(names.values())
    return _ingredients_cache


def parse_drink(drink: dict) -> dict:
    """Converte il formato strIngredient1..15 di TheCocktailDB in una lista pulita."""
    ingredients = []
    for i in range(1, 16):
        name = drink.get(f"strIngredient{i}")
        if name and name.strip():
            name = name.strip()
            ingredients.append({"name": name, "key": normalize(name)})
    return {
        "id": drink["idDrink"],
        "name": drink["strDrink"],
        "category": drink.get("strCategory"),
        "alcoholic": drink.get("strAlcoholic"),
        "ingredients": ingredients,
    }


async def fetch_cocktails() -> list[dict]:
    global _cocktails_cache
    if _cocktails_cache is not None:
        return _cocktails_cache

    semaphore = asyncio.Semaphore(5)  # al massimo 5 richieste contemporanee

    async with httpx.AsyncClient(timeout=10.0) as client:

        async def fetch_letter(letter: str) -> list[dict]:
            async with semaphore:
                data = await get_json(client, "search.php", {"f": letter})
            return data.get("drinks") or []

        results = await asyncio.gather(*(fetch_letter(letter) for letter in LETTERS))

    cocktails = [parse_drink(d) for drinks in results for d in drinks]
    _cocktails_cache = sorted(cocktails, key=lambda c: c["name"])
    return _cocktails_cache


class NamesIn(BaseModel):
    names: list[str]


class TextIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen3.5:4b")
OLLAMA_TIMEOUT = 120.0  # la prima richiesta carica il modello in memoria e può essere lenta

VALID_PREFERENCES = {"bitter", "fresh", "sweet", "strong", "low-sugar"}
INTENTS = {"party", "suggest", "add", "set_preferences"}

SYSTEM_PROMPT = """You convert a user's request about cocktails (written in Italian or English) into ONE JSON object.

Choose "intent":
- "party": the user is organising a party or an evening with guests and wants a menu or a shopping list.
- "suggest": the user asks what cocktails they can make now, or what to buy to make more cocktails.
- "add": the user says they bought, own or have some bottles or ingredients that should be saved.
- "set_preferences": the user only states their taste preferences, without organising a party.
- "unknown": anything else.

Always output ALL these fields:
- "guests": integer number of people, or null.
- "max_bottles": maximum number of bottles the user is willing to buy, as an integer (0 if none), or null.
- "preferences": list that uses ONLY these values: "bitter", "fresh", "sweet", "strong", "low-sugar".
  Mapping: amaro -> bitter; fresco, freschi, rinfrescante -> fresh; dolce, dolci -> sweet;
  forte, forti, alcolico -> strong; poco dolce, poco zucchero, senza zucchero -> low-sugar.
- "ingredients": list of ingredient names in English as used in bars (gin, vodka, light rum, lime juice, campari).

Output only the JSON object, nothing else.

Examples:
User: Ho 8 amici stasera, ci piacciono drink freschi e poco dolci e posso prendere al massimo 2 bottiglie
{"intent": "party", "guests": 8, "max_bottles": 2, "preferences": ["fresh", "low-sugar"], "ingredients": []}

User: Cosa posso preparare con quello che ho in casa?
{"intent": "suggest", "guests": null, "max_bottles": null, "preferences": [], "ingredients": []}

User: Ho appena comprato del gin e del campari
{"intent": "add", "guests": null, "max_bottles": null, "preferences": [], "ingredients": ["gin", "campari"]}

User: Mi piacciono i cocktail amari e forti
{"intent": "set_preferences", "guests": null, "max_bottles": null, "preferences": ["bitter", "strong"], "ingredients": []}
"""


async def ask_ollama(text: str) -> dict:
    """Invia la frase a Ollama e restituisce il JSON grezzo prodotto dal modello ({} se non è JSON)."""
    payload = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "think": False,          # niente "ragionamento" lungo: qui serve solo estrarre dati
        "format": "json",        # obbliga il modello a produrre JSON valido
        "options": {"temperature": 0},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": text},
        ],
    }
    try:
        async with httpx.AsyncClient(timeout=OLLAMA_TIMEOUT) as client:
            response = await client.post(f"{OLLAMA_URL}/api/chat", json=payload)
            response.raise_for_status()
        content = response.json()["message"]["content"]
    except (httpx.ConnectError, httpx.TimeoutException):
        raise HTTPException(status_code=503, detail="Ollama non raggiungibile: l'app è avviata?")
    except (httpx.HTTPError, KeyError, ValueError):
        raise HTTPException(status_code=502, detail="Risposta non valida da Ollama (modello installato?)")

    try:
        raw = json.loads(content)
    except ValueError:
        return {}
    return raw if isinstance(raw, dict) else {}


def to_int(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError, OverflowError):
        return None


def sanitize_intent(raw: dict) -> dict:
    """Non ci fidiamo del modello: controlla e ripulisce ogni campo prima di usarlo."""
    empty = {"intent": "unknown", "guests": None, "max_bottles": None, "preferences": [], "ingredients": []}
    intent = raw.get("intent")
    if intent not in INTENTS:
        return empty

    guests = to_int(raw.get("guests"))
    if guests is not None and not 1 <= guests <= 200:
        guests = None

    max_bottles = to_int(raw.get("max_bottles"))
    if max_bottles is not None:
        max_bottles = max(0, min(4, max_bottles))

    prefs_raw = raw.get("preferences") if isinstance(raw.get("preferences"), list) else []
    preferences = [p for p in dict.fromkeys(x.strip().lower() for x in prefs_raw if isinstance(x, str)) if p in VALID_PREFERENCES]

    ing_raw = raw.get("ingredients") if isinstance(raw.get("ingredients"), list) else []
    ingredients = list(dict.fromkeys(x.strip() for x in ing_raw if isinstance(x, str) and x.strip()))[:20]

    return {"intent": intent, "guests": guests, "max_bottles": max_bottles,
            "preferences": preferences, "ingredients": ingredients}


@app.get("/health")
def health():
    return {"service": "adapter", "status": "ok"}


@app.get("/ingredients")
async def list_ingredients(q: str | None = None):
    names = await fetch_ingredients()
    if q:
        names = [n for n in names if q.lower() in n.lower()]
    return {"count": len(names), "ingredients": names}


@app.post("/ingredients/validate")
async def validate_ingredients(body: NamesIn):
    """Separa i nomi presenti nel catalogo (con il nome ufficiale) da quelli inesistenti."""
    catalog = {normalize(n): n for n in await fetch_ingredients()}
    valid, invalid = [], []
    for raw in body.names:
        canonical = catalog.get(normalize(raw))
        if canonical:
            valid.append(canonical)
        else:
            invalid.append(raw)
    return {"valid": list(dict.fromkeys(valid)), "invalid": invalid}


@app.post("/nl/parse")
async def nl_parse(body: TextIn):
    """Traduce una frase in linguaggio naturale in una richiesta strutturata (via Ollama)."""
    return sanitize_intent(await ask_ollama(body.text))


@app.get("/cocktails")
async def list_cocktails(q: str | None = None):
    cocktails = await fetch_cocktails()
    if q:
        cocktails = [c for c in cocktails if q.lower() in c["name"].lower()]
    return {"count": len(cocktails), "cocktails": cocktails}