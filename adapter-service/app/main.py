import asyncio
import os
import unicodedata

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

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


@app.get("/cocktails")
async def list_cocktails(q: str | None = None):
    cocktails = await fetch_cocktails()
    if q:
        cocktails = [c for c in cocktails if q.lower() in c["name"].lower()]
    return {"count": len(cocktails), "cocktails": cocktails}