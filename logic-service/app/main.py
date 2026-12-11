import unicodedata
from collections import Counter

from fastapi import FastAPI
from pydantic import BaseModel

app = FastAPI(title="Business Logic Service", version="0.1.0")

# Ingredienti che consideriamo sempre disponibili in casa
BASICS = {"ice", "water", "salt", "sugar"}


def normalize(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(no_accents.casefold().split())


class Ingredient(BaseModel):
    name: str
    key: str


class Recipe(BaseModel):
    id: str
    name: str
    ingredients: list[Ingredient]


class SuggestRequest(BaseModel):
    inventory: list[str]
    recipes: list[Recipe]


@app.get("/health")
def health():
    return {"service": "logic", "status": "ok"}


@app.post("/suggest")
def suggest(req: SuggestRequest):
    owned = {normalize(n) for n in req.inventory} | BASICS

    ready, one_missing = [], []
    unlocks = Counter()   # chiave ingrediente -> quanti cocktail sblocca
    display = {}          # chiave ingrediente -> nome da mostrare

    for recipe in req.recipes:
        if not recipe.ingredients:
            continue
        missing = [i for i in recipe.ingredients if i.key not in owned]

        if not missing:
            ready.append({"id": recipe.id, "name": recipe.name})
        elif len(missing) == 1:
            item = missing[0]
            one_missing.append({"id": recipe.id, "name": recipe.name, "missing": item.name})
            unlocks[item.key] += 1
            display[item.key] = item.name

    shopping_tips = [
        {"ingredient": display[key], "unlocks": count}
        for key, count in sorted(unlocks.items(), key=lambda kv: (-kv[1], display[kv[0]]))
    ]

    return {
        "ready": sorted(ready, key=lambda r: r["name"]),
        "one_missing": sorted(one_missing, key=lambda r: r["name"]),
        "shopping_tips": shopping_tips,
    }